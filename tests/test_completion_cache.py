"""Test the completion cache's storage layer in isolation.

No Typer, no qBittorrent client -- just the file: where it lives, what
a merge-write does to it, and how a read degrades on damage. The
Typer-facing behavior (`--category`/`--tag`/`--tracker` completion
itself, the cold-start probe, the guard that a closed enum still never
touches the network) is `tests/test_cli_completion_live.py`.
"""

import json
import os
import stat
from pathlib import Path

import pytest

from qbit_core.features.status import redact_host
from qbit_ops.cli.completion_cache import (
    CACHE_FILENAME,
    InstanceVocabulary,
    cache_file_path,
    mark_cold_start_probe_failed,
    merge_instance_vocabulary,
    read_instance_vocabulary,
)
from qbit_ops.config import APP_ENV_FILE_VARIABLE
from tests.support import use_windows_os

HOST = "http://localhost:8080"
CREDENTIALED_HOST = "http://admin:super-secret-password@localhost:8080"


@pytest.fixture(autouse=True)
def _isolated_cache_location(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """Point the cache at a private directory for every test in this file.

    The session-wide isolation fixture already points `XDG_CACHE_HOME`
    at one fixed directory for the whole suite; without this override,
    every test here would share (and race on) the same on-disk cache
    file.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    return tmp_path


def _plant(content: str | bytes) -> None:
    """Put `content` where the cache file is read from."""
    path = cache_file_path()
    path.parent.mkdir(parents=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content)


# --- path resolution ---------------------------------------------------------


def test_cache_file_path_sits_in_the_xdg_cache_directory(
    tmp_path: Path,
) -> None:
    assert cache_file_path() == tmp_path / "qbit-ops" / CACHE_FILENAME


@pytest.mark.parametrize("configured", ["", "relative/cache"])
def test_an_empty_or_relative_xdg_cache_home_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: str
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", configured)

    assert cache_file_path() == (
        tmp_path / "home" / ".cache" / "qbit-ops" / CACHE_FILENAME
    )


def test_nothing_is_written_next_to_an_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text("QBIT_HOST=http://localhost:8080\n")
    monkeypatch.chdir(project)
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(project / "named.env"))

    merge_instance_vocabulary(HOST, categories=["Movies"])

    assert sorted(p.name for p in project.iterdir()) == [".env"]


def test_the_cache_is_private_to_its_owner(tmp_path: Path) -> None:
    previous = os.umask(0o277)
    try:
        merge_instance_vocabulary(HOST, categories=["Movies"])
    finally:
        os.umask(previous)

    assert stat.S_IMODE(cache_file_path().stat().st_mode) == 0o600
    assert stat.S_IMODE(cache_file_path().parent.stat().st_mode) == 0o700


# --- reading an absent or damaged cache never raises -------------------------


def test_read_on_a_missing_cache_file_is_empty() -> None:
    assert read_instance_vocabulary(HOST) == InstanceVocabulary()


def test_read_on_truncated_json_is_empty_not_raising() -> None:
    _plant('{"instances": {"localhost:80')

    assert read_instance_vocabulary(HOST) == InstanceVocabulary()


def test_read_on_a_non_utf8_file_is_empty_not_raising() -> None:
    _plant(b"\xff\xfe\x00\x01")

    assert read_instance_vocabulary(HOST) == InstanceVocabulary()


def test_read_on_an_unexpectedly_shaped_payload_is_empty() -> None:
    _plant(json.dumps(["not", "a", "dict"]))

    assert read_instance_vocabulary(HOST) == InstanceVocabulary()


def test_read_tolerates_a_non_list_categories_field() -> None:
    document = {"instances": {redact_host(HOST): {"categories": "not-a-list"}}}
    _plant(json.dumps(document))

    assert read_instance_vocabulary(HOST).categories == ()


# --- writing merges rather than replaces --------------------------------------


def test_merge_populates_a_fresh_entry() -> None:
    merge_instance_vocabulary(HOST, categories=["Movies", "TV"], tags=["a"])

    entry = read_instance_vocabulary(HOST)
    assert entry.categories == ("Movies", "TV")
    assert entry.tags == ("a",)
    assert entry.tracker_hosts == ()
    assert entry.cold_start_probe_failed is False


def test_merge_unions_new_values_into_an_existing_entry() -> None:
    merge_instance_vocabulary(HOST, categories=["Movies"])
    merge_instance_vocabulary(HOST, categories=["TV"], tags=["archived"])

    entry = read_instance_vocabulary(HOST)
    assert entry.categories == ("Movies", "TV")
    assert entry.tags == ("archived",)


def test_a_filtered_run_never_erases_a_broader_run_s_categories() -> None:
    """The regression this design exists to prevent: `torrents list
    --category Movies` must not shrink what a prior unfiltered run
    already learned."""
    merge_instance_vocabulary(HOST, categories=["Movies", "TV", "Anime"])

    merge_instance_vocabulary(HOST, categories=["Movies"])

    assert read_instance_vocabulary(HOST).categories == (
        "Anime",
        "Movies",
        "TV",
    )


def test_merge_deduplicates_repeated_values() -> None:
    merge_instance_vocabulary(HOST, categories=["Movies", "Movies"])

    assert read_instance_vocabulary(HOST).categories == ("Movies",)


def test_two_hosts_get_independent_cache_entries() -> None:
    merge_instance_vocabulary(HOST, categories=["Movies"])
    merge_instance_vocabulary(
        "http://seedbox.example:8080", categories=["Linux"]
    )

    assert read_instance_vocabulary(HOST).categories == ("Movies",)
    assert read_instance_vocabulary(
        "http://seedbox.example:8080"
    ).categories == ("Linux",)


# --- the redacted host indexes the cache, never the raw one ------------------


def test_the_cache_key_and_file_content_never_carry_credentials() -> None:
    merge_instance_vocabulary(CREDENTIALED_HOST, categories=["Movies"])

    raw = cache_file_path().read_text(encoding="utf-8")
    assert "super-secret-password" not in raw
    assert redact_host(CREDENTIALED_HOST) in raw


def test_lookup_by_the_raw_and_redacted_host_agree() -> None:
    merge_instance_vocabulary(CREDENTIALED_HOST, categories=["Movies"])

    assert read_instance_vocabulary(CREDENTIALED_HOST).categories == ("Movies",)
    assert read_instance_vocabulary(
        redact_host(CREDENTIALED_HOST)
    ).categories == ("Movies",)


def test_an_address_that_cannot_be_shown_has_no_entry() -> None:
    first = "http://user:UNMISTAKABLE/pw@first.example"
    second = "http://user:UNMISTAKABLE/pw@second.example"

    merge_instance_vocabulary(first, categories=["Movies"])
    mark_cold_start_probe_failed(first)

    assert read_instance_vocabulary(second) == InstanceVocabulary()
    assert read_instance_vocabulary(first) == InstanceVocabulary()
    assert not cache_file_path().exists()


@pytest.mark.parametrize("part", ["?key=UNMISTAKABLE", "#UNMISTAKABLE"])
def test_an_address_with_a_query_or_a_fragment_has_no_entry(part: str) -> None:
    """The library may not reach the path such an address shows."""
    plain = "http://qbit.example/base"
    merge_instance_vocabulary(plain, categories=["Movies"])

    merge_instance_vocabulary(plain + part, categories=["Linux"])

    assert read_instance_vocabulary(plain + part) == InstanceVocabulary()
    assert read_instance_vocabulary(plain).categories == ("Movies",)
    assert "UNMISTAKABLE" not in cache_file_path().read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "stale",
    [
        "user:UNMISTAKABLE-pw@first.example:8080",
        "//user:UNMISTAKABLE-pw@first.example",
        "http://first.example?key=UNMISTAKABLE",
        "user:UNMISTAKABLE-pw%40first.example",
        "http://user:UNMISTAKABLE/pw@first.example",
        "ftp://user:UNMISTAKABLE-pw%40first.example",
        "http://user:a/UNMISTAKABLE%40first.example",
    ],
)
def test_a_write_removes_a_key_that_is_not_its_own_shown_form(
    stale: str,
) -> None:
    """A version that keyed entries on the address as written left these."""
    entry = {"categories": ["Movies"]}
    _plant(json.dumps({"instances": {stale: entry, HOST: entry}}))

    merge_instance_vocabulary(
        "http://seedbox.example:8080", categories=["Linux"]
    )

    raw = cache_file_path().read_text(encoding="utf-8")
    assert "UNMISTAKABLE" not in raw
    assert set(json.loads(raw)["instances"]) == {
        HOST,
        "http://seedbox.example:8080",
    }


# --- the cold-start witness ---------------------------------------------------


def test_mark_cold_start_probe_failed_sets_the_witness() -> None:
    mark_cold_start_probe_failed(HOST)

    assert read_instance_vocabulary(HOST).cold_start_probe_failed is True


def test_mark_cold_start_probe_failed_does_not_erase_existing_values() -> None:
    merge_instance_vocabulary(HOST, categories=["Movies"])

    mark_cold_start_probe_failed(HOST)

    entry = read_instance_vocabulary(HOST)
    assert entry.categories == ("Movies",)
    assert entry.cold_start_probe_failed is True


def test_a_successful_merge_clears_a_prior_witness() -> None:
    mark_cold_start_probe_failed(HOST)

    merge_instance_vocabulary(HOST, categories=["Movies"])

    assert read_instance_vocabulary(HOST).cold_start_probe_failed is False


# --- atomic write ---------------------------------------------------------


def test_write_leaves_no_temporary_file_behind() -> None:
    merge_instance_vocabulary(HOST, categories=["Movies"])

    assert [p.name for p in cache_file_path().parent.iterdir()] == [
        CACHE_FILENAME
    ]


def test_the_cache_is_written_where_fchmod_does_not_exist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_windows_os(monkeypatch)

    merge_instance_vocabulary(HOST, categories=["Movies"])

    assert read_instance_vocabulary(HOST).categories == ("Movies",)


def test_write_survives_a_read_only_cache_directory() -> None:
    """A read-only directory must degrade the write, not the command
    that triggered it."""
    merge_instance_vocabulary(HOST, categories=["Movies"])
    directory = cache_file_path().parent
    directory.chmod(0o500)
    try:
        merge_instance_vocabulary(HOST, categories=["TV"])
        assert read_instance_vocabulary(HOST).categories == ("Movies",)
    finally:
        directory.chmod(0o700)


def test_write_survives_a_file_where_the_directory_should_be(
    tmp_path: Path,
) -> None:
    (tmp_path / "qbit-ops").write_text("not a directory")

    merge_instance_vocabulary(HOST, categories=["Movies"])

    assert read_instance_vocabulary(HOST) == InstanceVocabulary()
    assert (tmp_path / "qbit-ops").read_text() == "not a directory"

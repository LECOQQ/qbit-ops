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
import threading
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


def _deeply_nested(depth: int) -> str:
    return "[" * depth + "]" * depth


DAMAGED_DOCUMENTS = {
    "empty": "",
    "truncated": '{"instances": {"localhost:80',
    "not-utf-8": b"\xff\xfe\x00\x01",
    "byte-order-mark": "\ufeff{}",
    "too-deeply-nested": _deeply_nested(100_000),
    "number-too-long": "1" * 5000,
    "list": "[]",
    "null": "null",
    "number": "3",
    "string": '"x"',
    "boolean": "true",
    "instances-list": '{"instances": []}',
    "instances-null": '{"instances": null}',
    "instances-number": '{"instances": 3}',
    "instances-string": '{"instances": "x"}',
    "instances-boolean": '{"instances": true}',
    "entry-list": json.dumps({"instances": {HOST: []}}),
    "entry-null": json.dumps({"instances": {HOST: None}}),
    "entry-number": json.dumps({"instances": {HOST: 3}}),
    "entry-string": json.dumps({"instances": {HOST: "x"}}),
}


@pytest.mark.parametrize(
    "content", DAMAGED_DOCUMENTS.values(), ids=DAMAGED_DOCUMENTS
)
def test_a_damaged_cache_reads_as_empty(content: str | bytes) -> None:
    _plant(content)

    assert read_instance_vocabulary(HOST) == InstanceVocabulary()


@pytest.mark.parametrize(
    "content", DAMAGED_DOCUMENTS.values(), ids=DAMAGED_DOCUMENTS
)
def test_a_write_over_a_damaged_cache_leaves_a_sound_one(
    content: str | bytes,
) -> None:
    _plant(content)

    merge_instance_vocabulary(HOST, tags=["a"])

    assert json.loads(cache_file_path().read_bytes()) == {
        "schema_version": 1,
        "instances": {HOST: {"tags": ["a"], "cold_start_probe_failed": False}},
    }


@pytest.mark.parametrize("field", ["categories", "tags", "tracker_hosts"])
@pytest.mark.parametrize("value", [None, 3, "Movies", True, {"Movies": 1}])
def test_a_list_field_of_another_type_reads_as_empty(
    field: str, value: object
) -> None:
    _plant(json.dumps({"instances": {HOST: {field: value}}}))

    assert read_instance_vocabulary(HOST) == InstanceVocabulary()


@pytest.mark.parametrize(
    "flag", ["cold_start_probe_failed", "cold_start_probe_succeeded"]
)
@pytest.mark.parametrize("value", [None, 1, "no", [0], {"a": 1}])
def test_a_flag_of_another_type_reads_as_unset(
    flag: str, value: object
) -> None:
    _plant(json.dumps({"instances": {HOST: {flag: value}}}))

    assert read_instance_vocabulary(HOST) == InstanceVocabulary()


def test_a_value_that_no_terminal_can_print_is_not_read() -> None:
    """A lone surrogate is valid JSON, and raises once it is printed."""
    entry = {"categories": ["\ud800", "Movies", 3, None, []]}
    _plant(json.dumps({"instances": {HOST: entry}}))

    assert read_instance_vocabulary(HOST).categories == ("Movies",)


_CONTROLLED_NAMES = ["two\nlines", "tab\there", "\x1b[2J", "\u202ereversed"]


@pytest.mark.parametrize("field", ["categories", "tags"])
def test_a_name_with_a_control_character_is_never_proposed(field: str) -> None:
    """A line break would make two proposals of one name."""
    entry = {field: [*_CONTROLLED_NAMES, "Movies"]}
    _plant(json.dumps({"instances": {HOST: entry}}))

    assert getattr(read_instance_vocabulary(HOST), field) == ("Movies",)


def test_a_name_with_a_control_character_is_not_written() -> None:
    merge_instance_vocabulary(
        HOST,
        categories=[*_CONTROLLED_NAMES, "Movies"],
        tags=[*_CONTROLLED_NAMES, "kept"],
    )

    written = json.loads(cache_file_path().read_text())["instances"][HOST]
    assert (written["categories"], written["tags"]) == (["Movies"], ["kept"])


def test_a_write_keeps_only_well_formed_fields() -> None:
    other = "http://seedbox.example:8080"
    damaged = json.dumps(
        {
            "categories": 3,
            "tags": ["kept", 3, "\ud800"],
            "cold_start_probe_succeeded": "yes",
        }
    )
    # Deep enough to be read, too deep to be written back.
    _plant(
        f'{{"instances": {{"{HOST}": {damaged}, "{other}": '
        f'{{"unknown": {_deeply_nested(1200)}, "tags": ["b"]}}}}}}'
    )

    mark_cold_start_probe_failed(HOST)

    assert json.loads(cache_file_path().read_bytes())["instances"] == {
        HOST: {
            "categories": [],
            "tags": ["kept"],
            "cold_start_probe_failed": True,
        },
        other: {"tags": ["b"]},
    }


def test_a_directory_where_the_file_should_be_is_left_alone() -> None:
    cache_file_path().mkdir(parents=True)

    merge_instance_vocabulary(HOST, categories=["Movies"])

    assert read_instance_vocabulary(HOST) == InstanceVocabulary()
    assert list(cache_file_path().parent.iterdir()) == [cache_file_path()]
    assert cache_file_path().is_dir()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes")
def test_a_named_pipe_where_the_file_should_be_is_not_read() -> None:
    cache_file_path().parent.mkdir(parents=True)
    os.mkfifo(cache_file_path())
    read: list[InstanceVocabulary] = []
    reader = threading.Thread(
        target=lambda: read.append(read_instance_vocabulary(HOST)),
        daemon=True,
    )

    reader.start()
    reader.join(timeout=5)

    assert read == [InstanceVocabulary()]
    merge_instance_vocabulary(HOST, categories=["Movies"])
    assert read_instance_vocabulary(HOST).categories == ("Movies",)


# --- writing merges rather than replaces --------------------------------------


def test_merge_populates_a_fresh_entry() -> None:
    merge_instance_vocabulary(HOST, categories=["Movies", "TV"], tags=["a"])

    entry = read_instance_vocabulary(HOST)
    assert entry.categories == ("Movies", "TV")
    assert entry.tags == ("a",)
    assert entry.tracker_hosts == ()
    assert entry.cold_start_probe_failed is False


def test_a_name_that_no_page_shows_whole_is_not_offered() -> None:
    hidden = f"films-passkey:{'0123456789abcdef' * 2}"
    merge_instance_vocabulary(
        HOST, categories=["Movies", hidden], tags=[hidden]
    )

    entry = read_instance_vocabulary(HOST)
    assert (entry.categories, entry.tags) == (("Movies",), ())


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


def test_a_file_where_the_directory_should_be_keeps_its_mode(
    tmp_path: Path,
) -> None:
    misplaced = tmp_path / "qbit-ops"
    misplaced.write_text("not a directory")
    misplaced.chmod(0o644)

    merge_instance_vocabulary(HOST, categories=["Movies"])

    assert stat.S_IMODE(misplaced.stat().st_mode) == 0o644


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (0o755, 0o700),
        (0o777, 0o700),
        (0o750, 0o700),
        (0o701, 0o700),
        # Nothing is added for the owner.
        (0o555, 0o500),
    ],
)
def test_a_write_closes_an_existing_directory_to_others(
    before: int, after: int
) -> None:
    directory = cache_file_path().parent
    directory.mkdir()
    directory.chmod(before)

    merge_instance_vocabulary(HOST, categories=["Movies"])

    assert stat.S_IMODE(directory.stat().st_mode) == after


def test_a_directory_whose_mode_cannot_change_is_still_written_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = cache_file_path().parent
    directory.mkdir()
    directory.chmod(0o755)

    def _refused(self: Path, mode: int, **kwargs: object) -> None:
        raise PermissionError(self)

    monkeypatch.setattr(Path, "chmod", _refused)

    merge_instance_vocabulary(HOST, categories=["Movies"])

    assert read_instance_vocabulary(HOST).categories == ("Movies",)


def test_two_writes_at_once_leave_a_whole_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second write lands while the first has not replaced the file."""
    real_replace = os.replace
    interleaved: list[bool] = []

    def _second_write_first(source: str, target: str) -> None:
        monkeypatch.setattr(os, "replace", real_replace)
        merge_instance_vocabulary(HOST, categories=["Second" * 100])
        interleaved.append(True)
        real_replace(source, target)

    monkeypatch.setattr(os, "replace", _second_write_first)

    merge_instance_vocabulary(HOST, categories=["First"])

    assert interleaved == [True]
    assert read_instance_vocabulary(HOST).categories == ("First",)
    assert list(cache_file_path().parent.iterdir()) == [cache_file_path()]

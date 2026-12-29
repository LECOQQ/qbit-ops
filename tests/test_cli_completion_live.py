"""Test shell completion for options whose values live on the instance.

Covers the live completion cache end to end, through the real
Typer app the way a shell actually invokes it (`_complete`, imported
from `tests.test_cli_completion` -- see that module for how it drives
Click's shell-completion protocol). `tests/test_completion_cache.py`
covers the storage layer in isolation; this file covers what decides
*when* to read the cache, probe, or skip.

Deliberately does **not** share `test_cli_completion.py`'s autouse
`_forbid_qbit_client` fixture: that fixture protects a different,
stronger guarantee (a closed enum can never build a client, full stop)
which nothing here touches. The guarantee this file protects is
weaker and is asserted directly, by counting `create_qbit_client`
calls through `configure_qbit_backend` -- see
"cache-hit-never-touches-network" and "one-probe-per-empty-cache"
below.
"""

import json
import re
import shutil
import subprocess
import threading
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from qbit_core.errors import QbitConnectionError
from qbit_ops.cli import completion_live, error_boundary
from qbit_ops.cli.app import app
from qbit_ops.cli.completion_cache import (
    cache_file_path,
    mark_cold_start_probe_failed,
    merge_instance_vocabulary,
    read_instance_vocabulary,
)
from tests.support import FakeQbitClient, make_config, make_torrent
from tests.test_cli_completion import _complete

HOST = "http://localhost:8080"
TORRENT_A = "a" * 40
TORRENT_B = "b" * 40


@pytest.fixture(autouse=True)
def _isolated_cache_location(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Give every test in this file its own cache file.

    Without this, all tests would share the one cache file the
    session-wide isolation fixture points `XDG_CACHE_HOME` at for the
    whole suite.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


# --- acceptance: cache hit never touches the network --------------------------


def test_a_populated_cache_never_touches_the_network(
    configure_qbit_backend,
) -> None:
    merge_instance_vocabulary(
        HOST,
        categories=["Movies"],
        tags=["archived"],
        tracker_hosts=["tracker.example"],
    )
    calls = configure_qbit_backend(config=make_config(host=HOST))

    assert _complete("qbit-ops torrents list --category ", 4) == ["Movies"]
    assert _complete("qbit-ops torrents list --tag ", 4) == ["archived"]
    assert _complete("qbit-ops torrents list --tracker ", 4) == [
        "tracker.example"
    ]
    assert calls == []


# --- acceptance criterion 1: fills by usage -----------------------------------


def test_after_a_successful_torrents_list_category_offers_real_values(
    runner, configure_qbit_backend
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A, category="Movies"),
            make_torrent(hash=TORRENT_B, category="TV", tags="archived"),
        ]
    )
    configure_qbit_backend(config=make_config(host=HOST), client=client)

    result = runner.invoke(app, ["torrents", "list"])
    assert result.exit_code == 0

    assert _complete("qbit-ops torrents list --category ", 4) == [
        "Movies",
        "TV",
    ]
    assert _complete("qbit-ops torrents list --tag ", 4) == ["archived"]


def test_after_a_successful_trackers_list_tracker_offers_real_hosts(
    runner, configure_qbit_backend
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A)],
        trackers_by_hash={
            TORRENT_A: [{"url": "https://tracker.example/announce"}]
        },
    )
    configure_qbit_backend(config=make_config(host=HOST), client=client)

    result = runner.invoke(app, ["trackers", "list"])
    assert result.exit_code == 0

    assert _complete("qbit-ops torrents list --tracker ", 4) == [
        "tracker.example"
    ]


def test_a_filtered_torrents_list_never_shrinks_the_category_cache(
    runner, configure_qbit_backend
) -> None:
    """Regression the merge-write design exists to prevent."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A, category="Movies"),
            make_torrent(hash=TORRENT_B, category="TV"),
        ]
    )
    configure_qbit_backend(config=make_config(host=HOST), client=client)
    runner.invoke(app, ["torrents", "list"])

    result = runner.invoke(app, ["torrents", "list", "--category", "Movies"])
    assert result.exit_code == 0

    assert _complete("qbit-ops torrents list --category ", 4) == [
        "Movies",
        "TV",
    ]


# --- acceptance criteria 2/3: the cold-start exception -----------------------


def test_cold_start_on_a_reachable_instance_probes_once(
    configure_qbit_backend,
) -> None:
    calls = configure_qbit_backend(
        config=make_config(host=HOST),
        client=FakeQbitClient(categories={"Movies": {}}, tags=["archived"]),
    )

    first = _complete("qbit-ops torrents list --category ", 4)
    second = _complete("qbit-ops torrents list --category ", 4)

    assert first == ["Movies"]
    assert second == ["Movies"]
    assert len(calls) == 1


def test_cold_start_populates_tags_alongside_categories_in_one_probe(
    configure_qbit_backend,
) -> None:
    """One login pays for both: a `--tag` Tab right after doesn't
    re-probe just because `--category` was the one that triggered it."""
    calls = configure_qbit_backend(
        config=make_config(host=HOST),
        client=FakeQbitClient(categories={"Movies": {}}, tags=["archived"]),
    )

    _complete("qbit-ops torrents list --category ", 4)
    tags = _complete("qbit-ops torrents list --tag ", 4)

    assert tags == ["archived"]
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("category_names", "tag_names"),
    [([], []), (["Movies"], []), ([], ["archived"])],
)
def test_cold_start_remembers_empty_vocabularies(
    category_names: list[str],
    tag_names: list[str],
    configure_qbit_backend,
) -> None:
    calls = configure_qbit_backend(
        config=make_config(host=HOST),
        client=FakeQbitClient(
            categories={name: {} for name in category_names}, tags=tag_names
        ),
    )

    for _ in range(2):
        assert _complete("qbit-ops torrents list --category ", 4) == (
            category_names
        )
        assert _complete("qbit-ops torrents list --tag ", 4) == tag_names

    assert len(calls) == 1


@pytest.fixture
def probe_waits(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[float | None, bool]]:
    """Each wait on the cold-start probe: its bound, and whether the probe
    was still running when it ended. No clock, so load changes nothing."""
    waits: list[tuple[float | None, bool]] = []

    class _Watched(threading.Thread):
        def join(self, timeout: float | None = None) -> None:
            super().join(timeout)
            waits.append((timeout, self.is_alive()))

    monkeypatch.setattr(
        completion_live, "threading", SimpleNamespace(Thread=_Watched)
    )
    return waits


def test_cold_start_on_an_unreachable_instance_returns_promptly(
    monkeypatch: pytest.MonkeyPatch,
    configure_qbit_backend,
    probe_waits: list[tuple[float | None, bool]],
) -> None:
    # So far above an answered failure that only the answer can end the wait.
    monkeypatch.setattr(completion_live, "COLD_START_PROBE_BUDGET_SECONDS", 60)
    calls = configure_qbit_backend(
        config=make_config(host=HOST),
        client_error=QbitConnectionError("unreachable"),
    )

    result = _complete("qbit-ops torrents list --category ", 4)

    assert result == []
    assert probe_waits == [(60, False)]
    assert len(calls) == 1


def test_cold_start_failure_is_never_retried(configure_qbit_backend) -> None:
    calls = configure_qbit_backend(
        config=make_config(host=HOST),
        client_error=QbitConnectionError("unreachable"),
    )

    first = _complete("qbit-ops torrents list --category ", 4)
    second = _complete("qbit-ops torrents list --category ", 4)

    assert first == []
    assert second == []
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("host", "probes"),
    [
        ("http://qbit.example:8080", 1),
        # No cache key for it: a failure could not be remembered.
        ("http://qbit.example:8080/a@b", 0),
        ("http://qbit.example:8080/base?key=1", 0),
    ],
)
def test_repeated_completion_probes_at_most_once(
    host: str, probes: int, configure_qbit_backend
) -> None:
    calls = configure_qbit_backend(
        config=make_config(host=host),
        client_error=QbitConnectionError("unreachable"),
    )

    for _ in range(3):
        assert _complete("qbit-ops torrents list --category ", 4) == []

    assert len(calls) == probes


def test_cold_start_abandons_a_hung_connection_within_the_budget(
    monkeypatch: pytest.MonkeyPatch,
    configure_qbit_backend,
    probe_waits: list[tuple[float | None, bool]],
) -> None:
    """The budget is enforced even when the instance never answers at
    all -- not merely when it answers with an error quickly."""
    configure_qbit_backend(config=make_config(host=HOST))

    release = threading.Event()
    answered = threading.Event()

    def _hang(**kwargs: object) -> None:
        release.wait(timeout=60)
        answered.set()
        raise QbitConnectionError("never got here")

    monkeypatch.setattr(error_boundary, "create_qbit_client", _hang)

    try:
        result = _complete("qbit-ops torrents list --category ", 4)

        assert result == []
        assert not answered.is_set()
    finally:
        release.set()
    budget = completion_live.COLD_START_PROBE_BUDGET_SECONDS
    assert budget < 0.5
    assert probe_waits == [(budget, True)]


# --- acceptance criterion 4: the witness disappears on success ---------------


def test_a_successful_command_clears_a_prior_probe_witness(
    runner, configure_qbit_backend
) -> None:
    mark_cold_start_probe_failed(HOST)
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A, category="Movies")]
    )
    configure_qbit_backend(config=make_config(host=HOST), client=client)

    result = runner.invoke(app, ["torrents", "list"])

    assert result.exit_code == 0
    assert read_instance_vocabulary(HOST).cold_start_probe_failed is False


# --- acceptance criterion 5: per-instance isolation ---------------------------


def test_two_hosts_never_share_completions(configure_qbit_backend) -> None:
    merge_instance_vocabulary(
        "http://seedbox.example:8080", categories=["Linux"]
    )
    merge_instance_vocabulary("http://nas.example:8080", categories=["Movies"])

    configure_qbit_backend(config=make_config(host="http://nas.example:8080"))
    assert _complete("qbit-ops torrents list --category ", 4) == ["Movies"]

    configure_qbit_backend(
        config=make_config(host="http://seedbox.example:8080")
    )
    assert _complete("qbit-ops torrents list --category ", 4) == ["Linux"]


# --- acceptance criterion 6: a damaged cache degrades to empty ---------------


def test_a_corrupted_cache_file_completes_as_if_empty(
    configure_qbit_backend,
) -> None:
    cache_file_path().parent.mkdir(parents=True)
    cache_file_path().write_text("{not json")
    calls = configure_qbit_backend(
        config=make_config(host=HOST),
        client_error=QbitConnectionError("unreachable"),
    )

    result = _complete("qbit-ops torrents list --category ", 4)

    assert result == []
    assert len(calls) == 1  # treated as empty, so the cold-start path ran


@pytest.mark.parametrize(
    "content",
    [
        '{"instances": []}',
        "[" * 100_000 + "]" * 100_000,
    ],
    ids=["instances-list", "too-deeply-nested"],
)
def test_a_damaged_cache_is_probed_once_then_read_again(
    content: str, configure_qbit_backend
) -> None:
    cache_file_path().parent.mkdir(parents=True)
    cache_file_path().write_text(content)
    calls = configure_qbit_backend(
        config=make_config(host=HOST),
        client=FakeQbitClient(categories={"Movies": {}}),
    )

    assert _complete("qbit-ops torrents list --category ", 4) == ["Movies"]
    assert _complete("qbit-ops torrents list --category ", 4) == ["Movies"]
    assert len(calls) == 1


def test_a_command_rewrites_a_cache_too_deep_to_write_back(
    runner, configure_qbit_backend
) -> None:
    cache_file_path().parent.mkdir(parents=True)
    nested = "[" * 1200 + "]" * 1200
    cache_file_path().write_text(
        f'{{"instances": {{"{HOST}": {{"unknown": {nested}}}}}}}'
    )
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A, category="Movies")]
    )
    configure_qbit_backend(config=make_config(host=HOST), client=client)

    result = runner.invoke(app, ["torrents", "list"])

    assert result.exit_code == 0
    assert read_instance_vocabulary(HOST).categories == ("Movies",)


def test_completion_offers_no_value_that_cannot_be_printed(
    configure_qbit_backend,
) -> None:
    cache_file_path().parent.mkdir(parents=True)
    cache_file_path().write_text(
        f'{{"instances": {{"{HOST}": ' '{"categories": ["\\ud800", "Movies"]}}}'
    )
    configure_qbit_backend(config=make_config(host=HOST))

    assert _complete("qbit-ops torrents list --category ", 4) == ["Movies"]


@pytest.mark.parametrize("option", ["--category", "--tag"])
def test_the_first_probe_offers_no_value_that_cannot_be_printed(
    option: str, configure_qbit_backend
) -> None:
    calls = configure_qbit_backend(
        config=make_config(host=HOST),
        client=FakeQbitClient(
            categories={"\ud800": {}, "Movies": {}}, tags=["\ud800", "Movies"]
        ),
    )

    assert _complete(f"qbit-ops torrents list {option} ", 4) == ["Movies"]
    assert len(calls) == 1


# Each payload only creates an empty file when a shell acts on it.
_ACTIVE_NAMES = (
    "a b",
    "a --with-data",
    "a$(>made)",
    "a`>made`",
    "a;>made",
    "a&>made",
    "a|>made",
    "a>made",
    "a<made",
    "a(b)",
    "a{b,c}",
    "a*",
    "a?",
    "a[b]",
    "a'b",
    'a"b',
    "a\\b",
    "a!b",
    "#a",
    "~",
    "a=b",
    "a,b",
    "a%b",
    "a@b",
    "a^b",
    "-a",
    "",
    "a\u00a0b",
)
_PLAIN_NAMES = (
    "2024",
    "FLAC+MP3",
    "Movies_4K",
    "Se\u0301ries",
    "S\u00e9ries",
    "a:b",
    "sonarr.cross",
    "tv/anime",
    "x-y",
    "\u5199\u771f",
)
_ACTIVE_HOSTS = (
    "zz$(>made)",
    "zz\\$(>made)",
    "a;>made",
    "a b",
    "a*",
    "host:port",
    "host:",
    "user@host",
    "host/path",
    "[::1]:80",
    "-host",
    "",
)
_PLAIN_HOSTS = (
    "192.0.2.1:2710",
    "2001:db8::1",
    "2001:db8::1:8080",
    "::1",
    "my_tracker.local",
    "tracker.example",
    "tracker.example:8080",
    "xn--e1afmkfd.example",
)


def _words_bash_reads(value: str, directory: Path) -> list[str]:
    """What bash makes of `value` typed unquoted, as completion inserts it."""
    bash = shutil.which("bash")
    assert bash is not None
    result = subprocess.run(
        [
            bash,
            "--norc",
            "--noprofile",
            "-c",
            'eval "set -- --option $1"; printf \'%s\\0\' "$@"',
            "bash",
            value,
        ],
        cwd=directory,
        env={"PATH": "", "LC_ALL": "C.UTF-8"},
        capture_output=True,
        check=True,
        timeout=30,
    )
    return result.stdout.decode().split("\0")[:-1]


@pytest.mark.parametrize(
    ("option", "field", "plain", "active"),
    [
        ("--category", "categories", _PLAIN_NAMES, _ACTIVE_NAMES),
        ("--tag", "tags", _PLAIN_NAMES, _ACTIVE_NAMES),
        ("--tracker", "tracker_hosts", _PLAIN_HOSTS, _ACTIVE_HOSTS),
    ],
)
def test_nothing_proposed_acts_on_a_bash_line(
    option: str,
    field: str,
    plain: tuple[str, ...],
    active: tuple[str, ...],
    tmp_path: Path,
    configure_qbit_backend,
) -> None:
    # A cache as an earlier version wrote it, every value kept.
    cache_file_path().parent.mkdir(parents=True)
    cache_file_path().write_text(
        json.dumps({"instances": {HOST: {field: [*active, *plain]}}})
    )
    configure_qbit_backend(config=make_config(host=HOST))
    shell_directory = tmp_path / "shell"
    shell_directory.mkdir()

    proposed = _complete(f"qbit-ops torrents list {option} ", 4)

    for value in proposed:
        assert _words_bash_reads(value, shell_directory) == ["--option", value]
    assert list(shell_directory.iterdir()) == []
    assert proposed == list(plain)


@pytest.mark.parametrize(
    ("option", "plain"), [("--category", "Movies"), ("--tag", "Movies")]
)
def test_the_first_probe_offers_only_plain_names(
    option: str, plain: str, configure_qbit_backend
) -> None:
    names = [*_ACTIVE_NAMES, plain]
    configure_qbit_backend(
        config=make_config(host=HOST),
        client=FakeQbitClient(
            categories={name: {} for name in names}, tags=names
        ),
    )

    assert _complete(f"qbit-ops torrents list {option} ", 4) == [plain]
    written = json.loads(cache_file_path().read_text(encoding="utf-8"))
    entry = written["instances"][HOST]
    assert (entry["categories"], entry["tags"]) == ([plain], [plain])


def test_an_announced_address_that_is_not_a_host_is_never_offered(
    runner, configure_qbit_backend
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A)],
        trackers_by_hash={
            TORRENT_A: [
                {"url": "http://zz$(>made)/announce"},
                {"url": "http://[2001:db8::1]:8080/announce"},
                {"url": "https://tracker.example/announce"},
            ]
        },
    )
    configure_qbit_backend(config=make_config(host=HOST), client=client)

    result = runner.invoke(app, ["trackers", "list"])

    assert result.exit_code == 0
    assert _complete("qbit-ops torrents list --tracker ", 4) == [
        "2001:db8::1:8080",
        "tracker.example",
    ]


# --- acceptance criterion 8: no passkey ever reaches the cache file ----------


def test_trackers_list_cache_never_carries_a_full_announce_url(
    runner, configure_qbit_backend
) -> None:
    passkey_url = "https://tracker.example/announce/UNMISTAKABLE-PASSKEY123"
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A)],
        trackers_by_hash={TORRENT_A: [{"url": passkey_url}]},
    )
    configure_qbit_backend(config=make_config(host=HOST), client=client)

    result = runner.invoke(app, ["trackers", "list"])
    assert result.exit_code == 0

    raw = cache_file_path().read_text(encoding="utf-8")
    assert "UNMISTAKABLE-PASSKEY123" not in raw
    for pattern in _gitleaks_tracker_passkey_patterns():
        assert not pattern.search(raw)


def _gitleaks_tracker_passkey_patterns() -> list[re.Pattern[str]]:
    """Load this repo's own two passkey-detecting gitleaks rules.

    Read from `.gitleaks.toml` rather than re-typed here, so this test
    can never silently drift from what `make secrets` actually checks.
    """
    config_path = Path(__file__).resolve().parents[1] / ".gitleaks.toml"
    document = tomllib.loads(config_path.read_text(encoding="utf-8"))
    ids = {"qbit-tracker-passkey", "qbit-tracker-passkey-path"}
    return [
        re.compile(rule["regex"])
        for rule in document["rules"]
        if rule["id"] in ids
    ]


# --- tracker_hosts never probes: N+1 cost cannot fit the budget --------------


def test_tracker_completion_never_probes_even_on_an_empty_cache(
    configure_qbit_backend,
) -> None:
    calls = configure_qbit_backend(config=make_config(host=HOST))

    result = _complete("qbit-ops torrents list --tracker ", 4)

    assert result == []
    assert calls == []
    # A probe leaves a witness, even one still running when the Tab ends.
    entry = read_instance_vocabulary(HOST)
    assert not entry.cold_start_probe_failed
    assert not entry.cold_start_probe_succeeded

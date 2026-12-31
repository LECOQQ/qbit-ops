"""Test that every part of qbit-ops takes the same addresses for one
instance, and still finds the files that version 0.11 named otherwise."""

import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qbit_core.features.history import LibraryReading, library_reading
from qbit_core.features.undo import ChangeRecord
from qbit_ops.changes_store import (
    JournalEntry,
    address_keys,
    refusal,
)
from qbit_ops.cli.app import app
from qbit_ops.cli.completion_cache import (
    cache_file_path,
    merge_instance_vocabulary,
    read_instance_vocabulary,
)
from qbit_ops.config import shell_host_contradicts
from qbit_ops.history_store import (
    HistoryRecorder,
    Visit,
    history_path,
    load_history,
    note_visit,
    read_visit,
    record_once,
)
from tests.conftest import ConfigureQbitBackend
from tests.test_undo import LiveClient, torrent

HOST = "http://nas.example"
SAME = [
    "nas.example",
    "NAS.example",
    "http://NAS.example/",
    "HTTP://nas.example",
    "//nas.example",
    "http://nas.example:80",
    "nas.example:80/",
]
OTHERS = [
    "https://nas.example",
    "http://nas.example:443",
    "nas.example:8080",
    "http://nas.example/qbit",
    "http://nas.example.org",
    "//http://nas.example",
]


# How 0.11 named the history of each.
_TWO_HISTORIES = {
    "http://nas.example:80": "84ce886e50480c8b",
    HOST: "dfa83483405a3f54",
}


@pytest.fixture(autouse=True)
def _home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in list(os.environ):
        if name.startswith("QBIT_"):
            monkeypatch.delenv(name)
    for name in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "qbit_ops.app_services._create_qbit_client", lambda _: LiveClient([])
    )


def _by_the_settings(one: str, other: str) -> bool:
    with pytest.MonkeyPatch.context() as shell:
        shell.setenv("QBIT_HOST", one)
        return not shell_host_contradicts(other)


def _by_a_command_over_several(one: str, other: str) -> bool:
    file = Path(os.environ["XDG_CONFIG_HOME"], "qbit-ops", ".env")
    file.parent.mkdir(parents=True)
    names = (("ONE", one), ("OTHER", other))
    file.write_text(
        "QBIT_INSTANCES=one,other\n"
        + "".join(
            f"QBIT_{name}_HOST={host}\nQBIT_{name}_USER=me\n"
            f"QBIT_{name}_PASSWORD=pw\n"
            for name, host in names
        )
    )
    result = CliRunner().invoke(
        app, ["torrents", "pause", "--all", "--instance", "all"]
    )
    return "may be one instance" in " ".join(result.stderr.split())


def _by_the_history(one: str, other: str) -> bool:
    note_visit(one, Visit(1, 2, 3))
    return read_visit(other) == Visit(1, 2, 3)


def _by_the_journal(one: str, other: str) -> bool:
    record = ChangeRecord(action="torrents_pause", count=0, torrents=())
    entry = JournalEntry("0" * 8, "", Path(), address_keys(one)[0], "", record)
    return refusal(entry, address_keys(other)) is None


def _by_the_completion(one: str, other: str) -> bool:
    merge_instance_vocabulary(one, categories=["films"])
    return read_instance_vocabulary(other).categories == ("films",)


@pytest.mark.parametrize(
    "takes_for_one",
    [
        _by_the_settings,
        _by_a_command_over_several,
        _by_the_history,
        _by_the_journal,
        _by_the_completion,
    ],
)
@pytest.mark.parametrize(
    ("other", "same"),
    [(host, True) for host in SAME] + [(host, False) for host in OTHERS],
)
def test_every_reader_takes_the_same_addresses_for_one_instance(
    takes_for_one: Callable[[str, str], bool], other: str, same: bool
) -> None:
    assert takes_for_one(HOST, other) is same


@pytest.mark.parametrize(
    ("written", "key", "now"),
    [
        ("NAS.example", "3dae4cb7ba0c65bb", "NAS.example"),
        ("http://NAS.example/", "0296c35eda213d9e", "http://NAS.example/"),
        ("nas.example", "7ccc2afd4795626c", "NAS.example"),
        ("http://nas.example:80", "9d1c3255f1c77d0f", HOST),
        ("nas.example:80", "5914dd6e0745d850", HOST),
        (HOST, "caf8351fe372e20a", "nas.example:80"),
        ("https://nas.example:443", "6ccffec85a8007f9", "https://nas.example"),
        ("nas.example:8080", "0bca8c8c16f197d0", "http://nas.example:8080"),
    ],
)
def test_undo_finds_a_change_that_0_11_recorded(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    written: str,
    key: str,
    now: str,
) -> None:
    client = LiveClient([torrent("a")])
    client.host = written  # type: ignore[attr-defined]
    configure_qbit_backend(client=client)
    pause = ["torrents", "pause", "--all", "--no-dry-run"]
    assert runner.invoke(app, pause).exit_code == 0
    (file,) = Path(os.environ["XDG_STATE_HOME"]).glob("qbit-ops/changes/*")
    # As 0.11 named the instance, `written` being its address.
    file.write_text(
        json.dumps(json.loads(file.read_text()) | {"instance": key})
    )

    client.host = now  # type: ignore[attr-defined]
    result = runner.invoke(app, ["undo", "--no-dry-run", "--yes"])

    assert result.exit_code == 0, result.output
    assert client.torrents[0]["state"] == "uploading"


def _history_of(name: str) -> Path:
    state = Path(os.environ["XDG_STATE_HOME"])
    return state / "qbit-ops" / "history" / f"{name}.json"


def _reading(minute: int) -> LibraryReading:
    at = datetime(2026, 3, 10, 12, minute, tzinfo=UTC)
    return library_reading([torrent("a", uploaded=10 * minute)], at=at)


@pytest.mark.parametrize(
    ("name", "now"),
    [
        ("84ce886e50480c8b", "http://nas.example:80"),
        ("84ce886e50480c8b", HOST),
        ("dfa83483405a3f54", "nas.example:80"),
        ("6a13439b37cff330", "https://NAS.example"),
    ],
)
def test_the_history_that_0_11_kept_goes_on(name: str, now: str) -> None:
    old = _history_of(name)
    recorder = HistoryRecorder(old)
    recorder.observe(_reading(1))
    recorder.close()

    record_once(now, _reading(5))

    days = load_history(old).days.values()
    assert sum(day.sent for day in days) == 40
    assert history_path(now) == old


def test_the_last_visit_that_0_11_noted_is_found() -> None:
    kept = _history_of("84ce886e50480c8b").with_suffix(".visit")
    kept.parent.mkdir(parents=True)
    kept.write_text("1 2 3\n")

    assert read_visit(HOST) == Visit(1, 2, 3)


def test_of_two_histories_that_0_11_kept_each_address_reads_its_own() -> None:
    kept = [_history_of(name) for name in _TWO_HISTORIES.values()]
    kept[0].parent.mkdir(parents=True)
    for path in kept:
        path.touch()

    assert [history_path(host) for host in _TWO_HISTORIES] == kept


def test_the_names_that_0_11_cached_are_found_and_kept() -> None:
    path = cache_file_path()
    path.parent.mkdir(parents=True)
    before = {
        "nas.example:80": {"categories": ["films"], "tags": ["linux"]},
        "http://NAS.example/": {"categories": ["books"]},
        "http://nas.example:8080": {"categories": ["other"]},
    }
    path.write_text(json.dumps({"schema_version": 1, "instances": before}))

    found = read_instance_vocabulary(HOST)
    merge_instance_vocabulary(HOST, categories=["music"])

    assert found.categories == ("books", "films")
    assert found.tags == ("linux",)
    assert json.loads(path.read_text())["instances"] == {
        HOST: {"categories": ["books", "films", "music"], "tags": ["linux"]}
        | {"cold_start_probe_failed": False},
        "http://nas.example:8080": {"categories": ["other"]},
    }

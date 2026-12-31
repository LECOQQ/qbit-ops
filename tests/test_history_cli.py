"""`qbit-ops history record`: one reading of the library, and exit."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.errors import QbitAuthenticationError, QbitConnectionError
from qbit_core.features.history import LibraryReading, library_reading
from qbit_ops import history_store
from qbit_ops.app_services import read_for_history
from qbit_ops.cli.app import app
from qbit_ops.cli.commands import history as history_commands
from qbit_ops.cli.commands import report as report_commands
from qbit_ops.config import _forget_project_env_history, load_qbit_config
from qbit_ops.history_store import (
    HistoryRecorder,
    HistoryWrite,
    history_path,
    load_history,
)
from qbit_ops.tui_preferences import TuiPreferences, save_tui_preferences
from tests.conftest import ConfigureQbitBackend
from tests.support import FakeQbitClient, make_config, make_torrent

TODAY = date(2026, 6, 20)
NOON = datetime(2026, 6, 20, 12).astimezone()
HASH = "a" * 40
ONE = "https://one.example/announce?passkey=UNMISTAKABLE-PASSKEY"
WORKING, SILENT = 2, 4

runner = CliRunner()


class _Clock:
    """The moment every reading is taken at."""

    now = NOON

    def forward(self, minutes: int) -> datetime:
        self.now += timedelta(minutes=minutes)
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()

    class _Datetime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return clock.now

    def _read(client: Any) -> LibraryReading:
        return replace(read_for_history(client), at=clock.now)

    monkeypatch.setattr(history_commands, "read_for_history", _read)
    monkeypatch.setattr(history_commands, "datetime", _Datetime)
    monkeypatch.setattr(report_commands, "_today", lambda: TODAY)
    return clock


def _library(
    sent: int, *, status: int = WORKING, lists_trackers: bool = True
) -> FakeQbitClient:
    return FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH,
                name="Torrent",
                uploaded=sent,
                downloaded=0,
                added_on=1_500_000_000,
                tracker=ONE,
            )
        ],
        trackers_by_hash={HASH: [{"url": ONE, "status": status, "msg": ""}]},
        include_trackers_supported=lists_trackers,
    )


def _record(*arguments: str) -> Any:
    return runner.invoke(app, ["history", "record", *arguments])


def _path() -> Path:
    return history_path(make_config().host)


def _sent() -> int:
    return sum(day.sent for day in load_history(_path()).days.values())


def _facts() -> list[tuple[str, str]]:
    return [
        (event.kind, event.subject) for event in load_history(_path()).events
    ]


def test_two_runs_give_the_day_its_amount(
    configure_qbit_backend: ConfigureQbitBackend, clock: _Clock
) -> None:
    for sent in (100, 350):
        configure_qbit_backend(client=_library(sent))
        result = _record()
        assert (result.exit_code, result.stdout) == (
            0,
            "Recorded 1 torrent.\n",
        ), result.output
        clock.forward(15)

    shown = runner.invoke(app, ["report", "--calendar", "--format", "json"])

    assert json.loads(shown.stdout)["days"] == [
        {
            "day": "2026-06-20",
            "sent_bytes": 250,
            "received_bytes": 0,
            "partial": False,
        }
    ]


@pytest.mark.parametrize(
    ("lists_trackers", "facts"),
    [
        (
            True,
            [
                ("tracker_silent", "one.example"),
                ("tracker_back", "one.example"),
            ],
        ),
        # A call per torrent, every few minutes, is not worth an outage.
        (False, []),
    ],
)
def test_one_listing_is_read_and_says_which_trackers_answer(
    configure_qbit_backend: ConfigureQbitBackend,
    clock: _Clock,
    lists_trackers: bool,
    facts: list[tuple[str, str]],
) -> None:
    for status in (WORKING, SILENT, SILENT, WORKING):
        client = _library(0, status=status, lists_trackers=lists_trackers)
        configure_qbit_backend(client=client)
        assert _record().exit_code == 0
        assert [name for name, *_ in client.calls] == ["torrents_info"]
        clock.forward(15)

    assert _facts() == facts


def test_no_answer_is_recorded_once_and_fails(
    configure_qbit_backend: ConfigureQbitBackend, clock: _Clock
) -> None:
    down = QbitConnectionError("Cannot reach qBittorrent.")
    configure_qbit_backend(client=_library(100))
    assert _record().exit_code == 0
    for _ in range(3):
        clock.forward(15)
        configure_qbit_backend(client_error=down)
        result = _record()
        assert result.exit_code == 1
        assert "Cannot reach qBittorrent." in result.stderr
    clock.forward(15)
    configure_qbit_backend(client=_library(180))
    assert _record().exit_code == 0

    assert _facts() == [("instance_silent", ""), ("instance_back", "")]
    assert _sent() == 80


def test_a_refused_login_is_no_outage(
    configure_qbit_backend: ConfigureQbitBackend, clock: _Clock
) -> None:
    configure_qbit_backend(client_error=QbitAuthenticationError("Refused."))

    result = _record()

    assert result.exit_code == 1
    assert not _path().exists()


def test_nothing_is_read_nor_written_with_no_history_kept(
    configure_qbit_backend: ConfigureQbitBackend,
) -> None:
    save_tui_preferences(TuiPreferences(keep_history="off"))
    client = _library(100)
    configure_qbit_backend(client=client)

    result = _record()

    assert result.exit_code == 1
    assert "Keep History is off" in result.stderr
    assert client.calls == []
    assert not _path().parent.exists()


def _tui_reading(clock: _Clock, sent: int) -> LibraryReading:
    return library_reading(_library(sent).torrents, at=clock.now)


@pytest.mark.parametrize("journaled", [True, False])
@pytest.mark.parametrize("tui_first", [True, False])
def test_an_open_tui_and_the_command_never_count_an_amount_twice(
    configure_qbit_backend: ConfigureQbitBackend,
    clock: _Clock,
    tui_first: bool,
    journaled: bool,
) -> None:
    tui = HistoryRecorder(_path())
    journal = _path().with_suffix(".journal")

    for turn in range(12):
        sent = 100 * turn
        if (turn % 2 == 0) is tui_first:
            tui.observe(_tui_reading(clock, sent))
            assert tui.outcome is HistoryWrite.WRITTEN
        else:
            configure_qbit_backend(client=_library(sent))
            assert _record().exit_code == 0
        assert _sent() == sent
        if journaled and not journal.exists():
            # Written whole: as if when the clock of the test says.
            written = clock.now.timestamp()
            os.utime(_path(), (written, written))
        clock.forward(2)
    lines = journal.read_bytes().count(b"\n") if journal.exists() else 0
    tui.close()

    assert _sent() == 1100
    if journaled:
        # A TUI that opens writes the file whole once.
        assert lines == (11 if tui_first else 10)


def test_a_reading_the_tui_overtook_adds_nothing(
    configure_qbit_backend: ConfigureQbitBackend, clock: _Clock
) -> None:
    tui = HistoryRecorder(_path())
    tui.observe(_tui_reading(clock, 0))
    clock.forward(5)
    tui.observe(_tui_reading(clock, 500))
    clock.forward(-1)
    configure_qbit_backend(client=_library(400))

    result = _record()

    assert result.exit_code == 0
    assert "nothing to add" in result.stdout
    assert _sent() == 500


@pytest.mark.parametrize("released", [True, False])
def test_the_command_waits_for_another_writer(
    configure_qbit_backend: ConfigureQbitBackend,
    clock: _Clock,
    monkeypatch: pytest.MonkeyPatch,
    released: bool,
) -> None:
    configure_qbit_backend(client=_library(100))
    assert _record().exit_code == 0
    clock.forward(15)
    configure_qbit_backend(client=_library(175))
    lock = history_store._locked(_path().with_suffix(".lock"))
    waited: list[float] = []

    def _sleep(seconds: float) -> None:
        waited.append(seconds)
        if released and len(waited) == 3:
            lock.__exit__(None, None, None)

    monkeypatch.setattr(history_store.time, "sleep", _sleep)
    assert lock.__enter__()

    result = _record()

    assert result.exit_code == 0
    assert (len(waited), _sent()) == (
        (3, 75) if released else (history_store.LOCK_WAITS, 0)
    )


@pytest.mark.parametrize(
    ("spoil", "exit_code", "said"),
    [
        (lambda path: path.write_text('{"version": 99}'), 1, "later qbit-ops"),
        (lambda path: path.chmod(0), 1, "cannot be read"),
        (lambda path: path.parent.chmod(0o500), 1, "cannot be written"),
        (lambda path: path.write_text("{"), 0, "was damaged"),
    ],
)
def test_a_history_that_cannot_be_used_is_said(
    configure_qbit_backend: ConfigureQbitBackend,
    clock: _Clock,
    spoil: Any,
    exit_code: int,
    said: str,
) -> None:
    configure_qbit_backend(client=_library(100))
    assert _record().exit_code == 0
    clock.forward(15)
    spoil(_path())

    result = _record()
    _path().parent.chmod(0o700)

    assert result.exit_code == exit_code, result.output
    assert said in result.stderr


def test_one_silent_instance_leaves_the_others_recorded(
    clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD"):
        monkeypatch.delenv(name)
    settings = {"QBIT_INSTANCES": "main,box"}
    for name in ("MAIN", "BOX"):
        settings[f"QBIT_{name}_HOST"] = f"http://{name.lower()}.example"
        settings[f"QBIT_{name}_USER"] = "user"
        settings[f"QBIT_{name}_PASSWORD"] = "UNMISTAKABLE-PASSWORD"
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    _forget_project_env_history()

    def _client() -> FakeQbitClient:
        if "box" in load_qbit_config().host:
            raise QbitConnectionError("Cannot reach qBittorrent.")
        return _library(100)

    monkeypatch.setattr(
        history_commands.error_boundary, "create_qbit_client", _client
    )

    result = _record("--instance", "all")
    _forget_project_env_history()

    assert result.exit_code == 1
    assert "box: Cannot reach qBittorrent." in result.stderr
    recorded = load_history(history_path("http://main.example"))
    assert recorded.state is not None and recorded.state.counters
    silent = load_history(history_path("http://box.example"))
    assert [event.kind for event in silent.events] == ["instance_silent"]

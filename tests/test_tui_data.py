"""The data beside the library, as `TuiController` puts it in the state:
the history, the changes, the trackers and the space.

No terminal and no event loop: `tests/test_tui_canvas_app.py` covers when
the canvas reads them.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from qbittorrentapi import APIConnectionError

from qbit_core.errors import QbitConnectionError
from qbit_core.features.history import LibraryReading, RecordedHistory
from qbit_ops.history_store import (
    HistoryRecorder,
    HistoryWrite,
    Visit,
    history_path,
    load_history,
)
from qbit_ops.tui.state import TuiController
from tests.held import PATIENCE, Held, watched_turns
from tests.support import FakeQbitClient, make_torrent

pytestmark = pytest.mark.tui

HOST = "http://x"
_TORRENTS = [make_torrent(hash=f"{n:040x}") for n in range(3)]
_ANNOUNCE = "https://tracker.example/announce"
_WORKING = {"status": 2}
_REFUSED = {"status": 4, "msg": "Unregistered torrent"}
_SILENT = {"status": 4, "msg": "Connection timed out"}


def _controller(client: FakeQbitClient) -> TuiController:
    return TuiController(client_factory=lambda: client, host=HOST)


def _with_trackers(*answers: dict[str, Any], **fields: Any) -> FakeQbitClient:
    """One torrent per answer, all of them on one tracker."""
    torrents = _TORRENTS[: len(answers)]
    return FakeQbitClient(
        torrents=torrents,
        trackers_by_hash={
            torrent["hash"]: [{"url": _ANNOUNCE, "msg": "", **answer}]
            for torrent, answer in zip(torrents, answers, strict=True)
        },
        **fields,
    )


@pytest.fixture
def own_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    return tmp_path


def test_data_not_read_yet_is_neither_a_value_nor_a_failure() -> None:
    state = _controller(FakeQbitClient()).state

    for reading in (
        state.history,
        state.changes,
        state.trackers,
        state.space,
        state.free_space,
    ):
        assert (reading.value, reading.failure) == (None, None)
    assert state.history_recording is None and state.load is None


def test_a_damaged_history_is_unreadable_and_not_empty(
    own_state: Path,
) -> None:
    controller = _controller(FakeQbitClient())
    path = history_path(HOST)
    path.parent.mkdir(parents=True)
    path.write_text("{")

    controller.apply_history(controller.collect_history())

    history = controller.state.history
    assert history.value is None and history.failure is not None
    assert controller.state.history_recording is True


def test_an_older_read_of_the_history_keeps_what_a_write_left(
    own_state: Path,
) -> None:
    controller = _controller(FakeQbitClient(torrents=_TORRENTS))
    before = controller.collect_history()
    result = controller.collect_refresh()
    controller.apply_refresh_success(result)

    controller.apply_recorded(controller.history_job(result)())
    written = controller.state.history.value
    controller.apply_history(before)

    assert controller.state.history_write is HistoryWrite.WRITTEN
    assert written is not None and written.state is not None
    assert controller.state.history.value is written


def test_a_journal_that_cannot_be_listed_is_not_an_empty_one(
    own_state: Path,
) -> None:
    controller = _controller(FakeQbitClient())
    controller.refresh()
    controller.apply_changes(controller.collect_changes())
    assert controller.state.changes.current == ()

    (own_state / "qbit-ops").mkdir()
    (own_state / "qbit-ops" / "changes").write_text("")
    with pytest.raises(OSError) as raised:
        controller.collect_changes()
    controller.apply_read_failure("changes", raised.value)

    changes = controller.state.changes
    assert changes.failure is not None
    assert changes.current is None and changes.value == ()


@pytest.mark.parametrize("lookups_wanted", [0, 1, 2])
def test_a_tracker_read_given_up_asks_nothing_more_and_says_nothing(
    lookups_wanted: int,
) -> None:
    client = _with_trackers(_WORKING, _WORKING, _WORKING)
    controller = _controller(client)
    controller.refresh()

    def wanted() -> bool:
        return client.torrents_trackers_calls < lookups_wanted

    assert controller.collect_trackers(wanted) is None
    assert client.torrents_trackers_calls == lookups_wanted


@pytest.mark.parametrize("reads_wanted", [0, 1, 3])
def test_a_free_space_read_given_up_asks_nothing_more_and_says_nothing(
    reads_wanted: int,
) -> None:
    client = FakeQbitClient(
        torrents=[
            {**torrent, "save_path": f"/{number}"}
            for number, torrent in enumerate(_TORRENTS)
        ],
        api_version="2.16.0",
    )
    controller = _controller(client)
    controller.refresh()
    listed = len(client.calls)

    given_up = controller.collect_free_space(
        lambda: len(client.calls) - listed < reads_wanted
    )

    assert given_up is None
    assert len(client.calls) - listed == reads_wanted


def _refresh(controller: TuiController, client: FakeQbitClient) -> None:
    controller.collect_refresh()


def _hold(
    controller: TuiController,
    client: FakeQbitClient,
    waiting: Callable[[], bool] | None = None,
) -> None:
    with controller.requests_held_back(waiting):
        client.app_version()


def _hold_for_a_while(
    controller: TuiController, client: FakeQbitClient
) -> None:
    _hold(controller, client, lambda: True)


@pytest.mark.parametrize(
    ("other", "sent"),
    [
        (_refresh, ["transfer_info", "sync_maindata"]),
        (_hold, ["app_version"]),
        (_hold_for_a_while, ["app_version"]),
    ],
)
def test_what_waits_goes_out_between_two_free_space_reads(
    other: Callable[[TuiController, FakeQbitClient], None], sent: list[str]
) -> None:
    client = FakeQbitClient(torrents=_TORRENTS, api_version="2.16.0")
    controller = _controller(client)
    controller.refresh()
    waited = watched_turns(controller)
    first = Held(client, "app_default_save_path")
    client.calls.clear()

    reads = threading.Thread(target=controller.collect_free_space)
    waits = threading.Thread(target=other, args=(controller, client))
    reads.start()
    assert first.entered.wait(PATIENCE)
    waits.start()
    assert waited.wait(PATIENCE)
    first.released.set()
    for thread in (reads, waits):
        thread.join(PATIENCE)

    assert [name for name, *_ in client.calls] == [
        "app_default_save_path",
        *sent,
        "app_get_free_space_at_path",
    ]


def test_a_free_space_read_is_dropped_once_its_connection_is_lost() -> None:
    client = FakeQbitClient(torrents=_TORRENTS, api_version="2.16.0")
    controller = _controller(client)
    controller.refresh()
    asked: list[str] = []

    def lost(path: str) -> int:
        asked.append(path)
        controller.apply_refresh_failure(QbitConnectionError("gone"))
        return 2**30

    client.app_get_free_space_at_path = lost  # type: ignore[method-assign]

    assert controller.collect_free_space() is None
    assert asked == [client.default_save_path]


def test_no_data_is_read_before_the_session_listed_the_library() -> None:
    client = _with_trackers(_WORKING)
    controller = _controller(client)

    assert not controller.may_read_data()
    assert controller.collect_trackers() is None
    assert controller.collect_free_space() is None
    assert client.calls == []


def test_a_torrent_left_unread_keeps_a_tracker_from_being_called_silent() -> (
    None
):
    client = _with_trackers(
        _SILENT, _SILENT, tracker_error_hashes={_TORRENTS[1]["hash"]}
    )
    controller = _controller(client)
    controller.refresh()

    reading = controller.collect_trackers()

    assert reading is not None and reading.partial
    assert reading.answers == {}


def test_what_the_trackers_say_reaches_the_history(own_state: Path) -> None:
    client = _with_trackers(_REFUSED, _WORKING)
    controller = _controller(client)
    result = controller.collect_refresh()
    controller.apply_refresh_success(result)

    controller.apply_trackers(controller.collect_trackers())
    controller.apply_recorded(controller.history_job(result)())

    trackers = controller.state.trackers.current
    assert trackers is not None
    assert trackers.unregistered == {_TORRENTS[0]["hash"]}
    assert dict(trackers.answers) == {"tracker.example": True}
    history = controller.state.history.value
    assert history is not None and history.state is not None
    assert history.state.unregistered == {_TORRENTS[0]["hash"]}


def _record(controller: TuiController, later: float = 0.0) -> datetime:
    """One refresh that answers, recorded `later` seconds after it."""
    result = controller.collect_refresh()
    controller.apply_refresh_success(result)
    at = result.status.generated_at + timedelta(seconds=later)
    result = replace(result, status=replace(result.status, generated_at=at))
    controller.apply_recorded(controller.history_job(result)())
    return at


def _listed(history: RecordedHistory | None) -> set[str]:
    assert history is not None and history.state is not None
    return set(history.state.counters)


def test_the_history_follows_the_address_the_tui_reconnects_to(
    own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    former = FakeQbitClient(torrents=_TORRENTS[:1])
    other = FakeQbitClient(torrents=_TORRENTS[1:])
    monkeypatch.setattr(other, "host", "http://y", raising=False)
    clients = [former, other]
    controller = TuiController(client_factory=lambda: clients.pop(0), host=HOST)
    _record(controller)
    # Held back by the recorder: less than a minute after the write.
    last = _record(controller, later=5)

    controller.apply_refresh_failure(APIConnectionError("down"))
    _record(controller, later=10)
    controller.close_history()

    hashes = [torrent["hash"] for torrent in _TORRENTS]
    old = load_history(history_path(HOST))
    assert _listed(old) == set(hashes[:1])
    assert old.state is not None
    assert old.state.seen_at == int(last.timestamp())
    assert _listed(load_history(history_path("http://y"))) == set(hashes[1:])
    assert _listed(controller.state.history.value) == set(hashes[1:])
    assert _listed(controller.collect_history()[0].value) == set(hashes[1:])


def test_a_history_choice_keeps_the_address_that_last_answered(
    own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = FakeQbitClient(torrents=_TORRENTS[1:])
    monkeypatch.setattr(other, "host", "http://y", raising=False)
    clients = [FakeQbitClient(torrents=_TORRENTS[:1]), other]
    controller = TuiController(client_factory=lambda: clients.pop(0), host=HOST)
    _record(controller, later=-120)
    controller.apply_refresh_failure(APIConnectionError("down"))
    moved = _record(controller, later=-60)
    former = history_path(HOST).read_bytes()

    controller.choose_history(True)
    controller.apply_recorded(controller.history_job()())
    controller.close_history()

    assert history_path(HOST).read_bytes() == former
    state = load_history(history_path("http://y")).state
    assert state is not None and state.seen_at > moved.timestamp()


def test_a_history_choice_made_during_a_write_loses_no_reading(
    own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = FakeQbitClient(torrents=_TORRENTS)
    controller = TuiController(client_factory=lambda: client, host=HOST)
    observe = HistoryRecorder.observe

    def chosen_meanwhile(
        recorder: HistoryRecorder, reading: LibraryReading
    ) -> None:
        controller.choose_history(True)
        observe(recorder, reading)

    monkeypatch.setattr(HistoryRecorder, "observe", chosen_meanwhile)

    at = _record(controller)

    assert controller.state.history_write is HistoryWrite.WRITTEN
    state = load_history(history_path(HOST)).state
    assert state is not None and state.seen_at == int(at.timestamp())


def test_what_the_trackers_said_is_dropped_by_a_failed_refresh(
    own_state: Path,
) -> None:
    client = _with_trackers(_REFUSED, _WORKING)
    controller = _controller(client)
    controller.apply_refresh_success(controller.collect_refresh())
    controller.apply_trackers(controller.collect_trackers())

    controller.apply_refresh_failure(APIConnectionError("down"))
    _record(controller)

    history = controller.state.history.value
    assert history is not None and history.state is not None
    assert history.state.unregistered is None


def test_a_source_the_visit_did_not_read_keeps_its_mark() -> None:
    controller = _controller(FakeQbitClient())
    controller.note_history_visit(Visit(1, 2, 3))

    controller.note_history_visit(Visit(events=5))

    assert controller.state.history_seen == (1, 5, 3)


def test_a_new_configuration_drops_everything_read_of_the_former(
    own_state: Path,
) -> None:
    controller = _controller(_with_trackers(_WORKING))
    result = controller.collect_refresh()
    controller.apply_refresh_success(result)
    controller.apply_history(controller.collect_history())
    controller.apply_changes(controller.collect_changes())
    controller.apply_trackers(controller.collect_trackers())
    controller.apply_space(controller.collect_space())
    controller.apply_free_space(controller.collect_free_space())
    controller.note_history_visit(Visit(events=1_700_000_000))
    assert controller.state.free_space.value is not None

    controller.reset_connection("http://y")

    empty = _controller(FakeQbitClient()).state
    for name in (
        "history",
        "history_recording",
        "history_seen",
        "changes",
        "changes_read_at",
        "trackers",
        "space",
        "free_space",
        "load",
    ):
        assert getattr(controller.state, name) == getattr(empty, name), name

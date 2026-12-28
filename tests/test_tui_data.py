"""The data beside the library, as `TuiController` puts it in the state:
the history, the changes, the trackers and the space.

No terminal and no event loop: `tests/test_tui_canvas_app.py` covers when
the canvas reads them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from qbit_ops.history_store import HistoryWrite, history_path
from qbit_ops.tui.state import TuiController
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
    assert controller.state.free_space.value is not None

    controller.reset_connection("http://y")

    empty = _controller(FakeQbitClient()).state
    for name in (
        "history",
        "history_recording",
        "changes",
        "trackers",
        "space",
        "free_space",
        "load",
    ):
        assert getattr(controller.state, name) == getattr(empty, name), name

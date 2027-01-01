"""One request at a time on the client of an instance."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from qbit_ops.tui.canvas.windows.torrent_menu import ConfirmWindow
from qbit_ops.tui.mutations import DeleteChoice, TorrentRequest
from qbit_ops.tui.state import TuiController
from tests.canvas_app import SIZE, app_on, settled, until
from tests.canvas_library import HOST, library_client, torrent
from tests.held import PATIENCE, Held, watched_turns
from tests.support import FakeQbitClient

pytestmark = pytest.mark.tui

_HASH = f"{1:040x}"
_WRITES = {"pause": "torrents_pause", "delete": "torrents_delete"}
_READS = {"listing": "sync_maindata", "detail": "torrents_trackers"}


@pytest.fixture(autouse=True)
def journal(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))


def _client() -> FakeQbitClient:
    return library_client(torrents=[torrent(1, state="uploading")])


def _controller(client: FakeQbitClient) -> TuiController:
    return TuiController(client_factory=lambda: client, host=HOST)


def _prepared(
    controller: TuiController,
    send: str,
    wanted: Callable[[], bool] = lambda: True,
) -> Callable[[], object]:
    """A send of `send`, previewed and not sent."""
    controller.refresh()
    if send == "pause":
        asked = (TorrentRequest("pause", (_HASH,)),)
        actions = controller.mutations.collect_action_plans(asked)
        assert actions is not None
        return lambda: controller.mutations.apply_action_plans(
            actions, asked, wanted
        )
    deletes = controller.mutations.collect_delete_plans((_HASH,))
    assert deletes is not None
    choice: DeleteChoice = "torrents"
    return lambda: controller.mutations.apply_delete_plan(
        deletes, choice, wanted
    )


def _sent(client: FakeQbitClient, send: str) -> int:
    return sum(name == _WRITES[send] for name, _, _ in client.calls)


def _read(controller: TuiController, read: str) -> object:
    if read == "listing":
        return controller.collect_refresh()
    return controller.collect_torrent_detail(_HASH)


@pytest.mark.parametrize("send", sorted(_WRITES))
@pytest.mark.parametrize("read", sorted(_READS))
def test_a_send_waits_for_the_read_under_way_and_goes_once(
    read: str, send: str
) -> None:
    client = _client()
    controller = _controller(client)
    waited = watched_turns(controller)
    sending = _prepared(controller, send)
    log: list[str] = []
    under_way = Held(client, _READS[read], log)
    write = getattr(client, _WRITES[send])

    def written(*args: Any, **kwargs: Any) -> Any:
        log.append("sent")
        return write(*args, **kwargs)

    setattr(client, _WRITES[send], written)

    with ThreadPoolExecutor(2) as workers:
        reading = workers.submit(_read, controller, read)
        assert under_way.entered.wait(PATIENCE)
        outcome = workers.submit(sending)
        outcome.add_done_callback(lambda _: waited.set())
        assert waited.wait(PATIENCE)
        early = list(log)
        under_way.released.set()
        reading.result(PATIENCE)
        assert outcome.result(PATIENCE) is not None

    assert "sent" not in early
    assert log.index(f"-{_READS[read]}") < log.index("sent")
    assert _sent(client, send) == 1
    assert controller.max_concurrent_remote_operations == 1


@pytest.mark.parametrize("send", sorted(_WRITES))
@pytest.mark.parametrize("read", sorted(_READS))
def test_a_send_given_up_while_it_waits_its_turn_sends_nothing(
    read: str, send: str
) -> None:
    client = _client()
    controller = _controller(client)
    waited = watched_turns(controller)
    wanted = threading.Event()
    wanted.set()
    sending = _prepared(controller, send, wanted.is_set)
    under_way = Held(client, _READS[read])

    with ThreadPoolExecutor(2) as workers:
        reading = workers.submit(_read, controller, read)
        assert under_way.entered.wait(PATIENCE)
        outcome = workers.submit(sending)
        outcome.add_done_callback(lambda _: waited.set())
        assert waited.wait(PATIENCE)
        wanted.clear()
        under_way.released.set()
        reading.result(PATIENCE)
        assert outcome.result(PATIENCE) is None

    assert _sent(client, send) == 0


@pytest.mark.parametrize("send", sorted(_WRITES))
def test_no_read_leaves_while_a_send_is_under_way(send: str) -> None:
    client = _client()
    controller = _controller(client)
    waited = watched_turns(controller)
    sending = _prepared(controller, send)
    log: list[str] = []
    under_way = Held(client, _WRITES[send], log)
    listing = client.sync_maindata

    def read(*args: Any, **kwargs: Any) -> Any:
        log.append("read")
        return listing(*args, **kwargs)

    client.sync_maindata = read  # type: ignore[method-assign]

    with ThreadPoolExecutor(2) as workers:
        outcome = workers.submit(sending)
        assert under_way.entered.wait(PATIENCE)
        reading = workers.submit(controller.collect_refresh)
        reading.add_done_callback(lambda _: waited.set())
        assert waited.wait(PATIENCE)
        early = list(log)
        under_way.released.set()
        outcome.result(PATIENCE)
        reading.result(PATIENCE)

    assert "read" not in early
    assert log.index(f"-{_WRITES[send]}") < log.index("read")
    assert controller.max_concurrent_remote_operations == 1


def test_a_hold_given_up_leaves_its_turn_to_the_others() -> None:
    client = _client()
    controller = _controller(client)
    controller.refresh()
    waited = watched_turns(controller)
    under_way = Held(client, _READS["detail"])

    def give_up() -> None:
        with (
            pytest.raises(TimeoutError),
            controller.requests_held_back(lambda: False),
        ):
            pass

    with ThreadPoolExecutor(2) as workers:
        detail = workers.submit(_read, controller, "detail")
        assert under_way.entered.wait(PATIENCE)
        give_up()
        waited.clear()
        listing = workers.submit(_read, controller, "listing")
        assert waited.wait(PATIENCE)
        # Behind one which waits already.
        give_up()
        under_way.released.set()
        detail.result(PATIENCE)
        listing.result(PATIENCE)


async def test_quitting_while_a_send_waits_its_turn_sends_nothing() -> None:
    client = _client()
    app = app_on(client)
    waited = watched_turns(app.controller)
    ended = threading.Event()
    apply = app.controller.mutations.apply_action_plans

    def applied(*args: Any) -> Any:
        try:
            return apply(*args)
        finally:
            ended.set()

    app.controller.mutations.apply_action_plans = applied  # type: ignore[method-assign]
    async with app.run_test(size=SIZE) as pilot:
        await settled(pilot, app)
        await pilot.press("2", "a", "p")
        await settled(pilot, app)
        window = app.shell.stage.window
        assert isinstance(window, ConfirmWindow)
        await until(pilot, lambda: window.change.ready)
        under_way = Held(client, "sync_maindata")
        app.shell.stage.refresh()
        await until(pilot, under_way.entered.is_set)
        await pilot.press("enter")
        await until(pilot, waited.is_set)
        await pilot.press("ctrl+q")

    under_way.released.set()
    assert ended.wait(PATIENCE)
    assert _sent(client, "pause") == 0

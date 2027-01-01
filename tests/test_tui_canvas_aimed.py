"""What a preview reads, and what one given up leaves behind."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from qbit_core.errors import QbitAuthenticationError
from qbit_ops.tui.canvas.windows.change import ChangeSheet
from qbit_ops.tui.canvas.windows.torrent_menu import ConfirmWindow
from qbit_ops.tui.state import ConnectionState
from tests.canvas_app import SIZE, app_on, settled, until
from tests.canvas_library import library_client, screen, shell_on, torrent, wait
from tests.held import PATIENCE, Held, watched_turns
from tests.support import FakeQbitClient
from tests.test_tui_canvas_actions import _aim, _keys, _sent, _window

pytestmark = pytest.mark.tui


@pytest.fixture(autouse=True)
def journal(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))


def _hash(number: int) -> str:
    return f"{number:040x}"


def _downloading(*numbers: int) -> list[dict[str, Any]]:
    return [torrent(number, state="downloading") for number in numbers]


def _sorted_client() -> FakeQbitClient:
    return library_client(
        torrents=[torrent(1, state="uploading", category="")],
        categories={"films": {}},
    )


@pytest.mark.parametrize(
    "delta_loses_removals", [False, True], ids=["unrefreshed", "lost removal"]
)
def test_a_preview_follows_qbittorrent_and_not_the_list_kept(
    delta_loses_removals: bool,
) -> None:
    client = library_client(torrents=_downloading(1, 2, 3))
    if delta_loses_removals:
        listed = client.sync_maindata

        def lossy(rid: str | int = 0) -> dict[str, Any]:
            response = listed(rid)
            response.pop("torrents_removed", None)
            return response

        client.sync_maindata = lossy  # type: ignore[method-assign]
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, 1, 2, 3)
    client.torrents = [
        torrent(2, state="stoppedDL"),
        *_downloading(3, 4),
    ]
    if delta_loses_removals:
        shell.stage.refresh()
        wait(shell, 1)
        kept = shell.stage.controller.listed_torrents
        assert _hash(1) in {each["hash"] for each in kept}

    _keys(shell, "a", "p")

    shown = _window(shell).change.shown
    assert shown is not None
    (plan,) = shown.plans
    assert [change.hash for change in plan.changes] == [_hash(3)]
    assert {skip.hash: skip.reason for skip in plan.skipped} == {
        _hash(1): "not_found",
        _hash(2): "already_stopped",
    }
    _keys(shell, "enter")
    assert _sent(client) == [("torrents_pause", [_hash(3)])]


def test_torrents_gone_since_are_not_said_to_be_done_already() -> None:
    client = library_client(torrents=_downloading(1, 2))
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, 1, 2)
    client.torrents = []

    _keys(shell, "a", "p")

    drawn = screen(shell)
    assert "gone" in drawn
    assert "already" not in drawn
    _keys(shell, "enter")
    assert _sent(client) == []


async def test_previews_given_up_while_they_wait_are_never_read() -> None:
    client = library_client(torrents=_downloading(1))
    app = app_on(client)
    waited = watched_turns(app.controller)
    async with app.run_test(size=SIZE) as pilot:
        await settled(pilot, app)
        await pilot.press("2")
        under_way = Held(client, "sync_maindata")
        app.shell.stage.refresh()
        await until(pilot, under_way.entered.is_set)
        reads = client.torrents_info_calls
        await pilot.press("a", "p")
        await until(pilot, waited.is_set)
        await pilot.press("escape")
        for _ in range(3):
            await pilot.press("a", "p", "escape")
        await pilot.press("a", "p")

        under_way.released.set()
        window = app.shell.stage.window
        assert isinstance(window, ConfirmWindow)
        await until(pilot, lambda: window.change.ready)

        assert client.torrents_info_calls == reads + 1


async def test_quitting_while_a_preview_waits_its_turn_reads_nothing() -> None:
    client = library_client(torrents=_downloading(1))
    app = app_on(client)
    waited = watched_turns(app.controller)
    ended = threading.Event()
    collect = app.controller.mutations.collect_action_plans

    def collected(*args: Any) -> Any:
        try:
            return collect(*args)
        finally:
            ended.set()

    app.controller.mutations.collect_action_plans = collected  # type: ignore[method-assign]
    async with app.run_test(size=SIZE) as pilot:
        await settled(pilot, app)
        await pilot.press("2")
        under_way = Held(client, "sync_maindata")
        app.shell.stage.refresh()
        await until(pilot, under_way.entered.is_set)
        reads = client.torrents_info_calls
        await pilot.press("a", "p")
        await until(pilot, waited.is_set)
        await pilot.press("ctrl+q")

    under_way.released.set()
    assert ended.wait(PATIENCE)
    assert client.torrents_info_calls == reads


async def test_escape_while_the_settings_are_read_closes_the_sheet() -> None:
    client = _sorted_client()
    app = app_on(client)
    async with app.run_test(size=SIZE) as pilot:
        await settled(pilot, app)
        await pilot.press("2")
        await settled(pilot, app)
        settings = Held(client, "app_preferences")
        await pilot.press("a", "c", "up")
        await until(pilot, settings.entered.is_set)
        assert isinstance(app.shell.stage.window, ChangeSheet)

        await pilot.press("escape")
        settings.released.set()
        await settled(pilot, app)

        assert app.shell.stage.window is None
        await pilot.press("enter")
        await settled(pilot, app)

    assert "torrents_set_category" not in {name for name, _, _ in client.calls}


def test_a_login_refused_reading_the_settings_is_not_tried_again() -> None:
    client = _sorted_client()
    shell = shell_on(client)
    shell.press_key("2")
    refusal = QbitAuthenticationError("refused")
    vars(refusal)["refused_login"] = True
    client.transfer_settings_error = refusal

    _keys(shell, "a", "c", "up")
    wait(shell, 1)

    sheet = shell.stage.window
    assert isinstance(sheet, ChangeSheet)
    assert sheet.change.again
    _keys(shell, "enter")
    assert "torrents_set_category" not in {name for name, _, _ in client.calls}

    def ended(*args: Any, **kwargs: Any) -> Any:
        raise QbitAuthenticationError("session ended")

    client.sync_maindata = ended  # type: ignore[method-assign]
    shell.stage.controller.refresh()

    # A session that ends is owed one login, unless one was refused.
    connection = shell.stage.controller.state.connection
    assert connection is ConnectionState.AUTH_FAILED

"""The TUI category preview says which files move, and where to."""

import threading
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Static

from qbit_core.errors import QbitAuthenticationError
from qbit_ops.tui.app import QbitOpsTuiApp
from qbit_ops.tui.modals.preview import AimingScreen, PreviewScreen
from tests.support import FakeQbitClient, make_torrent
from tests.test_tui_app import (
    WAIT_TIMEOUT,
    _app,
    _goto_torrents,
    _held_event,
    _release_held_calls,  # noqa: F401  (autouse: releases every held call)
    _settle,
    asyncio_wait_for_event,
)

_HASH = "a" * 40


def _client(save_path_of_tv: str = "/media/tv") -> FakeQbitClient:
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=_HASH,
                category="old",
                auto_tmm=True,
                save_path="/data/old",
                has_metadata=True,
            )
        ],
        categories={"tv": {"savePath": save_path_of_tv}},
    )
    client.preferences = {
        "save_path": "/data",
        "torrent_changed_tmm_enabled": True,
    }
    return client


async def _actions_then_close(app: QbitOpsTuiApp, pilot: Pilot[None]) -> None:
    """Select the torrent. Opening the Actions menu is what binds the
    selection to this client."""
    await _settle(app, pilot)
    await _goto_torrents(app, pilot)
    await pilot.press("space", "a")
    await pilot.pause()
    await pilot.press("escape")
    await pilot.pause()


async def _preview(
    app: QbitOpsTuiApp,
    pilot: Pilot[None],
    action: Any,
    category: str | None,
) -> str:
    """Select the torrent, open the preview, return the text it shows."""
    await _actions_then_close(app, pilot)
    app._open_preview_for_action(action, (_HASH,), category=category)
    await _settle(app, pilot)
    assert isinstance(app.screen, PreviewScreen)
    return " ".join(str(widget.render()) for widget in app.screen.query(Static))


@pytest.mark.parametrize(
    ("action", "category", "destination"),
    [("category_set", "tv", "/media/tv"), ("category_clear", None, "/data")],
)
async def test_the_category_preview_says_where_the_files_go(
    action: Any, category: str | None, destination: str
) -> None:
    app = _app(_client())

    async with app.run_test(size=(120, 40)) as pilot:
        shown = await _preview(app, pilot, action, category)

        screen = app.screen
        assert isinstance(screen, PreviewScreen)
        assert screen.plan.moves is not None
        assert screen.plan.moves.moving == (_HASH,)
        assert destination in shown


@pytest.mark.parametrize(
    ("action", "category", "reads"),
    [("category_set", "tv", 1), ("category_clear", None, 0)],
)
async def test_a_category_preview_reads_the_settings_once(
    action: Any, category: str | None, reads: int
) -> None:
    client = _client()
    app = _app(client)

    async with app.run_test(size=(120, 40)) as pilot:
        await _actions_then_close(app, pilot)
        before = len(client.calls)

        app._open_preview_for_action(action, (_HASH,), category=category)
        await _settle(app, pilot)

        names = [name for name, _, _ in client.calls[before:]]
        assert names.count("torrents_info") == 1
        assert names.count("app_preferences") == 1
        assert names.count("torrents_categories") == reads


async def test_escape_while_the_settings_are_read_opens_nothing() -> None:
    client = _client()
    app = _app(client)
    reading = threading.Event()
    release = _held_event()
    answer = client.app_preferences

    def held() -> dict[str, Any]:
        reading.set()
        assert release.wait(WAIT_TIMEOUT)
        return answer()

    async with app.run_test(size=(120, 40)) as pilot:
        await _actions_then_close(app, pilot)
        client.app_preferences = held  # type: ignore[method-assign]
        app._open_preview_for_action("category_set", (_HASH,), category="tv")
        await asyncio_wait_for_event(reading)
        assert isinstance(app.screen, AimingScreen)

        await pilot.press("escape")
        release.set()
        await _settle(app, pilot)

        assert len(app.screen_stack) == 1


async def test_a_login_refused_reading_the_settings_opens_no_preview() -> None:
    client = _client()
    app = _app(client)
    refusal = QbitAuthenticationError("refused")
    vars(refusal)["refused_login"] = True

    async with app.run_test(size=(120, 40)) as pilot:
        await _actions_then_close(app, pilot)
        client.transfer_settings_error = refusal

        app._open_preview_for_action("category_set", (_HASH,), category="tv")
        await _settle(app, pilot)

        assert not isinstance(app.screen, PreviewScreen)
        # Recorded: no login is sent again until the connection is reset.
        assert app.controller._current_refusal is refusal


async def test_the_preview_shows_a_destination_as_text_never_as_markup() -> (
    None
):
    app = _app(_client("/m/[red]x\x1b[2J"))

    async with app.run_test(size=(120, 40)) as pilot:
        shown = await _preview(app, pilot, "category_set", "tv")

        assert "[red]x" in shown
        assert "\x1b" not in shown

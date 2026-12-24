"""The TUI category preview says which files move, and where to."""

from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Static

from qbit_ops.tui.app import QbitOpsTuiApp
from qbit_ops.tui.modals.preview import PreviewScreen
from tests.support import FakeQbitClient, make_torrent
from tests.test_tui_app import _app, _goto_torrents, _settle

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


async def _preview(
    app: QbitOpsTuiApp,
    pilot: Pilot[None],
    action: Any,
    category: str | None,
) -> str:
    """Select the torrent, open the preview, return the text it shows."""
    await _settle(app, pilot)
    await _goto_torrents(app, pilot)
    # Opening the Actions menu is what binds the selection to this client.
    await pilot.press("space", "a")
    await pilot.pause()
    await pilot.press("escape")
    await pilot.pause()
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


async def test_the_preview_shows_a_destination_as_text_never_as_markup() -> (
    None
):
    app = _app(_client("/m/[red]x\x1b[2J"))

    async with app.run_test(size=(120, 40)) as pilot:
        shown = await _preview(app, pilot, "category_set", "tv")

        assert "[red]x" in shown
        assert "\x1b" not in shown

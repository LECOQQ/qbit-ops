"""A preview the library makes impossible to build."""

from __future__ import annotations

from typing import Any

import pytest

from qbit_ops.tui.canvas.windows.delete import DeleteWindow
from qbit_ops.tui.canvas.windows.torrent_menu import ConfirmWindow
from tests.canvas_app import SIZE, app_on, screen_of, settled, until
from tests.canvas_library import library_client, torrent

pytestmark = pytest.mark.tui

_MARKER = "UNMISTAKABLE-passkey"
_TRACKER = f"http://tracker.example/{_MARKER}/announce"


class _Unreadable:
    def __str__(self) -> str:
        raise ValueError(f"unreadable value of {_TRACKER}")


@pytest.fixture(autouse=True)
def journal(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))


@pytest.mark.parametrize("field", ["name", "category"])
@pytest.mark.parametrize(
    ("entry", "opened"),
    [("p", ConfirmWindow), ("d", DeleteWindow)],
    ids=["pause", "delete"],
)
async def test_a_preview_that_cannot_be_built_leaves_the_app_open(
    field: str, entry: str, opened: type
) -> None:
    client = library_client(torrents=[torrent(1, state="uploading")])
    app = app_on(client)
    async with app.run_test(size=SIZE) as pilot:
        await settled(pilot, app)
        await pilot.press("2")
        await settled(pilot, app)
        client.torrents = [
            {**torrent(1, tracker=_TRACKER), field: _Unreadable()}
        ]
        await pilot.press("a", entry)
        await settled(pilot, app)
        window = app.shell.stage.window
        assert isinstance(window, opened)
        assert isinstance(window, ConfirmWindow | DeleteWindow)
        await until(pilot, lambda: bool(window.change.unread))

        assert app.is_running
        assert window.change.shown is None
        assert _MARKER not in screen_of(app)

        await pilot.press("enter")
        await settled(pilot, app)

    sent = {name for name, _, _ in client.calls}
    assert not sent & {"torrents_pause", "torrents_delete"}

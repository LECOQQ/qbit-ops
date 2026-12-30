"""What the canvas leaves as it was: the page under a window, the view across
pages and sizes, and the library it has no reason to read again."""

from __future__ import annotations

import re

import pytest

from qbit_ops.tui.canvas.shell import Shell
from tests.canvas_app import SIZE, app_on, screen_of, settled, until
from tests.canvas_library import (
    library_client,
    read_again,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.support import FakeQbitClient

pytestmark = pytest.mark.tui

_SIZES = [(80, 24), (100, 30), (119, 35)]


def _client() -> FakeQbitClient:
    return library_client(
        torrents=[
            torrent(n, category="films" if n % 2 else "music", size=n * 1024**2)
            for n in range(1, 8)
        ]
    )


def _press(shell: Shell, *keys: str) -> None:
    for key in keys:
        shell.press_key(key)
        wait(shell, 0.3)
        screen(shell)


def _rows(said: str, edge: str = "[ ▎]", mark: str = "[ ●]") -> list[str]:
    """The torrents listed, from top to bottom."""
    return re.findall(rf"^{edge}{mark} (example-\d+\.iso)", said, re.MULTILINE)


@pytest.mark.parametrize("opening", [("?",), ("o",), ("i",), ("a", "p")])
def test_a_digit_under_a_window_leaves_the_page(
    opening: tuple[str, ...],
) -> None:
    shell = shell_on(_client())
    _press(shell, "2", *opening)
    window, page = shell.stage.window, shell.page
    assert window is not None

    for digit in "13452":
        _press(shell, digit)
        assert shell.page is page

    assert shell.stage.window is window


@pytest.mark.parametrize("size", _SIZES)
def test_the_filters_are_whole_on_a_small_terminal(
    size: tuple[int, int],
) -> None:
    shell = shell_on(_client())
    screen(shell, *size)
    for key in "2f":
        shell.press_key(key)
        wait(shell, 0.3)

    for _section in range(5):
        lines = screen(shell, *size).split("\n")
        top = next(n for n, line in enumerate(lines) if "╭" in line)
        left = lines[top].index("╭")
        # The sheet closes above the two lines of the footer.
        assert any(line[left : left + 1] == "╰" for line in lines[top:-2])
        assert "Done" in lines[-1] and "Cancel" in lines[-1]
        shell.press_key("tab")
        wait(shell, 0.3)


def test_another_size_keeps_the_cursor_the_detail_and_the_selection() -> None:
    shell = shell_on(_client())
    _press(shell, "2", "down", "down", "space", "enter")
    said = screen(shell)
    (cursor,) = _rows(said, "▎")
    (marked,) = _rows(said, mark="●")
    assert cursor != marked

    for size in [(80, 24), (160, 45), (120, 36)]:
        screen(shell, *size)
        wait(shell, 0.4)
        said = screen(shell, *size)
        assert _rows(said, "▎") == [cursor]
        assert _rows(said, mark="●") == [marked]
        assert "1 selected" in said
        assert "esc Close" in said


def test_the_view_survives_other_pages_another_size_and_a_reading() -> None:
    shell = shell_on(_client())
    # Another order, a filter, a search and a cursor off the first line.
    _press(shell, "2", "right", "f", *"films", "enter")
    _press(shell, "/", "space", *"example", "enter", "down", "down")
    wait(shell, 3)
    before = screen(shell)
    assert "category:films example" in before
    assert len(_rows(before)) == 4
    assert _rows(before, "▎") != _rows(before)[:1]

    _press(shell, "1", "3", "4", "5", "2")
    screen(shell, 80, 24)
    wait(shell, 0.4)
    read_again(shell)
    wait(shell, 3)

    assert screen(shell) == before


async def test_ctrl_p_opens_nothing() -> None:
    app = app_on(_client())
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        await until(pilot, lambda: "example-1.iso" in screen_of(app))
        await settled(pilot, app)
        page = app.shell.page

        await pilot.press("ctrl+p")
        await settled(pilot, app)

        assert len(app.screen_stack) == 1
        assert app.shell.stage.window is None
        assert app.shell.page is page


async def test_pages_an_order_and_a_size_read_the_library_no_further() -> None:
    client = _client()
    app = app_on(client, refresh_interval=3600)

    def listings() -> int:
        return sum(name == "sync_maindata" for name, _, _ in client.calls)

    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        await until(pilot, lambda: "example-1.iso" in screen_of(app))
        await settled(pilot, app)
        read = listings()
        assert read

        for key in ["1", "3", "4", "5", "2", "right", "right", "left"]:
            await pilot.press(key)
            await settled(pilot, app)
        await pilot.resize_terminal(80, 24)
        await settled(pilot, app)
        await pilot.resize_terminal(*SIZE)
        await settled(pilot, app)

        assert listings() == read


async def test_a_comma_is_written_in_the_search() -> None:
    app = app_on(_client())
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        await until(pilot, lambda: "example-1.iso" in screen_of(app))

        await pilot.press("slash", "a", "comma", "b")
        await settled(pilot, app)

        assert app.shell.stage.window is None
        assert app.shell.page.typing
        assert "a,b" in screen_of(app)

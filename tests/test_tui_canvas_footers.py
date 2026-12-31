"""The footer of each page and window, whole: the keys, their words and
their order, at the widths they are drawn for."""

from __future__ import annotations

import re

import pytest

from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.state import ConnectionState
from tests.canvas_library import (
    library_client,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.test_tui_canvas_history import _events
from tests.test_tui_canvas_history import _shell as _on_the_history
from tests.test_tui_canvas_instances import _read_row
from tests.test_tui_canvas_trackers import client_of, shell_with

pytestmark = pytest.mark.tui

SIZES = [(120, 36), (160, 45)]

_ALWAYS = ["i Stats", "t Theme", "q Quit"]
#: The star shows where all the keys of the page fit beside it.
_STARRED = ["* Star", *_ALWAYS]
_VIEW = "tab/shift tab View"
_SELECTION = [_VIEW, "esc Deselect", "space Select", "a Actions"]
_DETAIL = [_VIEW, "esc Close", "r Read Again"]
_REST = [
    "←→ Sort",
    _VIEW,
    "enter Details",
    "space Select",
    "a Actions",
    "+ Add",
    "? Help",
]
_NARROWED = [
    "←→ Sort",
    _VIEW,
    "enter Details",
    "esc Back",
    "space Select",
    "a Actions",
    "? Help",
]
_LIMITS = "space Alternative Limits"
_FOLDER = ["↑↓←→ Move", "tab/shift tab Folder"]
_TAKEN = ["space Select", "a Actions", "? Help"]


def _same(*said: str) -> tuple[list[str], list[str]]:
    """A line both widths hold whole."""
    return list(said), list(said)


def _whole(*said: str) -> tuple[list[str], list[str]]:
    """The keys of a page both widths hold, the star at the larger one."""
    return [*said, *_ALWAYS], [*said, *_STARRED]


#: The keys that lead there, and the line at 120 then 160 columns.
_FOOTERS: dict[str, tuple[str, tuple[list[str], list[str]]]] = {
    "torrents": (
        "2 down",
        ([*_REST, *_ALWAYS], ["↑↓ Move", *_REST, *_STARRED]),
    ),
    "torrents, a view": (
        "2 tab",
        ([*_NARROWED, *_ALWAYS], ["↑↓ Move", *_NARROWED, *_STARRED]),
    ),
    "torrents, one selected": (
        "2 space",
        _whole("↑↓ Move", *_SELECTION, "h Copy Hash", "? Help"),
    ),
    "torrents, two selected": (
        "2 space down space",
        (
            [*_SELECTION, "h Copy Hashes", "? Help", *_ALWAYS],
            ["↑↓ Move", *_SELECTION, "h Copy Hashes", "? Help", *_STARRED],
        ),
    ),
    "torrents, detail": (
        "2 enter",
        _whole("↑↓ Move", *_DETAIL, "h Copy Hash", "a Actions", "? Help"),
    ),
    "torrents, detail of a selection": (
        "2 space down space enter",
        _whole("↑↓ Move", *_DETAIL, "h Copy Hashes", "a Actions", "? Help"),
    ),
    "torrents, typing": (
        "2 / c",
        _same("↑↓ Move", "tab Complete", "enter Keep", "esc Clear"),
    ),
    "overview": (
        "",
        _same(
            "↑↓ Country",
            "←→ Turn",
            "tab/shift tab Section",
            "+ Add",
            "? Help",
            *_STARRED,
        ),
    ),
    "overview, a country": (
        "down",
        _whole(
            "↑↓ Country",
            "←→ Turn",
            "tab/shift tab Section",
            "enter Its Peers",
            "esc Back",
            "+ Add",
            "? Help",
        ),
    ),
    "space": ("4", _whole(*_FOLDER, "enter Open films", *_TAKEN)),
    "space, a folder open": (
        "4 enter",
        (
            [_FOLDER[1], "enter Torrents", "esc Back", *_TAKEN, *_ALWAYS],
            [*_FOLDER, "enter Torrents", "esc Back", *_TAKEN, *_STARRED],
        ),
    ),
    "history": (
        "",
        _same("↑↓ Move", "←→ Day", _VIEW, "? Help", *_STARRED),
    ),
    "instances": (
        "o",
        _same("↑↓ Move", "enter Show", "o Manage", "esc Close"),
    ),
    "instances, the entry": (
        "o down down",
        _same("↑↓ Move", "enter Open", "o Manage", "esc Close"),
    ),
    "manage": (
        "o o",
        _same(
            "↑↓ Move",
            "enter Show",
            _LIMITS,
            "e Edit",
            "b Back Up",
            "r Restore",
            "+ Add",
            "esc Close",
        ),
    ),
    "statistics": ("i", _same("enter Done")),
    # Its few peers fit: there is nothing to scroll.
    "peers": ("down enter", _same("enter Done")),
}


def _opened(page: str) -> Shell:
    """The shell of `page`, before its keys."""
    if page.startswith("space"):
        films = [torrent(number, category="films") for number in (1, 2)]
        shell = shell_on(library_client(torrents=films))
        controller = shell.stage.controller
        controller.apply_space(controller.collect_space())
        return shell
    if page.startswith(("instances", "manage")):
        rows = (
            _read_row("home", current=True),
            _read_row("attic", ConnectionState.RECONNECTING),
        )
        return shell_on(library_client(), instances=lambda: rows)
    if page == "history":
        return _on_the_history(_events())
    return shell_on(library_client())


def _reached(page: str, keys: str) -> Shell:
    shell = _opened(page)
    for key in keys.split():
        # A key answers to the image on screen.
        screen(shell)
        shell.press_key(key)
        wait(shell, 1)
    return shell


@pytest.mark.parametrize("page", _FOOTERS)
def test_a_footer_is_its_keys_and_no_other(page: str) -> None:
    keys, expected = _FOOTERS[page]
    shell = _reached(page, keys)

    for size, said in zip(SIZES, expected, strict=True):
        line = screen(shell, *size).split("\n")[-1]
        assert re.split(r" {2,}", line.strip()) == said, size


@pytest.mark.parametrize("keys", ["1", "2", "2 space", "3", "4", "5"])
def test_every_page_says_how_to_quit_and_the_star_leaves_first(
    keys: str,
) -> None:
    shell = _reached("space", keys)

    for width in range(80, 201, 4):
        line = screen(shell, width, 24).split("\n")[-1].rstrip()
        assert line.endswith("q Quit"), width
        said = [f"{h.key} {h.label}" for h in shell.page.hints() if h]
        assert "* Star" not in line or all(one in line for one in said)

    assert "* Star" in line


@pytest.mark.parametrize("size", SIZES)
def test_the_history_keeps_the_room_of_undo_before_its_help(
    size: tuple[int, int],
) -> None:
    line = screen(_reached("history", ""), *size).split("\n")[-1]

    assert f"{_VIEW}{' ' * 9}? Help" in line


@pytest.mark.parametrize("size", SIZES)
def test_the_help_of_trackers_stands_apart_from_its_acts(
    size: tuple[int, int],
) -> None:
    line = screen(shell_with(client_of()), *size).split("\n")[-1]

    moving = re.search(r"enter Torrents( +)", line)
    acting = re.search(r"a Actions( +)\? Help", line)
    assert moving and acting and acting[1] == moving[1]


def test_read_again_stays_a_key_and_stays_in_the_help() -> None:
    shell = _reached("torrents", "2 down")
    assert "r Read Again" not in screen(shell)

    shell.press_key("?")

    assert "Read Again" in screen(shell)

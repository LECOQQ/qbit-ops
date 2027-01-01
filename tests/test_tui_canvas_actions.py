"""Acting on torrents from the canvas."""

from __future__ import annotations

import ast
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi

from qbit_core.features.category_moves import describe_category_moves
from qbit_core.features.history import RecordedHistory
from qbit_ops import changes_store
from qbit_ops.tui import formatting
from qbit_ops.tui.canvas.colours import mix
from qbit_ops.tui.canvas.frame import MOST_READ, Cell, Frame, width_of
from qbit_ops.tui.canvas.menu import Menu
from qbit_ops.tui.canvas.pages.torrents import TorrentsPage
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import MOVING, reason
from qbit_ops.tui.canvas.window import capped
from qbit_ops.tui.canvas.windows import delete as delete_window
from qbit_ops.tui.canvas.windows.change import (
    UNCONFIRMED,
    ChangeSheet,
    left_out,
)
from qbit_ops.tui.canvas.windows.delete import DeleteWindow
from qbit_ops.tui.canvas.windows.torrent_menu import ConfirmWindow
from qbit_ops.tui.canvas.windows.undo import UndoWindow
from qbit_ops.tui.data import Reading, read_failure
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.mutations import FreshDeletePlans, TorrentRequest
from qbit_ops.tui.state import TuiController
from tests.canvas_library import (
    HOST,
    library_client,
    read_again,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.support import FakeQbitClient

pytestmark = pytest.mark.tui

_WRITES = ("torrents_pause", "torrents_start", "torrents_reannounce")


@pytest.fixture(autouse=True)
def journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))


def _hash(number: int) -> str:
    return f"{number:040x}"


def _client() -> FakeQbitClient:
    return library_client(
        torrents=[
            torrent(1, state="stoppedUP", added_on=100),
            torrent(2, state="stalledUP", added_on=200),
            torrent(3, state="uploading", added_on=300),
            torrent(4, state="stalledDL", progress=0.4, added_on=400),
        ]
    )


@pytest.fixture
def client() -> FakeQbitClient:
    return _client()


@pytest.fixture
def shell(client: FakeQbitClient) -> Shell:
    shell = shell_on(client)
    shell.press_key("2")
    return shell


class Later:
    """Work away from the image, done when asked."""

    def __init__(self) -> None:
        self.pending: list[tuple[Callable[[], Any], Callable[..., None]]] = []

    def __call__(
        self, work: Callable[[], Any], done: Callable[..., None]
    ) -> bool:
        if self.pending:
            return False
        self.pending.append((work, done))
        return True

    def go(self) -> None:
        work, done = self.pending.pop()
        try:
            result = work()
        except Exception as error:
            done(None, error)
        else:
            done(result, None)


def _sent(client: FakeQbitClient) -> list[tuple[str, list[str]]]:
    return [
        (name, sorted(args[0]))
        for name, args, _ in client.calls
        if name in _WRITES
    ]


def _page(shell: Shell) -> TorrentsPage:
    assert isinstance(shell.page, TorrentsPage)
    return shell.page


def _show(shell: Shell) -> None:
    """Draw the image and the next one, from which the delay counts."""
    screen(shell)
    wait(shell, 0.05)
    screen(shell)


def _read(shell: Shell) -> None:
    """Show the image, then leave it on screen long enough to be read."""
    _show(shell)
    wait(shell, 1.1)


def _keys(shell: Shell, *keys: str) -> None:
    for key in keys:
        # A confirmation waits for its preview to have been read.
        if key == "enter":
            _read(shell)
        shell.press_key(key)
        wait(shell, 0.1)


def _aim(shell: Shell, *numbers: int) -> None:
    _page(shell).selected = {_hash(number) for number in numbers}


def _window(shell: Shell) -> ConfirmWindow:
    window = shell.stage.window
    assert isinstance(window, ConfirmWindow)
    return window


def _dim(shell: Shell) -> set[str]:
    menu = shell.stage.window
    assert isinstance(menu, Menu)
    return {e.label for group in menu.groups for e in group if e.off}


@pytest.mark.parametrize(
    ("key", "write", "changed"),
    [
        ("p", "torrents_pause", [2, 3]),
        ("r", "torrents_start", [1]),
        ("n", "torrents_reannounce", [1, 2, 3]),
    ],
)
def test_an_action_is_sent_once_confirmed_and_not_before(
    shell: Shell,
    client: FakeQbitClient,
    key: str,
    write: str,
    changed: list[int],
) -> None:
    _aim(shell, 1, 2, 3)

    _keys(shell, "a", key)
    _read(shell)
    assert _window(shell).change.ready
    assert _sent(client) == []
    _keys(shell, "enter")

    assert _sent(client) == [(write, [_hash(n) for n in changed])]
    assert shell.stage.window is None
    assert _page(shell).selected == {_hash(1), _hash(2), _hash(3)}
    notice = shell.stage.notice
    assert notice is not None
    assert notice.good


@pytest.mark.parametrize("leave", ["escape", "close"])
def test_leaving_the_question_sends_nothing(
    shell: Shell, client: FakeQbitClient, leave: str
) -> None:
    _keys(shell, "a", "p")

    if leave == "escape":
        _keys(shell, "escape")
    else:
        shell.stage.close()

    assert shell.stage.window is None
    assert _sent(client) == []


@pytest.mark.parametrize("keys", [("a",), ("a", "p"), ("a", "r")])
def test_no_key_but_the_last_confirmation_sends(
    shell: Shell, client: FakeQbitClient, keys: tuple[str, ...]
) -> None:
    _aim(shell, 1, 2)

    _keys(shell, *keys, "space", "y", "q", "a", "p", "down", "tab")

    assert _sent(client) == []


def test_leaving_between_the_confirmation_and_the_send_sends_nothing(
    shell: Shell, client: FakeQbitClient
) -> None:
    _keys(shell, "a", "p")
    shell.stage.run = later = Later()

    _keys(shell, "enter", "escape")
    later.go()

    assert _sent(client) == []
    notice = shell.stage.notice
    assert notice is not None
    assert not notice.good


def test_closing_the_tui_between_confirmation_and_send_sends_nothing(
    shell: Shell, client: FakeQbitClient
) -> None:
    _keys(shell, "a", "p")
    shell.stage.run = later = Later()
    _keys(shell, "enter")

    shell.stage.leaving = lambda: True
    later.go()

    assert _sent(client) == []


@pytest.mark.parametrize("change", ["gone", "stopped", "renamed"])
def test_a_library_changed_since_the_preview_is_shown_again_first(
    shell: Shell, client: FakeQbitClient, change: str
) -> None:
    _aim(shell, 2, 3)
    _keys(shell, "a", "p")
    if change == "gone":
        del client.torrents[2]
    elif change == "stopped":
        client.torrents[2]["state"] = "stoppedUP"
    else:
        client.torrents[2]["name"] = "another.iso"

    _keys(shell, "enter")

    assert _sent(client) == []
    assert _window(shell).change.failure
    _keys(shell, "enter")
    left = [_hash(2), _hash(3)] if change == "renamed" else [_hash(2)]
    assert _sent(client) == [("torrents_pause", left)]


def test_a_torrent_added_since_the_preview_is_not_part_of_it(
    shell: Shell, client: FakeQbitClient
) -> None:
    _aim(shell, 2)
    _keys(shell, "a", "p")
    client.torrents.append(torrent(9, state="uploading"))

    _keys(shell, "enter")

    assert _sent(client) == [("torrents_pause", [_hash(2)])]


def test_nothing_goes_to_a_connection_replaced_since_the_preview(
    shell: Shell, client: FakeQbitClient
) -> None:
    _keys(shell, "a", "p")

    shell.stage.controller.reset_connection(HOST)
    _keys(shell, "enter")

    assert _sent(client) == []
    assert not _window(shell).change.ready
    assert _window(shell).change.failure


def test_nothing_goes_when_the_connection_is_replaced_during_the_send(
    shell: Shell, client: FakeQbitClient
) -> None:
    _keys(shell, "a", "p")
    shell.stage.run = later = Later()
    _keys(shell, "enter")

    shell.stage.controller.reset_connection(HOST)
    later.go()

    assert _sent(client) == []


@pytest.mark.parametrize(
    ("error", "unconfirmed"),
    [
        (qbittorrentapi.APIConnectionError("cut"), True),
        (qbittorrentapi.Forbidden403Error("no"), False),
    ],
)
def test_a_failed_send_says_so_and_is_never_sent_again_by_itself(
    shell: Shell,
    client: FakeQbitClient,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    unconfirmed: bool,
) -> None:
    calls: list[object] = []

    def refuse(torrent_hashes: object) -> None:
        calls.append(torrent_hashes)
        raise error

    monkeypatch.setattr(client, "torrents_pause", refuse)
    _keys(shell, "a", "p", "enter")
    wait(shell, 30)

    window = _window(shell)
    assert len(calls) == 1
    assert ("Not confirmed" in window.change.failure) is unconfirmed
    assert window.change.failure


@pytest.mark.parametrize(
    ("entry", "confirm"), [("p", "enter"), ("d", "down enter")]
)
def test_a_preview_that_cannot_be_read_confirms_nothing(
    shell: Shell,
    client: FakeQbitClient,
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
    confirm: str,
) -> None:
    def refuse(**_: object) -> None:
        raise qbittorrentapi.APIConnectionError("down")

    monkeypatch.setattr(client, "torrents_info", refuse)

    _keys(shell, "a", entry)
    window = shell.stage.window
    assert isinstance(window, ConfirmWindow | DeleteWindow)
    assert window.change.again
    _keys(shell, *confirm.split())

    assert _sent(client) == []
    assert _deleted(client) == []


def test_a_selection_the_view_hides_is_counted_and_acted_on(
    shell: Shell, client: FakeQbitClient
) -> None:
    _aim(shell, 2, 3)
    _keys(shell, "tab", "tab", "tab")  # Stopped: both are hidden

    _keys(shell, "a")
    assert "2 not shown" in screen(shell)
    _keys(shell, "p")
    assert "2 of them not shown" in screen(shell)
    _keys(shell, "enter")

    assert _sent(client) == [("torrents_pause", [_hash(2), _hash(3)])]


def test_a_long_menu_title_keeps_what_is_not_shown(shell: Shell) -> None:
    _aim(shell, 2)
    _keys(shell, "tab", "tab", "tab")  # Stopped: it is hidden

    _keys(shell, "a")

    (title,) = (row for row in screen(shell).splitlines() if "│  exam" in row)
    assert "… (1 not shown)" in title


def test_without_a_selection_the_torrent_under_the_cursor_is_named(
    shell: Shell, client: FakeQbitClient
) -> None:
    under = _page(shell).aimed()

    _keys(shell, "a", "n")
    name = next(t["name"] for t in client.torrents if t["hash"] == under[0])
    assert name in screen(shell)
    _keys(shell, "enter")

    assert _sent(client) == [("torrents_reannounce", list(under))]


@pytest.mark.parametrize(
    ("numbers", "dim"),
    [
        ((1,), {"Pause", "Reannounce"}),
        ((2,), {"Resume"}),
        ((1, 2), set()),
    ],
)
def test_an_entry_that_would_change_nothing_is_dim(
    shell: Shell, numbers: tuple[int, ...], dim: set[str]
) -> None:
    _aim(shell, *numbers)

    _keys(shell, "a")

    assert _dim(shell) == dim


def test_the_menu_copies_the_hashes(shell: Shell) -> None:
    copied: list[str] = []

    def copy(text: str) -> bool:
        copied.append(text)
        return True

    shell.stage.copy = copy
    _aim(shell, 2, 3)

    _keys(shell, "a", "h")

    assert sorted(copied[0].split("\n")) == [_hash(2), _hash(3)]
    assert shell.stage.window is None


def test_an_empty_library_offers_no_action() -> None:
    shell = shell_on(library_client(torrents=[]))
    for tab in ("2", "3"):
        shell.press_key(tab)
        shell.press_key("a")

        assert not isinstance(shell.stage.window, Menu)
        assert "Actions" not in screen(shell).splitlines()[-1]


def test_space_acts_on_the_block_under_the_cursor_or_the_selection(
    client: FakeQbitClient,
) -> None:
    shell = shell_on(client)
    controller = shell.stage.controller
    controller.apply_space(controller.collect_space())
    shell.press_key("4")
    wait(shell, 1)
    assert "Actions" in screen(shell).splitlines()[-1]

    # The largest block, whose torrent is stopped, holds the cursor.
    _keys(shell, "space", "a", "r", "enter")
    selected = sorted(shell.stage.state.selected_hashes)
    assert selected == [_hash(1)]
    assert _sent(client) == [("torrents_start", selected)]

    shell.stage.controller.clear_selection()
    client.calls.clear()
    _keys(shell, "right", "a", "n", "enter")

    ((name, hashes),) = _sent(client)
    assert name == "torrents_reannounce"
    assert hashes == [_hash(2)]


@pytest.mark.parametrize("size", [(120, 36), (160, 45), (200, 60)])
def test_a_hostile_name_stays_text(size: tuple[int, int]) -> None:
    hostile = "[red]boom[/red]\x1b]52;c;AAAA\x07\u202eexe.iso"
    client = library_client(
        torrents=[torrent(1, state="uploading") | {"name": hostile}]
    )
    shell = shell_on(client)
    shell.press_key("2")

    for keys in (("a",), ("p",)):
        _keys(shell, *keys)
        drawn = screen(shell, *size)

        assert "\x1b" not in drawn
        assert "\u202e" not in drawn
        assert "boom" in drawn


def _labelled() -> FakeQbitClient:
    return library_client(
        torrents=[
            torrent(1, state="uploading", category="films", tags="keep"),
            torrent(2, state="uploading", category="", up_limit=1024**2),
            torrent(3, state="uploading", category="films"),
        ],
        categories={"audio": {}, "films": {}},
        tags=["keep", "rare"],
    )


def _opened(client: FakeQbitClient, key: str, *numbers: int) -> Shell:
    """The window of the menu entry `key`, its preview read."""
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, *numbers)
    _keys(shell, "a", key)
    return shell


def _sheet(shell: Shell) -> ChangeSheet:
    window = shell.stage.window
    assert isinstance(window, ChangeSheet)
    return window


def _written(client: FakeQbitClient) -> list[tuple[str, Any]]:
    """Every mutation sent, in order."""
    return [
        (name.removeprefix("torrents_"), kwargs)
        for name, _, kwargs in client.calls
        if name.startswith(("torrents_set", "torrents_add", "torrents_remove"))
    ]


@pytest.mark.parametrize(
    ("numbers", "keys", "sent"),
    [
        ((1,), ("up",), [("set_category", "audio", [1])]),
        # They differ: the cursor starts on the first row.
        ((1, 2), ("down",), [("set_category", "films", [2])]),
        ((1, 3), ("down",), [("set_category", "", [1, 3])]),
        ((1,), ("down", "up"), []),
        ((1, 2), (), []),
    ],
)
def test_a_category_chosen_is_sent_once_set(
    numbers: tuple[int, ...],
    keys: tuple[str, ...],
    sent: list[tuple[str, str, list[int]]],
) -> None:
    client = _labelled()
    shell = _opened(client, "c", *numbers)

    _keys(shell, *keys)
    assert _written(client) == []
    _read(shell)
    assert _sheet(shell).ready() is bool(sent)
    _keys(shell, "enter")

    assert _written(client) == [
        (
            name,
            {"torrent_hashes": [_hash(n) for n in at], "category": category},
        )
        for name, category, at in sent
    ]


@pytest.mark.parametrize(
    ("keys", "sent"),
    [
        # "keep" is on one of the two: untouched, it stays as it is.
        ((), []),
        (("space",), [("add_tags", ["keep"], [2])]),
        (("left",), [("remove_tags", ["keep"], [1])]),
        (("down", "space"), [("add_tags", ["rare"], [1, 2])]),
        (
            ("left", "down", "right"),
            [("add_tags", ["rare"], [1, 2]), ("remove_tags", ["keep"], [1])],
        ),
    ],
)
def test_the_tags_switched_are_added_and_removed(
    keys: tuple[str, ...], sent: list[tuple[str, list[str], list[int]]]
) -> None:
    client = _labelled()
    shell = _opened(client, "t", 1, 2)
    assert "on 1 of 2" in screen(shell)

    _keys(shell, *keys)
    assert _written(client) == []
    _keys(shell, "enter")

    assert _written(client) == [
        (name, {"torrent_hashes": [_hash(n) for n in at], "tags": tags})
        for name, tags, at in sent
    ]


@pytest.mark.parametrize("keys", [("space",), ("left",), ("right",)])
def test_the_count_of_a_tag_some_carry_stays_once_it_is_switched(
    keys: tuple[str, ...],
) -> None:
    shell = _opened(_labelled(), "t", 1, 2)

    _keys(shell, *keys)

    assert "on 1 of 2" in screen(shell)


def test_the_tags_sent_are_named_once_the_list_has_moved_on() -> None:
    tags = [f"tag-{number:02}" for number in range(40)]
    client = library_client(
        torrents=[
            torrent(1, state="uploading", tags="tag-30"),
            torrent(2, state="uploading", tags="tag-30"),
        ],
        tags=tags,
    )
    shell = _opened(client, "t", 1, 2)

    _keys(shell, "space", *["down"] * 30, "space", *["down"] * 8)
    _read(shell)

    drawn = screen(shell)
    assert "tag-00" in drawn
    assert "Adds tag-00. Removes tag-30." in drawn
    _keys(shell, "enter")
    assert _written(client) == [
        (name, {"torrent_hashes": [_hash(1), _hash(2)], "tags": [tag]})
        for name, tag in (("add_tags", "tag-00"), ("remove_tags", "tag-30"))
    ]


def _tagged(number: int, carried: str = "") -> FakeQbitClient:
    """One torrent, and `number` tags to choose from."""
    return library_client(
        torrents=[torrent(1, state="uploading", tags=carried)],
        tags=[f"tag-{n:02}" for n in range(number)],
    )


_SIZES = pytest.mark.parametrize(
    ("width", "height"), [(120, 36), (80, 24)], ids=["large", "small"]
)


def _shown(shell: Shell, width: int, height: int) -> list[str]:
    """The rows on screen. Below the size the shell opens at, those of the
    window drawn alone."""
    if (width, height) == (120, 36):
        return screen(shell).splitlines()
    window = shell.stage.window
    assert window is not None
    frame = Frame(width, height, shell.stage.palette)
    window.draw(frame)
    return frame.text().split("\n")


@_SIZES
@pytest.mark.parametrize("number", [3, 40], ids=["whole list", "cut list"])
def test_no_line_names_the_tags_that_are_all_on_screen(
    number: int, width: int, height: int
) -> None:
    shell = _opened(_tagged(number, "tag-01"), "t", 1)

    _keys(shell, "space", "down", "space")

    drawn = "\n".join(_shown(shell, width, height))
    assert "tag-00" in drawn and "tag-01" in drawn
    assert "Adds " not in drawn and "Removes " not in drawn


@_SIZES
def test_a_tag_sent_and_off_screen_is_named(width: int, height: int) -> None:
    shell = _opened(_tagged(40), "t", 1)

    _keys(shell, "space", *["down"] * 30)

    rows = _shown(shell, width, height)
    assert not any("tag-00" in row and "━" in row for row in rows)
    assert any("Adds tag-00." in row for row in rows)
    assert not any("will change" in row for row in rows)


#: A menu key, a change of value in its window, and where the window stands on
#: a screen of 36 lines with no note: the line of its top edge and its height.
_VALUES = pytest.mark.parametrize(
    ("key", "change", "top", "height"),
    [("t", "space", 10, 14), ("c", "up", 8, 16), ("l", "right", 11, 11)],
    ids=["tags", "category", "limits"],
)


def _valued() -> FakeQbitClient:
    """Two torrents, four tags and five categories to give them. No folder
    moves with a category."""
    categories = ("audio", "books", "data", "films", "linux")
    client = library_client(
        torrents=[
            torrent(n, state="uploading", auto_tmm=False) for n in (1, 2)
        ],
        categories={name: {} for name in categories},
        tags=["archive", "cross-seed", "keep", "rare"],
    )
    client.preferences.update(
        save_path="/data", torrent_changed_tmm_enabled=True
    )
    return client


def _box(shell: Shell) -> tuple[int, int]:
    """The line of the window's top edge, and its height."""
    window = shell.stage.window
    assert window is not None
    rows = shell.draw(120, 36).rows
    left = (120 - window.width) // 2
    top, bottom = (
        next(n for n, row in enumerate(rows) if row[left].glyph == corner)
        for corner in "╭╰"
    )
    return top, bottom - top + 1


@_VALUES
def test_one_torrent_is_not_counted_and_its_window_does_not_move(
    key: str, change: str, top: int, height: int
) -> None:
    shell = _opened(_valued(), key, 1)
    assert _box(shell) == (top, height)
    shell.stage.run = later = Later()

    _keys(shell, change)
    assert _sheet(shell).change.reading
    assert _box(shell) == (top, height)
    later.go()

    assert _box(shell) == (top, height)
    assert _sheet(shell).change.shown
    assert "will change" not in screen(shell)


@_VALUES
def test_several_torrents_are_counted(
    key: str, change: str, top: int, height: int
) -> None:
    shell = _opened(_valued(), key, 1, 2)

    _keys(shell, change)

    assert "2 of 2 will change." in screen(shell)


def test_a_torrent_tags_both_add_to_and_take_from_is_counted_once() -> None:
    client = library_client(
        torrents=[
            torrent(1, state="uploading", tags="old"),
            torrent(2, state="uploading", tags=""),
        ],
        tags=["new", "old"],
    )
    shell = _opened(client, "t", 1, 2)

    # "new" on; "old", carried by one only, on then off.
    _keys(shell, "space", "down", "space", "space")
    said = screen(shell)

    assert said.count("2 of 2 will change.") == 1
    assert said.count("will change.") == 1
    assert "tagged" not in said


def test_one_torrent_the_page_hides_is_still_said_so() -> None:
    client = _labelled()
    shell = shell_on(client)
    shell.press_key("2")
    _keys(shell, "/", *"example-1", "enter")
    _aim(shell, 2)

    _keys(shell, "a", "l", "right")

    drawn = screen(shell)
    assert "1 of them not shown here." in drawn
    assert "will change" not in drawn


@_SIZES
def test_a_line_too_short_names_the_tags_off_screen_first(
    width: int, height: int
) -> None:
    shell = _opened(_tagged(40), "t", 1)

    # The last tag, then the first five: more than a line holds.
    # The row of a new name stands between the last and the first.
    _keys(shell, "up", "up", "space", "down", *["down", "space"] * 5)

    rows = _shown(shell, width, height)
    assert not any("tag-39" in row and "━" in row for row in rows)
    (added,) = [row for row in rows if "Adds " in row]
    assert "tag-39" in added and " more." in added


@_SIZES
def test_the_window_keeps_its_height_as_the_line_comes_and_goes(
    width: int, height: int
) -> None:
    shell = _opened(_tagged(40), "t", 1)
    _keys(shell, "space")

    def laid() -> tuple[list[int], bool]:
        rows = _shown(shell, width, height)
        held = [n for n, row in enumerate(rows) if "━" in row]
        ways = [n for n, row in enumerate(rows) if "Cancel" in row]
        return [held[0], *ways], any("Adds " in row for row in rows)

    before, named = laid()
    assert not named
    _keys(shell, *["down"] * 30)
    after, named = laid()
    assert named
    assert after == before


@pytest.mark.parametrize("name", ["label", "long" * 100])
def test_more_tags_than_a_line_holds_are_counted(name: str) -> None:
    tags = [f"{name}-{number:02}" for number in range(40)]
    client = library_client(
        torrents=[torrent(1, state="uploading", tags=tags[39])], tags=tags
    )
    shell = _opened(client, "t", 1)

    _keys(shell, *["space", "down"] * 12, *["down"] * 27, "space")
    _read(shell)

    rows = screen(shell).splitlines()
    (added,) = [row for row in rows if "Adds " in row]
    found = re.search(r"Adds (.+) and (\d+) more\. *│", added)
    assert found, added
    assert len(found[1].split(", ")) + int(found[2]) == 12
    assert any("Removes " in row and "Adds " not in row for row in rows)
    assert any("Cancel" in row for row in rows)


@pytest.mark.parametrize(
    ("keys", "up", "down"),
    [
        (("7", "5", "0", "K", "B"), 750_000, None),
        (("down", "3", "M", "i", "B"), None, 3 * 1024**2),
        (("right",), 1024**2, None),
        (("left",), 25 * 1024**2, None),
    ],
)
def test_only_the_limit_changed_is_sent(
    keys: tuple[str, ...], up: int | None, down: int | None
) -> None:
    client = _labelled()
    shell = _opened(client, "l", 1)

    _keys(shell, *keys)
    assert _written(client) == []
    _keys(shell, "enter")

    assert client.upload_limits == ([([_hash(1)], up)] if up else [])
    assert client.download_limits == ([([_hash(1)], down)] if down else [])


@pytest.mark.parametrize(
    ("limit", "written"),
    [(1024**2, "1 MiB/s"), (1536 * 1024, "1.5 MiB/s")],
)
def test_a_round_limit_is_written_without_decimals(
    limit: int, written: str
) -> None:
    client = library_client(
        torrents=[torrent(1, up_limit=limit, state="uploading")]
    )

    shell = _opened(client, "l", 1)

    assert f"‹ {written} ›" in screen(shell)


def test_limits_that_differ_are_left_alone_until_changed() -> None:
    client = _labelled()
    shell = _opened(client, "l", 1, 2)
    assert "Several" in screen(shell)

    _keys(shell, "down", "right", "enter")

    assert client.upload_limits == []
    assert client.download_limits == [([_hash(1), _hash(2)], 1024**2)]


def test_a_limit_read_below_zero_is_no_limit() -> None:
    client = library_client(
        torrents=[torrent(1, up_limit=-1, dl_limit=-1, state="uploading")]
    )
    shell = _opened(client, "l", 1)

    assert "0 B/s" not in screen(shell)
    assert screen(shell).count("No Limit") == 2
    # Away and back again: what was there is chosen, and nothing is sent.
    _keys(shell, "right", "left", "enter")

    assert _written(client) == []
    assert not _sheet(shell).ready()


def test_no_limit_is_not_sent_to_a_torrent_already_without_one() -> None:
    client = library_client(
        torrents=[
            torrent(1, up_limit=-1, state="uploading"),
            torrent(2, up_limit=1024**2, state="uploading"),
        ]
    )
    shell = _opened(client, "l", 1, 2)

    _keys(shell, "right", "enter")

    assert client.upload_limits == [([_hash(2)], 0)]


@pytest.mark.parametrize("typed", ["750", "750K", "k", "7.5.", "0KB", "0"])
def test_a_rate_without_its_unit_sets_nothing(typed: str) -> None:
    client = _labelled()
    shell = _opened(client, "l", 1)

    _keys(shell, *typed)

    _read(shell)
    assert not _sheet(shell).ready()
    assert "Write its unit too" in screen(shell)
    _keys(shell, "enter")
    assert _written(client) == []


@pytest.mark.parametrize(
    ("key", "change"), [("c", "up"), ("t", "space"), ("l", "right")]
)
def test_leaving_a_sheet_sends_nothing(key: str, change: str) -> None:
    client = _labelled()
    shell = _opened(client, key, 1)

    _keys(shell, change, "escape")
    wait(shell, 1)

    assert shell.stage.window is None
    assert _written(client) == []


@pytest.mark.parametrize(
    ("key", "change"), [("c", "up"), ("t", "space"), ("l", "right")]
)
def test_a_sheet_shows_a_changed_library_again_before_it_sends(
    key: str, change: str
) -> None:
    client = _labelled()
    shell = _opened(client, key, 1)
    _keys(shell, change)
    client.torrents[0]["name"] = "another.iso"

    _keys(shell, "enter")

    assert _written(client) == []
    assert _sheet(shell).change.failure


@pytest.mark.parametrize("key", ["c", "t"])
def test_a_list_that_cannot_be_read_sets_nothing(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    client = _labelled()

    def refuse() -> None:
        raise qbittorrentapi.APIConnectionError("down")

    monkeypatch.setattr(client, "torrents_categories", refuse)
    shell = _opened(client, key, 1)

    assert "Not read" in screen(shell)
    _keys(shell, "space", "enter")
    _read(shell)
    assert _sheet(shell).action == "Try Again"
    assert _written(client) == []


@pytest.mark.parametrize("key", ["c", "t"])
def test_a_long_list_scrolls_under_the_cursor(key: str) -> None:
    names = [f"label-{number:02}" for number in range(40)]
    client = library_client(
        torrents=[torrent(1, state="uploading")],
        categories={name: {} for name in names},
        tags=names,
    )
    shell = _opened(client, key, 1)

    _keys(shell, *["down"] * 30)
    drawn = screen(shell)

    assert "label-31" in drawn or "label-30" in drawn
    assert "label-00" not in drawn
    assert "Cancel" in drawn


def _first_cell(shell: Shell, label: str) -> tuple[int, int]:
    """The cell of the first `label` on screen."""
    for y, row in enumerate(screen(shell).splitlines()):
        if label in row:
            return row.index(label), y
    raise AssertionError(label)


@pytest.mark.parametrize(
    ("key", "sent"),
    [
        ("c", [("set_category", {"category": "label-22"})]),
        # On, then off again: nothing to send.
        ("t", []),
    ],
)
def test_a_second_click_lands_on_the_row_of_the_first(
    key: str, sent: list[tuple[str, dict[str, str]]]
) -> None:
    names = [f"label-{number:02}" for number in range(40)]
    client = library_client(
        torrents=[torrent(1, state="uploading")],
        categories={name: {} for name in names},
        tags=names,
    )
    shell = _opened(client, key, 1)
    _keys(shell, *["down"] * 20)
    x, y = _first_cell(shell, "label-22")

    shell.press(x, y)
    _show(shell)
    assert _first_cell(shell, "label-22") == (x, y)
    shell.press(x, y)
    _keys(shell, "enter")

    assert _written(client) == [
        (name, {"torrent_hashes": [_hash(1)], **what}) for name, what in sent
    ]


def test_a_list_stays_in_place_as_the_notes_under_it_grow() -> None:
    client = _filed("/elsewhere", subcategories=20)
    shell = _opened(client, "c", 1, 2)
    x, y = _first_cell(shell, "collection 14")

    shell.press(x, y)
    _read(shell)

    assert "Files" in screen(shell)
    assert _first_cell(shell, "collection 14") == (x, y)


def test_a_hostile_category_and_tag_stay_text() -> None:
    hostile = "[red]boom\x1b]52;c;AAAA\x07\u202e"
    client = library_client(
        torrents=[torrent(1, state="uploading")],
        categories={hostile: {}},
        tags=[hostile],
    )

    for key in ("c", "t"):
        shell = _opened(client, key, 1)
        drawn = screen(shell)

        assert "boom" in drawn
        assert "\x1b" not in drawn
        assert "\u202e" not in drawn


def _typed(shell: Shell, text: str) -> None:
    """`text` typed in the last row of the list."""
    sheet = _sheet(shell)
    while sheet.field is not sheet.fields[-1]:
        _keys(shell, "down")
    _keys(shell, *("space" if char == " " else char for char in text))
    _read(shell)


def test_a_new_category_typed_is_said_then_created_and_set() -> None:
    client = _labelled()
    shell = _opened(client, "c", 1)

    _typed(shell, "books")

    assert "Creates the category books." in screen(shell)
    assert client.created_categories == []
    _keys(shell, "enter")
    assert [
        name
        for name, _, _ in client.calls
        if name in ("torrents_create_category", "torrents_set_category")
    ] == ["torrents_create_category", "torrents_set_category"]
    assert client.created_categories == ["books"]
    assert _written(client) == [
        ("set_category", {"torrent_hashes": [_hash(1)], "category": "books"})
    ]


@pytest.mark.parametrize("text", ["", "   "])
def test_a_new_category_left_empty_sends_nothing(text: str) -> None:
    client = _labelled()
    shell = _opened(client, "c", 1)

    _typed(shell, text)

    assert not _sheet(shell).ready()
    _keys(shell, "enter")
    assert _written(client) == [] == client.created_categories


@pytest.mark.parametrize(
    ("text", "sent"), [("audio", ["audio"]), (" films ", [])]
)
def test_a_typed_category_the_instance_has_is_not_created(
    text: str, sent: list[str]
) -> None:
    client = _labelled()
    shell = _opened(client, "c", 1)

    _typed(shell, text)

    assert "Creates" not in screen(shell)
    _keys(shell, "enter")
    assert client.created_categories == []
    assert [kwargs["category"] for _, kwargs in _written(client)] == sent


def test_a_category_made_meanwhile_is_shown_again_before_it_is_set() -> None:
    client = _labelled()
    shell = _opened(client, "c", 1)
    _typed(shell, "books")

    client.categories["books"] = {"name": "books"}
    _keys(shell, "enter")

    assert _written(client) == [] == client.created_categories
    assert "Creates" not in screen(shell)
    _keys(shell, "enter")
    assert client.created_categories == []
    assert [name for name, _ in _written(client)] == ["set_category"]


def test_a_new_category_is_created_by_the_path_of_every_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What refuses a change there refuses the creation too."""
    client = _labelled()
    shell = _opened(client, "c", 1)
    _typed(shell, "books")

    mutations = shell.stage.controller.mutations
    monkeypatch.setattr(mutations, "apply_bulk_plan", lambda *_, **__: False)
    _keys(shell, "enter")

    assert _written(client) == [] == client.created_categories


def test_a_category_that_cannot_be_created_is_said_and_not_set() -> None:
    client = _labelled()
    client.create_category_error = qbittorrentapi.Conflict409Error("refused")
    shell = _opened(client, "c", 1)
    _typed(shell, "books")

    _keys(shell, "enter")

    assert _written(client) == []
    assert _sheet(shell).change.failure


def test_undoing_a_change_that_made_its_category_says_it_stays() -> None:
    client = _labelled()
    shell = _opened(client, "c", 1)
    _typed(shell, "books")
    _keys(shell, "enter")
    _carried_out(client, 1, category="books")

    _keys(shell, "u")

    assert "The category the change creates stays." in _undoing(shell)


@pytest.mark.parametrize(
    ("text", "tags", "at", "said"),
    [
        ("books", ["books"], [1, 2], "Creates the tag books."),
        ("one, two,", ["one", "two"], [1, 2], "Creates the tags one, two."),
        # "keep" is on the first already, "rare" on neither.
        ("keep,rare", ["keep", "rare"], [1, 2], ""),
        ("keep", ["keep"], [2], ""),
    ],
)
def test_the_tags_typed_are_added_and_the_new_ones_said(
    text: str, tags: list[str], at: list[int], said: str
) -> None:
    client = _labelled()
    shell = _opened(client, "t", 1, 2)

    _typed(shell, text)

    drawn = screen(shell)
    assert said in drawn if said else "Creates" not in drawn
    _keys(shell, "enter")
    assert _written(client) == [
        ("add_tags", {"torrent_hashes": [_hash(n) for n in at], "tags": tags})
    ]


def test_a_tag_typed_is_added_though_its_switch_was_off() -> None:
    client = _labelled()
    shell = _opened(client, "t", 1, 2)

    _keys(shell, "left")
    _typed(shell, "keep")

    _keys(shell, "enter")
    assert _written(client) == [
        ("add_tags", {"torrent_hashes": [_hash(2)], "tags": ["keep"]})
    ]


@pytest.mark.parametrize("text", ["", " , "])
def test_no_tag_typed_sends_nothing(text: str) -> None:
    client = _labelled()
    shell = _opened(client, "t", 1, 2)

    _typed(shell, text)

    _keys(shell, "enter")
    assert _written(client) == []


def test_a_tag_is_typed_where_the_instance_has_none() -> None:
    client = _tagged(0)
    shell = _opened(client, "t", 1)

    _typed(shell, "books")

    _keys(shell, "enter")
    assert _written(client) == [
        ("add_tags", {"torrent_hashes": [_hash(1)], "tags": ["books"]})
    ]


@pytest.mark.parametrize("key", ["c", "t"])
def test_the_new_name_stays_under_a_long_list(key: str) -> None:
    client = library_client(
        torrents=[torrent(1, state="uploading")],
        categories={f"label-{n:02}": {} for n in range(40)},
        tags=[f"label-{n:02}" for n in range(40)],
    )
    shell = _opened(client, key, 1)

    assert "New " in screen(shell, 80, 24)
    _typed(shell, "zebra")
    assert "zebra" in screen(shell, 80, 24)


def test_a_typed_address_is_not_shown() -> None:
    shell = _opened(_labelled(), "c", 1)

    _typed(shell, "https://example.org/announce?passkey=UNMISTAKABLE-KEY")

    assert "UNMISTAKABLE" not in screen(shell)


def test_a_preview_of_another_connection_is_never_applied() -> None:
    client = library_client()
    controller = TuiController(client_factory=lambda: client, host=HOST)
    controller.refresh()
    requests = (TorrentRequest("pause", (_hash(1),)),)
    shown = controller.mutations.collect_action_plans(requests)
    assert shown is not None

    controller.reset_connection(HOST)
    controller.refresh()

    assert controller.mutations.apply_action_plans(shown, requests) is None
    assert _sent(client) == []


def test_the_journal_names_the_instance_the_change_was_sent_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The command selects one instance, the screen reaches another.
    monkeypatch.setattr(changes_store, "named_instance", lambda: "home")
    client = library_client()
    controller = TuiController(
        client_factory=lambda: client, host=HOST, name="seedbox"
    )
    controller.refresh()
    read = controller.mutations.collect_aim_read()
    assert read is not None
    plan = controller.mutations.build_bulk_plan("pause", (_hash(1),), read=read)

    assert controller.mutations.apply_bulk_plan(plan)

    (entry,) = changes_store.read_journal()
    assert entry.name == "seedbox"


def _carried_out(client: FakeQbitClient, number: int, **fields: object) -> None:
    """What the server now says of a torrent: the fake keeps it as it was."""
    client.torrents[number - 1].update(fields)


def _paused_then_moved() -> tuple[Shell, FakeQbitClient]:
    """A pause, then a change of category, both carried out."""
    client = _labelled()
    shell = _opened(client, "p", 2)
    _keys(shell, "enter")
    _carried_out(client, 2, state="stoppedUP")
    _keys(shell, "a", "c", "down", "down", "enter")
    ((_, sent),) = _written(client)
    _carried_out(client, 2, category=sent["category"])
    client.calls.clear()
    return shell, client


def _notice_row(shell: Shell) -> str:
    return screen(shell).splitlines()[-3]


def _undoing(shell: Shell) -> str:
    """The change the open undo window is about, its plan read."""
    wait(shell, 0.5)
    window = shell.stage.window
    assert isinstance(window, UndoWindow)
    return screen(shell)


def test_u_previews_the_latest_change_and_undoes_it_once_confirmed(
    shell: Shell, client: FakeQbitClient
) -> None:
    _aim(shell, 2, 3)
    _keys(shell, "a", "p", "enter")
    for number in (2, 3):
        _carried_out(client, number, state="stoppedUP")
    client.calls.clear()

    _keys(shell, "u")

    assert "Paused 2 torrents" in _undoing(shell)
    assert _sent(client) == []
    _keys(shell, "enter")
    assert _sent(client) == [("torrents_start", [_hash(2), _hash(3)])]


def test_u_passes_over_what_no_undo_puts_back() -> None:
    shell, client = _paused_then_moved()
    _keys(shell, "u")
    assert "Moved" in _undoing(shell)
    _keys(shell, "enter")
    _carried_out(client, 2, category="")

    # The latest entry is that undo, and the one before is undone.
    _keys(shell, "u")

    assert "Paused" in _undoing(shell)


def test_u_with_nothing_to_undo_says_so_and_opens_nothing(
    shell: Shell, client: FakeQbitClient
) -> None:
    _keys(shell, "u")

    assert shell.stage.window is None
    notice = shell.stage.notice
    assert notice is not None
    assert not notice.good
    assert "No change to undo." in _notice_row(shell)


def test_u_opens_nothing_over_a_window_opened_meanwhile(
    shell: Shell,
) -> None:
    _keys(shell, "a", "p", "enter")
    shell.stage.run = later = Later()

    _keys(shell, "u", "a")
    later.go()

    assert isinstance(shell.stage.window, Menu)


def test_u_on_history_keeps_the_change_under_the_cursor() -> None:
    shell, client = _paused_then_moved()
    _keys(shell, "u")
    _undoing(shell)
    _keys(shell, "enter")
    _carried_out(client, 2, category="")
    controller = shell.stage.controller
    controller.apply_changes(controller.collect_changes())
    controller.state.history = Reading(RecordedHistory())
    controller.state.history_recording = True
    _keys(shell, "5", "u")
    # The cursor is on that undo: no other change is taken in its place.
    assert shell.stage.window is None

    _keys(shell, "down", "down", "u")

    assert "Paused" in _undoing(shell)


def test_the_success_message_offers_u_and_takes_a_click(
    shell: Shell,
) -> None:
    _aim(shell, 2)
    _keys(shell, "a", "p", "enter")

    row = _notice_row(shell)
    assert row.rstrip().endswith("u Undo Pause")

    shell.press(row.index("u Undo"), 36 - 3)
    assert "Paused" in _undoing(shell)


@pytest.mark.parametrize(
    ("key", "change", "offer"),
    [
        ("c", ("up", "up"), "u Undo Category"),
        ("t", ("down", "space"), "u Undo Tags Added"),
        ("t", ("left", "down", "right"), "u Undo Tags Removed"),
        ("l", ("right",), "u Undo Speed Limits"),
        ("n", (), ""),
    ],
)
def test_the_message_names_what_u_would_undo(
    key: str, change: tuple[str, ...], offer: str
) -> None:
    client = _labelled()
    shell = _opened(client, key, 1, 2)

    _keys(shell, *change, "enter")

    row = _notice_row(shell).rstrip()
    assert row.endswith(offer) if offer else "Undo" not in row


@pytest.mark.parametrize("why", ["another instance", "not recorded"])
def test_no_u_is_offered_for_a_change_it_would_not_reach(
    shell: Shell, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    _aim(shell, 2)
    _keys(shell, "a", "p")
    shell.stage.run = later = Later()
    _keys(shell, "enter")
    if why == "another instance":
        # Replaced after the send, before its outcome is taken.
        work, done = later.pending.pop()
        outcome = work()
        shell.stage.controller.reset_connection(HOST)
        done(outcome, None)
    else:

        def refuse(*_: object, **__: object) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(changes_store, "write_private_text", refuse)
        later.go()

    row = _notice_row(shell)
    assert "Paused" in row
    assert "Undo" not in row


@pytest.mark.parametrize("state", ["error", "missingFiles"])
def test_no_u_is_offered_for_a_resume_the_journal_kept_nothing_of(
    state: str,
) -> None:
    client = library_client(
        torrents=[torrent(1, state="uploading"), torrent(2, state=state)]
    )
    shell = _opened(client, "p", 1)
    _keys(shell, "enter")
    _carried_out(client, 1, state="stoppedUP")
    _aim(shell, 2)

    _keys(shell, "a", "r", "enter")

    row = _notice_row(shell)
    assert "Resumed" in row
    # `u` would reach the pause, not this resume.
    assert "Undo" not in row


#: A label the journal does not hold: it reads as an address.
_ADDRESS_LABEL = "https://example.org/UNMISTAKABLE"


@pytest.mark.parametrize(
    ("key", "change", "told"),
    [("c", ("down", "down"), "Moved"), ("t", ("space",), "Tags set")],
)
def test_no_u_is_offered_for_a_label_the_journal_does_not_hold(
    key: str, change: tuple[str, ...], told: str
) -> None:
    client = library_client(
        torrents=[torrent(1, category="", tags="")],
        categories={_ADDRESS_LABEL: {}},
        tags=[_ADDRESS_LABEL],
    )
    shell = _opened(client, key, 1)

    _keys(shell, *change, "enter")

    row = _notice_row(shell)
    assert told in row
    assert "Undo" not in row


@pytest.mark.parametrize(
    ("name", "told"), [("attic", "on attic"), (None, "on seedbox.example")]
)
def test_the_outcome_of_an_instance_left_names_it(
    name: str | None, told: str
) -> None:
    client = _client()
    shell = Shell(
        TuiController(client_factory=lambda: client, host=HOST, name=name)
    )
    read_again(shell)
    wait(shell, 6)
    shell.press_key("2")
    _aim(shell, 2)
    _keys(shell, "a", "p")
    shell.stage.run = later = Later()
    _keys(shell, "enter")
    work, done = later.pending.pop()
    outcome = work()
    shell.stage.controller.reset_connection(HOST)

    done(outcome, None)

    assert f"Paused example-2.iso {told}" in _notice_row(shell)


def test_the_message_offers_no_u_where_u_means_something_else(
    shell: Shell,
) -> None:
    _aim(shell, 2)
    _keys(shell, "a", "p", "enter")

    for keys in (("?",), ("escape", "5")):
        _keys(shell, *keys)

        assert "Undo Pause" not in screen(shell)


def test_the_help_lists_undo_among_the_keys_of_everywhere(
    shell: Shell,
) -> None:
    _keys(shell, "?")

    rows = screen(shell).splitlines()

    assert any(row.rstrip(" │").endswith(" u") for row in rows)


# -- the delete ---------------------------------------------------------------

_GIB = 1024**3


def _on_disk(number: int, path: str, **fields: object) -> dict[str, Any]:
    """A complete torrent of `number` GiB whose files are under `path`."""
    size = number * _GIB
    defaults = {
        "save_path": "/data",
        "content_path": f"/data/{path}",
        "size": size,
        "total_size": size,
        "completed": size,
        "added_on": number * 100,
    }
    return torrent(number, **(defaults | fields))


def _files_client() -> FakeQbitClient:
    """Torrents 2 and 3 use the same files."""
    return library_client(
        torrents=[
            _on_disk(1, "one.iso"),
            _on_disk(2, "shared.iso"),
            _on_disk(3, "shared.iso"),
            _on_disk(4, "four.iso"),
        ]
    )


def _asked_to_delete(
    client: FakeQbitClient, *numbers: int
) -> tuple[Shell, DeleteWindow]:
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, *numbers)
    _keys(shell, "a", "d")
    window = shell.stage.window
    assert isinstance(window, DeleteWindow)
    return shell, window


@pytest.mark.parametrize("numbers", [(2,), (2, 4)])
def test_the_delete_question_takes_the_names_of_the_preview(
    numbers: tuple[int, ...],
) -> None:
    client = _files_client()
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, *numbers)
    client.torrents[1]["name"] = "renamed.iso"

    _keys(shell, "a", "d")

    seen = screen(shell)
    title = "Delete renamed.iso?" if len(numbers) == 1 else "renamed.iso"
    assert title in seen


def _deleted(client: FakeQbitClient) -> list[tuple[list[str], bool]]:
    return [
        (sorted(kwargs["torrent_hashes"]), kwargs["delete_files"])
        for name, _, kwargs in client.calls
        if name == "torrents_delete"
    ]


def _notes(window: DeleteWindow) -> dict[str, str]:
    return {choice: note for choice, _, note in window.choices()}


def test_a_delete_opens_with_nothing_chosen() -> None:
    client = _files_client()
    shell, window = _asked_to_delete(client, 1)

    _keys(shell, "enter", "enter")

    assert window.cursor is None
    assert shell.stage.window is window
    assert _deleted(client) == []


@pytest.mark.parametrize(
    ("downs", "with_files"), [(1, False), (2, True)], ids=["only", "files"]
)
def test_the_delete_chosen_is_sent_once_confirmed(
    downs: int, with_files: bool
) -> None:
    client = _files_client()
    shell, _ = _asked_to_delete(client, 1)

    _keys(shell, *["down"] * downs)
    assert _deleted(client) == []
    _keys(shell, "enter")

    assert _deleted(client) == [([_hash(1)], with_files)]
    assert shell.stage.window is None
    notice = shell.stage.notice
    assert notice is not None
    assert notice.good
    assert not notice.undo


def test_a_click_on_a_choice_sends_it() -> None:
    client = _files_client()
    shell, window = _asked_to_delete(client, 1)
    _read(shell)
    shell.draw(120, 36)
    # The first zone is the first choice on offer.
    zone = window.zones[0]

    shell.press(zone.left + 1, zone.top)

    assert _deleted(client) == [([_hash(1)], False)]


@pytest.mark.parametrize(
    "keys",
    [("escape",), ("down", "escape"), ("up", "enter"), ("down", "down")],
)
def test_leaving_or_only_choosing_deletes_nothing(
    keys: tuple[str, ...],
) -> None:
    client = _files_client()
    shell, _ = _asked_to_delete(client, 1)

    _keys(shell, *keys)

    assert _deleted(client) == []


@pytest.mark.parametrize("leave", ["escape", "close"])
def test_a_delete_left_before_it_is_sent_stays_unsent(leave: str) -> None:
    client = _files_client()
    shell, _ = _asked_to_delete(client, 1)
    shell.stage.run = later = Later()
    _keys(shell, "down", "down", "enter")

    if leave == "escape":
        _keys(shell, "escape")
    else:
        shell.stage.leaving = lambda: True
    later.go()

    assert _deleted(client) == []


def test_a_delete_of_a_connection_replaced_sends_nothing() -> None:
    client = _files_client()
    shell, window = _asked_to_delete(client, 1)

    shell.stage.controller.reset_connection(HOST)
    _keys(shell, "down", "enter")

    assert _deleted(client) == []
    assert window.change.failure


def test_a_delete_preview_of_another_connection_is_never_applied() -> None:
    client = _files_client()
    controller = TuiController(client_factory=lambda: client, host=HOST)
    controller.refresh()
    shown = controller.mutations.collect_delete_plans((_hash(1),))
    assert shown is not None

    controller.reset_connection(HOST)
    controller.refresh()

    assert controller.mutations.apply_delete_plan(shown, "files") is None
    assert _deleted(client) == []


@pytest.mark.parametrize("change", ["gone", "shared", "unreadable size"])
def test_a_delete_of_a_changed_library_is_shown_again_first(
    change: str,
) -> None:
    client = _files_client()
    shell, window = _asked_to_delete(client, 1, 4)
    if change == "gone":
        del client.torrents[0]
    elif change == "shared":
        client.torrents.append(_on_disk(5, "one.iso"))
    else:
        _carried_out(client, 1, state="missingFiles")

    _keys(shell, "down", "down", "enter")

    assert _deleted(client) == []
    assert window.change.failure
    assert window.cursor is None
    _keys(shell, "enter")
    assert _deleted(client) == []


def test_a_download_that_went_on_is_still_the_one_shown() -> None:
    client = _files_client()
    _carried_out(client, 1, state="downloading", completed=10)
    shell, _ = _asked_to_delete(client, 1)
    _carried_out(client, 1, completed=20)

    _keys(shell, "down", "down", "enter")

    assert _deleted(client) == [([_hash(1)], True)]


def test_files_another_torrent_uses_are_kept_unless_asked() -> None:
    client = _files_client()
    shell, window = _asked_to_delete(client, 2)

    assert list(_notes(window)) == ["torrents", "files", "shared"]
    _keys(shell, "down", "down", "enter")

    assert _deleted(client) == [([_hash(2)], False)]


def test_shared_files_go_only_by_the_choice_that_names_them() -> None:
    client = _files_client()
    shell, window = _asked_to_delete(client, 2)

    assert "example-3.iso" in _notes(window)["shared"]
    _keys(shell, "down", "down", "down", "enter")

    assert _deleted(client) == [([_hash(2)], True)]


def test_a_delete_of_shared_files_is_shown_again_when_more_would_break() -> (
    None
):
    client = _files_client()
    shell, window = _asked_to_delete(client, 2)
    # One more torrent takes the same files: only who uses them changes.
    client.torrents.append(_on_disk(5, "shared.iso"))

    _keys(shell, "down", "down", "down", "enter")

    assert _deleted(client) == []
    assert window.change.failure


def test_a_delete_left_while_its_record_is_written_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _files_client()
    shell, _ = _asked_to_delete(client, 1)
    shell.stage.run = later = Later()
    _keys(shell, "down", "down", "enter")
    write = changes_store.write_private_text

    def written_then_left(*args: Any, **kwargs: Any) -> Any:
        shell.press_key("escape")
        return write(*args, **kwargs)

    monkeypatch.setattr(changes_store, "write_private_text", written_then_left)
    later.go()

    assert shell.stage.window is None
    assert _deleted(client) == []


def test_a_delete_counts_the_torrents_the_view_hides() -> None:
    client = _files_client()
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, 1, 2)

    _keys(shell, "tab", "tab", "tab", "a", "d")  # Stopped: both are hidden

    assert "2 of them not shown here." in screen(shell)


def test_files_shared_by_two_deleted_torrents_are_counted_once() -> None:
    client = _files_client()
    _carried_out(
        client, 3, size=2 * _GIB, total_size=2 * _GIB, completed=2 * _GIB
    )

    _, window = _asked_to_delete(client, 2, 3)

    assert list(_notes(window)) == ["torrents", "files"]
    assert "2.0 GiB" in _notes(window)["files"]


def test_a_size_in_the_names_of_a_delete_reads_as_a_figure() -> None:
    shell, _ = _asked_to_delete(_files_client(), 2, 4)
    wait(shell, 1)

    frame = shell.draw(120, 36)
    named = re.compile(r"│ +example-4\.iso +(4\.0) (GiB) +│")
    ((row, found),) = [
        (row, found)
        for row, line in enumerate(frame.text().split("\n"))
        if (found := named.search(line))
    ]
    number, unit = (frame.rows[row][found.start(part)].ink for part in (1, 2))
    assert number == shell.stage.palette.text
    assert unit == shell.stage.palette.faint


def test_a_delete_names_what_it_breaks_over_the_whole_line() -> None:
    client = _files_client()
    _carried_out(client, 3, name="Blender Open Movies Pack")

    shell, window = _asked_to_delete(client, 2)

    note = _notes(window)["shared"]
    assert note.endswith(", breaks Blender Open Movies Pack")
    assert note in screen(shell)


def test_a_torrent_that_shares_its_files_shows_no_announce_key() -> None:
    client = _files_client()
    _carried_out(client, 3, name=f"Pack passkey={'0a1b2c3d' * 4}")

    shell, window = _asked_to_delete(client, 2)

    assert _notes(window)["shared"].endswith(", breaks <redacted>")


def test_a_long_name_is_cut_before_the_count_of_the_others() -> None:
    client = library_client(
        torrents=[_on_disk(number, "shared.iso") for number in (1, 2, 3)]
    )
    _carried_out(client, 2, name="y" * 80)
    _carried_out(client, 3, name="y" * 80)

    shell, window = _asked_to_delete(client, 1)

    note = _notes(window)["shared"]
    assert note.endswith("y… and 1 more")
    assert len(note) == 50
    assert note in screen(shell)


def test_a_size_not_read_promises_no_figure() -> None:
    client = _files_client()
    _carried_out(client, 1, state="missingFiles")

    _, window = _asked_to_delete(client, 1)

    assert not any(glyph.isdigit() for glyph in _notes(window)["files"])


def test_a_file_list_that_cannot_be_read_is_said_and_keeps_the_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No root folder: only its file list says what it uses.
    client = library_client(
        torrents=[
            _on_disk(1, "one.iso", content_path="/data"),
            _on_disk(2, "two.iso"),
        ]
    )

    def refuse(torrent_hash: str) -> None:
        raise qbittorrentapi.APIConnectionError("cut")

    monkeypatch.setattr(client, "torrents_files", refuse)
    shell, window = _asked_to_delete(client, 1)
    shown = window.change.shown
    assert isinstance(shown, FreshDeletePlans)
    report = shown.with_files.files
    assert report is not None
    assert [entry.reason for entry in report.shared] == ["unproven"]
    warning = shell.stage.palette.warning
    assert any(note.ink == warning for note in window.lines())


@pytest.mark.parametrize(
    ("error", "said"),
    [
        (qbittorrentapi.Forbidden403Error("no"), "Not removed: example-1.iso"),
        (
            qbittorrentapi.APIConnectionError("cut"),
            "Not confirmed for example-1.iso",
        ),
    ],
)
def test_a_delete_sent_in_part_says_so_and_keeps_the_rest_chosen(
    monkeypatch: pytest.MonkeyPatch, error: Exception, said: str
) -> None:
    client = _files_client()
    send = client.torrents_delete

    def refuse(delete_files: bool, torrent_hashes: list[str]) -> None:
        send(delete_files=delete_files, torrent_hashes=torrent_hashes)
        if delete_files:
            raise error

    monkeypatch.setattr(client, "torrents_delete", refuse)
    shell, window = _asked_to_delete(client, 1, 2)

    _keys(shell, "down", "down", "enter")
    wait(shell, 30)

    assert _deleted(client) == [([_hash(2)], False), ([_hash(1)], True)]
    assert shell.stage.window is window
    assert window.cursor is None
    assert said in window.change.failure
    assert "Removed example-2.iso" in window.change.failure
    assert _page(shell).selected == {_hash(1)}
    # What the window asks now is about what is left, and nothing else.
    assert "Delete example-1.iso?" in screen(shell)
    assert window.target.hashes == (_hash(1),)


def test_a_delete_left_unanswered_is_never_sent_again_by_itself() -> None:
    client = _files_client()
    client.torrents_delete_error = qbittorrentapi.APIConnectionError("cut")
    shell, window = _asked_to_delete(client, 1)

    _keys(shell, "down", "enter")
    wait(shell, 30)

    assert len(_deleted(client)) == 1
    assert window.change.failure == UNCONFIRMED
    assert _page(shell).selected == {_hash(1)}


def test_what_is_deleted_leaves_the_selection_without_a_word() -> None:
    client = _files_client()
    shell, _ = _asked_to_delete(client, 1, 4)

    _keys(shell, "down", "enter")
    said = shell.stage.notice
    client.torrents[:] = client.torrents[1:3]
    read_again(shell)
    wait(shell, 1)

    assert _page(shell).selected == set()
    assert shell.stage.notice == said


def test_space_drops_what_it_deleted_from_the_selection() -> None:
    client = _files_client()
    shell = shell_on(client)
    controller = shell.stage.controller
    controller.apply_space(controller.collect_space())
    shell.press_key("4")
    wait(shell, 1)
    # The block under the cursor is the one last drawn.
    screen(shell, 120, 36)

    _keys(shell, "space", "a", "d")
    assert shell.stage.state.selected_hashes
    _keys(shell, "down", "enter")

    assert len(_deleted(client)) == 1
    assert not shell.stage.state.selected_hashes


@pytest.mark.parametrize("size", [(120, 36), (160, 45), (200, 60)])
def test_a_delete_of_many_and_hostile_names_stays_in_its_window(
    size: tuple[int, int],
) -> None:
    hostile = "[red]boom[/red]\x1b]52;c;AAAA\x07\u202eexe.iso"
    client = library_client(
        torrents=[
            _on_disk(number, "shared.iso") | {"name": f"{number}{hostile}"}
            for number in range(1, 9)
        ]
    )
    shell, _ = _asked_to_delete(client, *range(1, 8))

    wait(shell, 1)
    drawn = screen(shell, *size)

    assert "\x1b" not in drawn
    assert "\u202e" not in drawn
    assert "boom" in drawn
    assert "Cancel" in drawn.split("Delete Shared Files Too")[1]


# -- what each window announces ----------------------------------------------

_SPELLED = {
    "↑↓": ("up", "down"),
    "←→": ("left", "right"),
    "tab/shift tab": ("tab", "shift+tab"),
    "esc": ("escape",),
    # Not a key: any character does it.
    "type": ("7",),
}
# Without `q`, which quits from any window.
_BATTERY = (
    *"abcdefghijklmnoprstuvwxyz0123456789",
    *("enter", "space", "escape", "backspace", "delete", "tab", "shift+tab"),
    *("up", "down", "left", "right", "home", "end", "pageup", "pagedown"),
    *("ctrl+a", "ctrl+d", "ctrl+r"),
)


def _image(shell: Shell) -> list[tuple[object, ...]]:
    return [tuple(cell) for row in shell.draw(120, 36).rows for cell in row]


def _in_window(keys: str) -> Shell:
    if keys == "u":
        shell, _ = _paused_then_moved()
        shell.press_key("u")
        _undoing(shell)
        _read(shell)
        return shell
    client = _files_client() if "d" in keys.split() else _labelled()
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, 2)
    _keys(shell, *keys.split())
    _read(shell)
    return shell


@pytest.mark.parametrize(
    "keys",
    ["a", "a p", "a n", "a c", "a t", "a l", "a d", "a d down", "u"],
)
def test_a_window_announces_the_keys_that_act_and_no_other(keys: str) -> None:
    shell = _in_window(keys)
    window = shell.stage.window
    assert window is not None
    hints = [hint.key for hint in window.hints() if hint]
    announced = {key for hint in hints for key in _SPELLED.get(hint, (hint,))}
    # A menu writes the key of each entry beside it.
    if isinstance(window, Menu):
        announced |= {e.key for group in window.groups for e in group}
    typed = "type" in hints
    # A switch also takes the arrows, as every switch of the canvas does.
    if keys == "a t":
        announced |= {"left", "right"}
    # `tab` moves as the arrows do: a footer names the arrows only.
    if "↑↓" in hints:
        announced |= {"tab", "shift+tab"}

    acting = set()
    for key in (*_BATTERY, *sorted(announced)):
        shell = _in_window(keys)
        before = _image(shell)
        shell.press_key(key)
        if shell.finished or _image(shell) != before:
            acting.add(key)

    silent = {
        key for key in acting - announced if not (typed and len(key) == 1)
    }
    assert silent == set()
    dead = {key for hint in hints for key in _SPELLED.get(hint, (hint,))}
    assert dead - acting == set()


# -- the page under a window -------------------------------------------------


def _list_lines(shell: Shell) -> dict[str, tuple[Cell, str]]:
    """By torrent name: the first cell of the name, and the whole line."""
    frame = shell.draw(120, 36)
    return {
        line[3:].split()[0]: (frame.rows[row][3], line)
        for row, line in enumerate(frame.text().split("\n"))
        if line[3:].startswith("example-")
    }


@pytest.mark.parametrize(
    "keys", ["a", "a p", "a n", "a c", "a t", "a l", "a d"]
)
def test_the_torrents_aimed_at_stay_bright_under_the_window(keys: str) -> None:
    numbers = range(1, 21)
    client = library_client(
        torrents=[torrent(n, state="uploading") for n in numbers],
        categories={"films": {}},
        tags=["keep"],
    )
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, *(n for n in numbers if n != 5))
    wait(shell, 1)
    before = _list_lines(shell)

    _keys(shell, *keys.split())
    wait(shell, 1)
    after = _list_lines(shell)

    assert len(before) == 20
    aimed = [name for name in before if name != "example-5.iso"]
    assert [after[n][0].ink for n in aimed] == [before[n][0].ink for n in aimed]
    assert after["example-5.iso"][0].ink != before["example-5.iso"][0].ink
    # The window is drawn over the lines it keeps bright.
    assert any(after[n][1] != before[n][1] for n in aimed)


@pytest.mark.parametrize(
    ("keys", "subtitle"),
    [
        ("a c", "example-2.iso, "),
        ("a t", "example-2.iso, "),
        ("a l", "example-2.iso, "),
        ("a d", "You can’t undo this."),
    ],
)
def test_nothing_stands_between_a_subtitle_and_what_follows(
    keys: str, subtitle: str
) -> None:
    shell = shell_on(_files_client())
    shell.press_key("2")
    _aim(shell, 2)

    _keys(shell, *keys.split())
    wait(shell, 1)

    lines = screen(shell).split("\n")
    row = next(n for n, line in enumerate(lines) if subtitle in line)
    assert "╭" in lines[row + 1]


@pytest.mark.parametrize("calm", [False, True])
def test_the_lines_just_changed_flash_for_a_moment(
    shell: Shell, client: FakeQbitClient, calm: bool
) -> None:
    shell.stage.calm = calm
    _aim(shell, 1, 2, 3)  # the first is already paused

    _keys(shell, "a", "p", "enter")
    lit = _list_lines(shell)
    moving = _page(shell).pace() == MOVING
    wait(shell, 1.5)
    gone = _list_lines(shell)

    assert _sent(client) == [("torrents_pause", [_hash(2), _hash(3)])]
    flashed = {n for n in gone if lit[n][0].paper != gone[n][0].paper}
    assert flashed == (set() if calm else {"example-2.iso", "example-3.iso"})
    assert moving is not calm
    assert _page(shell).pace() != MOVING


@pytest.mark.parametrize(
    ("tab", "footer"),
    [("2", r"a Actions +\+ Add +\? Help"), ("4", r"a Actions +\? Help")],
)
def test_only_the_list_footer_offers_to_add_after_the_actions(
    client: FakeQbitClient, tab: str, footer: str
) -> None:
    shell = shell_on(client)
    controller = shell.stage.controller
    controller.apply_space(controller.collect_space())
    shell.press_key(tab)
    wait(shell, 1)

    said = " ".join(screen(shell).split("\n")[-2:])
    assert re.search(footer, said)


# -- a confirmation waits for its preview to have been read --------------------

#: Each window that sends, by the keys that fill it in.
_CONFIRMED = {
    "pause": ("p",),
    "resume": ("r",),
    "reannounce": ("n",),
    "category": ("c", "up"),
    "tags": ("t", "space"),
    "limits": ("l", "right"),
    "delete": ("d", "down"),
    "undo": (),
}


def _mixed() -> FakeQbitClient:
    return library_client(
        torrents=[
            torrent(1, state="stoppedUP", category="films"),
            torrent(2, state="uploading", category="films"),
        ],
        categories={"audio": {}, "films": {}},
        tags=["keep"],
    )


def _about_to_confirm(change: str) -> tuple[Shell, FakeQbitClient]:
    """The window of `change`, filled in, its preview not drawn yet."""
    client = _mixed()
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, 1, 2)
    if change == "undo":
        _keys(shell, "a", "p", "enter")
        _carried_out(client, 2, state="stoppedUP")
        client.calls.clear()
        _keys(shell, "u")
        wait(shell, 0.5)
    else:
        _keys(shell, "a", *_CONFIRMED[change])
    assert shell.stage.window is not None
    return shell, client


def _mutations(client: FakeQbitClient) -> list[object]:
    return [*_sent(client), *_written(client), *_deleted(client)]


def _enter(shell: Shell) -> None:
    shell.press_key("enter")
    screen(shell)


@pytest.mark.parametrize("change", _CONFIRMED)
def test_an_enter_as_the_preview_arrives_sends_nothing(change: str) -> None:
    shell, client = _about_to_confirm(change)
    _show(shell)

    _enter(shell)

    assert _mutations(client) == []


@pytest.mark.parametrize("images", [1, 2, 5])
@pytest.mark.parametrize("change", _CONFIRMED)
def test_an_enter_typed_while_the_interface_stalls_sends_nothing(
    change: str, images: int
) -> None:
    shell, client = _about_to_confirm(change)

    # Each image takes two seconds, and the key waits its turn.
    for _ in range(images):
        screen(shell)
        shell.advance(shell.stage.now + 2)
    _enter(shell)

    assert _mutations(client) == []


@pytest.mark.parametrize("change", _CONFIRMED)
def test_a_held_enter_never_sends(change: str) -> None:
    shell, client = _about_to_confirm(change)
    _show(shell)

    # As a terminal repeats a held key: once, a pause, then fast.
    _enter(shell)
    wait(shell, 0.65)
    for _ in range(60):
        _enter(shell)
        wait(shell, 0.05)

    assert _mutations(client) == []
    # Let go of, nothing was kept to be sent later.
    wait(shell, 3)
    screen(shell)
    assert _mutations(client) == []
    _keys(shell, "enter")
    assert len(_mutations(client)) == 1


def _where(shell: Shell, said: str) -> tuple[int, int]:
    """The last place `said` is written above the footer."""
    lines = screen(shell).splitlines()[:-1]
    for row, line in reversed(list(enumerate(lines))):
        at = line.rfind(said)
        if at >= 0:
            return at, row
    raise AssertionError(said)


def _ink(shell: Shell, said: str) -> tuple[object, bool]:
    at, row = _where(shell, said)
    cell = shell.draw(120, 36).rows[row][at]
    return cell.ink, cell.bold


def _footer_ink(shell: Shell, verb: str) -> list[tuple[object, bool]]:
    """How `enter` and what it does are inked in the footer."""
    frame = shell.draw(120, 36)
    at = frame.text().splitlines()[-1].index(f"enter {verb}")
    cells = frame.rows[-1]
    return [(cells[x].ink, cells[x].bold) for x in (at, at + len("enter "))]


#: A button of each kind of window, what its footer says, and its wait.
_WAITED = [
    ("pause", "Pause", "Pause", 0.7),
    ("limits", "Set", "Set", 0.7),
    ("delete", "Delete Torrents Only", "Confirm", 1.0),
    ("undo", "Undo", "Undo", 0.7),
]


@pytest.mark.parametrize(("change", "button", "verb", "after"), _WAITED)
def test_a_confirmation_is_grey_then_lights_on_its_own(
    change: str, button: str, verb: str, after: float
) -> None:
    shell, client = _about_to_confirm(change)
    palette = shell.stage.palette
    _show(shell)

    wait(shell, after - 0.1)
    assert _ink(shell, button) == (palette.faint, False)
    grey = [(palette.faint, False), (palette.border, False)]
    assert _footer_ink(shell, verb) == grey
    assert shell.pace() == MOVING
    wait(shell, 0.15)
    ink, bold = _ink(shell, button)
    assert ink != palette.faint
    assert bold
    lit = [(palette.soft, True), (palette.faint, False)]
    assert _footer_ink(shell, verb) == lit
    _enter(shell)
    assert len(_mutations(client)) == 1


def _press(shell: Shell, way: str, button: str, verb: str) -> None:
    if way == "enter":
        _enter(shell)
        return
    if way == "button":
        shell.press(*_where(shell, button))
    else:
        lines = screen(shell).splitlines()
        shell.press(lines[-1].index(f"enter {verb}"), len(lines) - 1)
    screen(shell)


@pytest.mark.parametrize("way", ["enter", "button"])
@pytest.mark.parametrize(
    ("change", "button", "verb"),
    [("pause", "Pause", "Pause"), _WAITED[2][:3]],
)
def test_after_a_send_given_up_the_wait_starts_over(
    change: str,
    button: str,
    verb: str,
    way: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell, client = _about_to_confirm(change)
    _read(shell)
    shell.stage.run = later = Later()
    _enter(shell)
    # The send lasts longer than any delay, drawn all along.
    _show(shell)
    wait(shell, 2)
    screen(shell)

    def refuse(**asked: object) -> None:
        raise qbittorrentapi.APIConnectionError("cut")

    with monkeypatch.context() as patched:
        patched.setattr(client, "torrents_info", refuse)
        later.go()
    screen(shell)
    _press(shell, way, button, verb)

    assert later.pending == []
    assert _mutations(client) == []

    # Read again, it can be sent: a delete is chosen anew first.
    if change == "delete":
        shell.press_key("down")
    _read(shell)
    _press(shell, way, button, verb)
    assert len(later.pending) == 1


@pytest.mark.parametrize("way", ["enter", "button", "footer"])
@pytest.mark.parametrize(("change", "button", "verb", "after"), _WAITED)
def test_an_early_press_is_lost_and_starts_the_wait_over(
    change: str, button: str, verb: str, after: float, way: str
) -> None:
    shell, client = _about_to_confirm(change)
    faint = shell.stage.palette.faint
    _show(shell)
    wait(shell, after - 0.2)

    _press(shell, way, button, verb)

    wait(shell, after - 0.1)
    assert _ink(shell, button) == (faint, False)
    assert _mutations(client) == []
    wait(shell, 5)
    assert _ink(shell, button) != (faint, False)
    assert _mutations(client) == []
    _press(shell, way, button, verb)
    assert len(_mutations(client)) == 1


@pytest.mark.parametrize("gap", [0.2, 0.3, 0.4])
def test_a_second_enter_does_not_send_a_preview_that_changed(
    shell: Shell, client: FakeQbitClient, gap: float
) -> None:
    _aim(shell, 2, 3, 4)
    _keys(shell, "a", "p")
    _carried_out(client, 3, state="stoppedUP")

    _keys(shell, "enter")
    _show(shell)
    wait(shell, gap)
    _enter(shell)

    assert _sent(client) == []
    _keys(shell, "enter")
    assert _sent(client) == [("torrents_pause", [_hash(2), _hash(4)])]


def test_an_enter_right_after_a_refusal_sends_nothing_again(
    shell: Shell, client: FakeQbitClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []

    def refuse(torrent_hashes: object) -> None:
        calls.append(torrent_hashes)
        raise qbittorrentapi.Forbidden403Error("no")

    monkeypatch.setattr(client, "torrents_pause", refuse)
    _keys(shell, "a", "p", "enter")

    _show(shell)
    _enter(shell)

    assert len(calls) == 1


def test_a_new_delete_choice_waits_again() -> None:
    client = _files_client()
    shell, _ = _asked_to_delete(client, 1)
    _keys(shell, "down")
    _read(shell)

    shell.press_key("down")
    _show(shell)
    wait(shell, 0.5)
    _enter(shell)

    assert _deleted(client) == []
    _keys(shell, "enter")
    assert _deleted(client) == [([_hash(1)], True)]


def test_time_behind_a_small_terminal_does_not_count_as_read() -> None:
    shell, client = _about_to_confirm("pause")
    _show(shell)
    screen(shell, 100, 30)
    wait(shell, 3)
    _show(shell)

    _enter(shell)

    assert _mutations(client) == []


def test_a_click_after_the_terminal_changed_size_deletes_nothing() -> None:
    client = _files_client()
    shell, _ = _asked_to_delete(client, 2)
    screen(shell, 120, 40)
    wait(shell, 0.05)
    lines = screen(shell, 120, 40).splitlines()
    wait(shell, 1.1)
    said = "Delete Torrent and Files"
    (y,) = [row for row, line in enumerate(lines) if said in line]

    # The window moved up: under the label of this choice, where a click
    # takes it, is now the label of the next one.
    moved = screen(shell, 120, 36).splitlines()[y + 1]
    assert "Delete Shared Files Too" in moved
    shell.press(lines[y].index(said), y + 1)
    screen(shell)

    assert _deleted(client) == []


# -- the page behind a window ------------------------------------------------


@pytest.mark.parametrize(("keys", "veil"), [("a", 0.4), ("a c", 0.65)])
def test_the_papers_of_the_page_step_back_with_its_words(
    shell: Shell, keys: str, veil: float
) -> None:
    palette = shell.stage.palette
    at, row = _where(shell, "Search")
    _, lit = _where(shell, "example-4.iso")
    before = shell.draw(120, 36).rows
    assert before[row][at].paper == palette.panel
    cursor = [cell.paper for cell in before[lit][:20]]

    _keys(shell, *keys.split())
    wait(shell, 1)
    after = shell.draw(120, 36).rows

    assert after[row][at].paper == mix(palette.panel, palette.background, veil)
    # The line the window is about keeps its own.
    assert [cell.paper for cell in after[lit][:20]] == cursor


def test_the_units_of_a_line_are_lighter_under_the_cursor() -> None:
    loading = {"state": "downloading", "progress": 0.5, "dlspeed": 5_000_000}
    held = [torrent(n, added_on=n, **loading) for n in (3, 4)]
    shell = shell_on(library_client(torrents=held))
    shell.press_key("2")
    palette, frame = shell.stage.palette, shell.draw(120, 36)
    units = {}
    for number, line in enumerate(frame.text().splitlines()):
        said = (
            r"(example-\d)\.iso.*?([KMGT]iB)"
            r".*% +\d+ (s|min|h|d)\b.*↓ +[\d.]+ (M)"
        )
        found = re.search(said, line)
        if found:
            row = frame.rows[number]
            inks = tuple(row[found.start(part)].ink for part in (2, 3, 4))
            units[found[1]] = inks

    # The size, the time left and the rate of each line.
    assert units["example-3"] == (palette.soft,) * 3
    assert units["example-4"] == (palette.faint,) * 3


# -- what is not all on screen -----------------------------------------------

_STATES = ("uploading", "downloading", "moving", "stoppedUP")
_LIBRARY = "/mnt/storage/media/library"


def _filed(
    folder: str,
    states: tuple[str, ...] = _STATES,
    subcategories: int = 0,
    **fields: Any,
) -> FakeQbitClient:
    """Torrents in automatic management, and a category kept in `folder`."""
    names = [f"films/collection {n:02}" for n in range(1, subcategories + 1)]
    fields.setdefault("tags", ["keep"])
    client = library_client(
        torrents=[
            torrent(
                number,
                state=state,
                progress=0.4 if state == "downloading" else 1.0,
                auto_tmm=True,
                save_path="/data",
            )
            for number, state in enumerate(states, start=1)
        ],
        categories={
            "films": {"savePath": folder},
            **{name: {"savePath": ""} for name in names},
        },
        **fields,
    )
    client.preferences.update(
        save_path="/data",
        torrent_changed_tmm_enabled=True,
        use_subcategories=bool(subcategories),
    )
    return client


def _squeezed(text: str) -> str:
    """`text` as cells hold it, spaces out."""
    return "".join("".join(c for c in text if width_of(c)).split())


def _inside(shell: Shell) -> str:
    """What the window holds, spaces out, its box checked whole above the
    footer."""
    window = shell.stage.window
    assert window is not None
    rows = shell.draw(120, 36).rows
    left = (120 - window.width) // 2
    right = left + window.width - 1

    def edges(row: list[Cell]) -> tuple[str, str]:
        return row[left].glyph, row[right].glyph

    top = next(n for n, row in enumerate(rows) if edges(row) == ("╭", "╮"))
    below = range(top + 1, len(rows) - 1)
    bottom = next((n for n in below if edges(rows[n]) == ("╰", "╯")), None)
    assert bottom is not None, "the window runs off the screen"
    held = rows[top + 1 : bottom]
    assert all(edges(row) == ("│", "│") for row in held), "a line overruns"
    return _squeezed(
        "".join(cell.glyph for row in held for cell in row[left + 1 : right])
    )


def _all_said(shell: Shell) -> None:
    """Every note of the window and its way out are on screen."""
    window = shell.stage.window
    assert isinstance(window, ConfirmWindow | ChangeSheet | DeleteWindow)
    change = window.change
    said = [change.unread, change.failure]
    if window.target.hidden:
        said.append(f"{window.target.hidden} of them not shown here.")
    for plan in change.shown.plans if change.shown else ():
        said.extend(left_out(plan))
        if plan.moves is not None:
            moves = describe_category_moves(plan.moves)
            said.extend(visible(line) for line in moves)
    held = _inside(shell)
    assert "…and" not in held
    for line in said:
        # A note keeps a few rows at most: its start is enough for a long one.
        assert _squeezed(line)[:60] in held, line
    assert "Cancel" in held or "Close" in held


def _categories_sent(client: FakeQbitClient) -> int:
    return sum(name == "torrents_set_category" for name, _, _ in client.calls)


@pytest.mark.parametrize("case", ["hidden", "unanswered", "changed"])
def test_a_category_window_full_of_warnings_stays_on_screen(
    case: str,
) -> None:
    hidden = case == "hidden"
    states = _STATES[:3] if hidden else _STATES
    client = _filed(_LIBRARY, states, 12 if hidden else 9)
    if case == "unanswered":
        client.set_category_error = qbittorrentapi.APIConnectionError("cut")
    shell = shell_on(client)
    shell.press_key("2")
    if hidden:
        _keys(shell, "/", *"example-1", "enter")
    _aim(shell, *range(1, len(states) + 1))

    _keys(shell, "a", "c", "down", "down", "down")
    _read(shell)
    _all_said(shell)
    assert _categories_sent(client) == 0
    if not hidden:
        if case == "changed":
            client.torrents[0]["name"] = "another.iso"
        _keys(shell, "enter")
        screen(shell)
        assert _sheet(shell).change.failure
        _all_said(shell)
    sent = _categories_sent(client)
    _keys(shell, "enter")

    assert _categories_sent(client) == sent + 1


#: Folders which take cells, or none, however long they are.
_FOLDERS = {
    "long": f"/mnt/{'library/' * 8}filmsx",
    "joiners": "/mnt/" + "\u200d" * 1700 + "/library",
    "lines": "/mnt/" + "\u2028" * 1700 + "/library",
    "paragraphs": "/mnt/" + "\u2029" * 1700 + "/library",
    "mixed": "/mnt/" + "\u200d\u2028\u2029" * 1700 + "/library",
    "wide": "/mnt/" + "字" * 1700,
}


@pytest.mark.parametrize("subcategories", [0, 9])
@pytest.mark.parametrize("folder", _FOLDERS)
def test_a_folder_of_any_length_leaves_the_category_window_whole(
    folder: str, subcategories: int
) -> None:
    client = _filed(_FOLDERS[folder], subcategories=subcategories)
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, 1, 2, 3, 4)

    _keys(shell, "a", "c", *["down"] * (3 if subcategories else 2))
    _read(shell)

    _all_said(shell)
    _keys(shell, "enter")
    assert _categories_sent(client) == 1


@pytest.mark.parametrize(
    ("keys", "field"),
    [(("c", "down", "down"), "savePath"), (("d",), "name")],
    ids=["category folder", "torrent name"],
)
def test_a_text_of_millions_of_characters_is_drawn_at_once(
    keys: tuple[str, ...], field: str
) -> None:
    # A name is only measured and cut: far longer before it shows.
    long = "a word " * 300_000 if field == "savePath" else "字" * 6_000_000
    client = _filed(long if field == "savePath" else "/mnt/films")
    if field == "name":
        client.torrents[0]["name"] = long
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, 1)
    _keys(shell, "a", *keys)
    _show(shell)

    started = time.perf_counter()
    screen(shell)

    # Seconds each when the whole text is wrapped or measured.
    assert time.perf_counter() - started < 2.0


def test_the_reason_of_a_failure_is_bounded() -> None:
    said = reason(ValueError("boom " * 500_000))

    assert said.startswith("boom boom ") and said.endswith("…")
    assert len(said) < 5000


# Controls, each four times longer spelled out, and stacked accents.
_HOSTILE = ("\x1b" + "a" + "\u0301" * 8) * 30_000


def _spelled_lengths(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The length of every text made visible from here on."""
    lengths: list[int] = []
    spell = formatting.make_control_characters_visible

    def counted_spell(text: str, **kwargs: Any) -> str:
        lengths.append(len(text))
        return spell(text, **kwargs)

    monkeypatch.setattr(
        formatting, "make_control_characters_visible", counted_spell
    )
    return lengths


@pytest.mark.parametrize(
    ("keys", "aimed"),
    [(("p",), 1), (("d",), 2), (("t",), 1), (("c", "down", "down"), 1)],
    ids=["confirmation", "delete", "tags", "category"],
)
def test_an_image_spells_out_only_the_start_of_a_text(
    keys: tuple[str, ...], aimed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _filed("/mnt/films", tags=[_HOSTILE])
    client.categories[_HOSTILE] = {"savePath": ""}
    for one in client.torrents:
        one["name"] = _HOSTILE
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, *range(1, aimed + 1))
    _keys(shell, "a", *keys)
    _read(shell)
    window = shell.stage.window
    assert window is not None
    lengths = _spelled_lengths(monkeypatch)

    window.draw(Frame(120, 36, shell.stage.palette))

    assert lengths and max(lengths) <= MOST_READ + 1


@pytest.mark.parametrize(
    "keys",
    [("1",), ("2",), ("2", "enter"), ("3",), ("4",), ("5",)],
    ids=["overview", "torrents", "detail", "trackers", "space", "history"],
)
def test_a_page_spells_out_only_the_start_of_a_text(
    keys: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _filed("/mnt/films", tags=[_HOSTILE])
    client.categories[_HOSTILE] = {"savePath": ""}
    for one in client.torrents:
        one.update(name=_HOSTILE, category=_HOSTILE, save_path=_HOSTILE)
    lengths = _spelled_lengths(monkeypatch)
    shell = shell_on(client)

    _keys(shell, *keys)
    _read(shell)

    assert lengths and max(lengths) <= MOST_READ + 1


def test_a_failure_is_bounded_before_it_is_spelled_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lengths = _spelled_lengths(monkeypatch)

    assert reason(ValueError(_HOSTILE)).startswith("\\x1ba")

    assert lengths and max(lengths) <= MOST_READ + 1


_CANVAS = Path(__file__).parents[1] / "src/qbit_ops/tui/canvas"


def _spells_unbounded(node: ast.AST) -> bool:
    """A use of `visible`, by name, by import or as an attribute. The
    `state.visible` of a listing is another thing."""
    if isinstance(node, ast.Attribute):
        owner = node.value
        listing = isinstance(owner, ast.Attribute) and owner.attr == "state"
        return node.attr == "visible" and not listing
    if isinstance(node, ast.alias):
        return node.name == "visible"
    return isinstance(node, ast.Name) and node.id == "visible"


@pytest.mark.parametrize(
    "path",
    [each for each in _CANVAS.rglob("*.py") if each.name != "frame.py"],
    ids=lambda path: path.relative_to(_CANVAS).with_suffix("").as_posix(),
)
def test_no_window_spells_a_text_out_before_bounding_it(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))

    assert not [
        getattr(node, "lineno", None)
        for node in ast.walk(tree)
        if _spells_unbounded(node)
    ]


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError(),
        TypeError("'str' object is not subscriptable"),
        AttributeError("'NoneType' object has no attribute 'get'"),
        KeyError("hash"),
    ],
    ids=["wordless", "type", "attribute", "key"],
)
def test_a_defect_is_said_in_plain_words(failure: Exception) -> None:
    assert reason(failure) == "an unexpected error"
    assert read_failure(failure) in ("", "an unexpected error")


@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (TimeoutError(), "no answer in time"),
        (TimeoutError("the lock stayed held"), "the lock stayed held"),
    ],
    ids=["wordless", "worded"],
)
def test_a_timeout_says_what_it_can(failure: Exception, said: str) -> None:
    assert reason(failure) == said


def test_a_read_that_names_types_is_said_in_plain_words() -> None:
    failure = AttributeError("'str' object has no attribute 'keys'")

    assert read_failure(failure) == "an unexpected error"


def test_a_note_keeps_the_accent_written_after_its_letter() -> None:
    name = "Ame\u0301lie \u200d \u200d au lait"

    assert capped(name, 40, 2) == ["Ame\u0301lie au lait"]


#: How each confirmation is asked, and the call which would send it.
_FAILING = {
    "pause": (("p",), "torrents_pause"),
    "resume": (("r",), "torrents_start"),
    "reannounce": (("n",), "torrents_reannounce"),
    "category": (("c", "down", "down"), "torrents_set_category"),
    "tags": (("t", "space"), "torrents_add_tags"),
    "limits": (("l", "right"), "torrents_set_upload_limit"),
    "delete": (("d", "down"), "torrents_delete"),
}


@pytest.mark.parametrize("why", ["字" * 2000, "\u200d\u2028\u2029" * 1700])
@pytest.mark.parametrize("change", _FAILING)
def test_a_failure_of_any_length_leaves_its_window_whole(
    monkeypatch: pytest.MonkeyPatch, change: str, why: str
) -> None:
    keys, write = _FAILING[change]
    client = _filed(_LIBRARY, tags=[f"tag-{n:02}" for n in range(40)])

    def fail(*args: object, **kwargs: object) -> None:
        raise ValueError(f"boom {why}")

    monkeypatch.setattr(client, write, fail)
    shell = shell_on(client)
    shell.press_key("2")
    _keys(shell, "/", *"example-1", "enter")
    _aim(shell, *range(1, 5))

    _keys(shell, "a", *keys, "enter")
    screen(shell)

    window = shell.stage.window
    assert isinstance(window, ConfirmWindow | ChangeSheet | DeleteWindow)
    assert "boom" in window.change.failure
    assert "Failed: Failed" not in window.change.failure
    _all_said(shell)


def test_notes_the_window_has_no_room_for_are_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _filed(_FOLDERS["long"], subcategories=9)

    def fail(*args: object, **kwargs: object) -> None:
        raise ValueError("boom " + "字" * 2000)

    monkeypatch.setattr(client, "torrents_set_category", fail)
    shell = shell_on(client)
    shell.press_key("2")
    _keys(shell, "/", *"example-1", "enter")
    _aim(shell, 1, 2, 3, 4)

    _keys(shell, "a", "c", "down", "down", "down", "enter")
    screen(shell)

    held = _inside(shell)
    # What went wrong, then what is not on screen, then the plan.
    assert held.index("boom") < held.index("ofthemnotshown")
    assert held.index("ofthemnotshown") < held.index("willchange")
    assert "…and1more" in held


def test_a_category_list_gives_its_lines_to_long_notes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _filed(_FOLDERS["long"], subcategories=20)

    def fail(*args: object, **kwargs: object) -> None:
        raise ValueError("boom")

    monkeypatch.setattr(client, "torrents_set_category", fail)
    shell = shell_on(client)
    shell.press_key("2")
    _keys(shell, "/", *"example-1", "enter")
    _aim(shell, 1, 2, 3, 4)

    _keys(shell, "a", "c", "down", "down", "enter")
    screen(shell)

    window = _sheet(shell)
    said = sum(
        len(capped(note.text, window.note_width, 6))
        for note in window.remarks()
    )
    assert window.change.failure and said > 14
    # Every note whole, the list shorter than its ten rows.
    _all_said(shell)
    assert 0 < _inside(shell).count("films/collection") < 9


@pytest.mark.parametrize("more", [0, 5], ids=["most today", "more than room"])
def test_delete_notes_stay_within_the_room(
    monkeypatch: pytest.MonkeyPatch, more: int
) -> None:
    client = library_client(
        torrents=[
            _on_disk(1, "one.iso", content_path="/data"),
            _on_disk(2, "shared.iso"),
            _on_disk(3, "shared.iso"),
            *(_on_disk(n, f"{n}.iso") for n in (4, 5, 6)),
            _on_disk(7, "seven.iso", content_path="", save_path=""),
            # Too many file lists to read them all.
            *(
                _on_disk(n, f"more-{n}", content_path="/data")
                for n in range(8, 70)
            ),
        ]
    )

    def refuse(*args: object, **kwargs: object) -> None:
        raise qbittorrentapi.APIConnectionError("cut")

    def fail(*args: object, **kwargs: object) -> None:
        raise ValueError("boom " + "字" * 2000)

    monkeypatch.setattr(client, "torrents_files", refuse)
    monkeypatch.setattr(client, "torrents_delete", fail)
    # No note of today goes past the room: ones to come must not either.
    real = delete_window._kept_lines
    monkeypatch.setattr(
        delete_window,
        "_kept_lines",
        lambda report: [*real(report), *["Another thing to know."] * more],
    )
    shell = shell_on(client)
    shell.press_key("2")
    _keys(shell, "/", *"example-1", "enter")
    _aim(shell, 1, 2, 4, 5, 6)
    del client.torrents[5]

    _keys(shell, "a", "d", "down", "enter")
    screen(shell)

    held = _inside(shell)
    assert "boom" in held and "gonefromthelibrary" in held
    assert "Cancel" in held
    counted = re.search(r"…and\d+more", held)
    if more:
        assert counted
    else:
        assert "Noteveryfilelistcouldberead" in held and not counted


def test_an_undo_which_failed_at_length_stays_on_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell, client = _about_to_confirm("undo")

    def fail(*args: object, **kwargs: object) -> None:
        raise ValueError("boom " + "字" * 2000)

    monkeypatch.setattr(client, "torrents_start", fail)
    _keys(shell, "enter")
    screen(shell)

    held = _inside(shell)
    assert "boom" in held
    assert "Cancel" in held


#: What each kind of window draws with.
_BODIES = {
    "pause": ConfirmWindow,
    "limits": ChangeSheet,
    "delete": DeleteWindow,
    "undo": UndoWindow,
}


@pytest.mark.parametrize(("change", "button", "verb", "after"), _WAITED)
def test_a_window_not_all_on_screen_confirms_nothing(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    button: str,
    verb: str,
    after: float,
) -> None:
    shell, client = _about_to_confirm(change)
    faint = shell.stage.palette.faint
    _show(shell)
    wait(shell, after + 0.1)
    window = _BODIES[change]
    body = window.body

    def taller(*args: Any) -> int:
        return body(*args) + 40

    with monkeypatch.context() as patched:
        patched.setattr(window, "body", taller)
        for way in ("enter", "footer"):
            _show(shell)
            wait(shell, after + 0.1)
            footer = screen(shell).splitlines()[-1]
            if way == "footer":
                assert f"enter {verb}" not in footer
            else:
                _enter(shell)
            assert _mutations(client) == []
    _show(shell)

    # Whole again, it waits as at first.
    assert _ink(shell, button) == (faint, False)
    wait(shell, after + 0.1)
    _enter(shell)
    assert len(_mutations(client)) == 1

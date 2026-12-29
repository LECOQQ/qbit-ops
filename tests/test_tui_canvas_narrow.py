"""The canvas in a window smaller than 120 x 36."""

from __future__ import annotations

from collections.abc import Callable

import pytest
import qbittorrentapi

from qbit_ops.tui.canvas import narrow
from qbit_ops.tui.canvas.frame import width_of
from qbit_ops.tui.canvas.shell import ALWAYS, Shell
from qbit_ops.tui.canvas.windows.delete import DeleteWindow
from qbit_ops.tui.canvas.windows.help import EVERYWHERE
from qbit_ops.tui.formatting import visible
from tests.canvas_library import library_client, screen, shell_on, wait
from tests.support import FakeQbitClient
from tests.test_tui_canvas_history import (
    _events,
    _moved,
    _with_a_change,
    journal,  # noqa: F401
)
from tests.test_tui_canvas_history import _shell as _history_shell
from tests.test_tui_canvas_space import _client, _held, _picture, _space

pytestmark = pytest.mark.tui

SMALL = [(80, 24), (100, 30), (119, 35)]
HOSTILE = "\x1b[2J\x1b]52;c;ZXZpbA==\x07\r\n\x9b31m\u202eevil"


def _space_shell(*keys: str) -> Shell:
    shell = _space(_client())
    screen(shell, 80, 24)
    for key in keys:
        shell.press_key(key)
    _weighed(shell)
    return shell


def _weighed(shell: Shell) -> None:
    """The read of what a delete frees, once a small page asks for it."""
    controller = shell.stage.controller
    screen(shell, 80, 24)
    hashes = shell.page.wants_freed()
    if hashes:
        controller.apply_freed(controller.collect_freed(hashes))


def _history(*keys: str) -> Shell:
    shell = _history_shell(_events(), _moved(5))
    screen(shell, 80, 24)
    for key in keys:
        shell.press_key(key)
    return shell


def _whole(shell: Shell, width: int, height: int) -> bool:
    """Whether the window on screen has its two corners above the footer."""
    rows = screen(shell, width, height).split("\n")
    top = next(n for n, row in enumerate(rows) if "╭" in row)
    column = rows[top].index("╭")
    return any(row[column : column + 1] == "╰" for row in rows[top:-2])


@pytest.mark.parametrize("width", [120, 121, 156, 260, 400])
@pytest.mark.parametrize("height", [36, 37, 48, 80, 200])
def test_nothing_is_tightened_from_the_full_size_up(
    width: int, height: int
) -> None:
    assert not narrow.short(height)
    assert not narrow.tight(width)
    assert narrow.everywhere(ALWAYS, width) == ALWAYS
    assert narrow.tab_gap(width) == 4
    assert narrow.folder_room(width) == 12
    assert narrow.side_width(width) == 36 + min(24, (width - 120) // 3)
    assert narrow.space_rows(height) == (
        *(6, height - 18, height - 11),
        *(height - 9, height - 8),
    )
    for trouble in (False, True):
        assert narrow.history_rows(height, trouble=trouble) == (
            *(4, 13, 14, 15, 17),
            *(height - 9, height - 8),
        )


@pytest.mark.parametrize("size", SMALL)
@pytest.mark.parametrize(
    "opened", [lambda: _space_shell(), lambda: _history()], ids=["4", "5"]
)
def test_a_ready_page_is_drawn_below_the_full_size(
    opened: Callable[[], Shell], size: tuple[int, int]
) -> None:
    shell = opened()

    frame = shell.draw(*size)

    said = frame.text()
    assert (len(frame.rows), {len(row) for row in frame.rows}) == (
        size[1],
        {size[0]},
    )
    assert all(width_of(line) <= size[0] for line in said.split("\n"))
    assert "120 x 36" not in said
    for hint in shell.page.hints():
        if hint and hint.key in ("esc", "u"):
            assert f"{hint.key} {hint.label}" in said.split("\n")[-1]
    for hint in narrow.everywhere(ALWAYS, size[0]):
        assert f"{hint.key} {hint.label}" in said.split("\n")[-1]


@pytest.mark.parametrize("size", [(79, 30), (100, 23), (40, 10)])
def test_below_the_smallest_size_only_the_size_needed_is_said(
    size: tuple[int, int],
) -> None:
    shell = _space_shell()

    said = screen(shell, *size)

    assert "Whole Disk" not in said
    assert "80 x 24" in said or size[0] < 60


@pytest.mark.parametrize("way", [("1",), ("shift+left",), ("2",)])
def test_a_page_not_ready_says_its_size_and_the_tabs_still_turn(
    way: tuple[str, ...],
) -> None:
    shell = _space_shell()
    for key in way:
        shell.press_key(key)

    assert "120 x 36" in screen(shell, 80, 24)

    for key in ("space", "a", "i", "?", "/", "+"):
        shell.press_key(key)
    screen(shell, 80, 24)

    assert shell.stage.window is None
    assert not shell.finished

    shell.press_key("4")

    assert "Whole Disk" in screen(shell, 80, 24)


@pytest.mark.parametrize("size", SMALL[:2])
@pytest.mark.parametrize("opened", ["", "right", "tab", "space"])
def test_every_key_space_announces_acts_in_a_small_window(
    opened: str, size: tuple[int, int]
) -> None:
    spelled = {
        "↑↓←→": ("up", "down", "left", "right"),
        "tab/shift tab": ("tab", "shift+tab"),
        "esc": ("escape",),
    }

    def fresh() -> Shell:
        shell = _space_shell(*opened.split())
        screen(shell, *size)
        return shell

    for hint in [each.key for each in fresh().page.hints() if each]:
        moved = []
        for key in spelled.get(hint, (hint,)):
            shell = fresh()
            before = _picture(shell), screen(shell, *size)
            shell.press_key(key)
            after = _picture(shell), screen(shell, *size)
            moved.append(shell.finished or before != after)
        # An arrow with nothing on its side stays where it is.
        assert any(moved) if hint == "↑↓←→" else all(moved), (opened, hint)


@pytest.mark.parametrize("size", SMALL[:2])
def test_every_key_history_announces_acts_in_a_small_window(
    size: tuple[int, int],
) -> None:
    spelled = {
        "↑↓": ("up", "down"),
        "←→": ("left", "right"),
        "tab/shift tab": ("tab", "shift+tab"),
        "esc": ("escape",),
    }

    def fresh() -> Shell:
        shell = _history("down", "down")
        screen(shell, *size)
        return shell

    announced = [each.key for each in fresh().page.hints() if each]
    assert announced
    for hint in announced:
        for key in spelled.get(hint, (hint,)):
            shell = fresh()
            before = screen(shell, *size)
            shell.press_key(key)
            assert shell.finished or before != screen(shell, *size), key


#: The keys that open each window of Space and History, and whether it
#: waits for a confirmation.
WINDOWS = {
    "statistics": ("4 i", False),
    "settings": ("4 ,", False),
    "theme": ("4 t", False),
    "star": ("4 *", False),
    "help": ("4 ?", False),
    "instances": ("4 o", False),
    "add": ("4 +", False),
    "delete": ("4 a d down", True),
    "category": ("4 a c down", True),
    "limits": ("4 a l", True),
    "reannounce": ("4 a n", True),
    "undo": ("5 down down down u", True),
}


def _opened(keys: str) -> Shell:
    page, *rest = keys.split()
    shell = _space_shell() if page == "4" else _history()
    for key in rest:
        shell.press_key(key)
        screen(shell, 80, 24)
        wait(shell, 2)
    return shell


@pytest.mark.parametrize("size", SMALL[:2])
@pytest.mark.parametrize(
    ("keys", "confirms"), WINDOWS.values(), ids=list(WINDOWS)
)
def test_every_window_is_drawn_whole_in_a_small_window(
    keys: str, confirms: bool, size: tuple[int, int]
) -> None:
    shell = _opened(keys)

    window = shell.stage.window
    assert window is not None
    assert _whole(shell, *size)
    if confirms:
        assert window.arming is not None and window.arming.whole


@pytest.mark.parametrize("tab", range(5))
def test_the_help_lists_every_key_at_the_smallest_size(tab: int) -> None:
    shell = _opened("4 ?")
    window = shell.stage.window
    assert window is not None
    for _ in range(tab):
        shell.press_key("tab")

    said = screen(shell, 80, 24)

    shown = shell.pages[window._shown].keys  # type: ignore[attr-defined]
    for key in (*shown, *EVERYWHERE):
        if key:
            assert key[0] in said and key[1] in said, key


@pytest.mark.parametrize("opened", ["4", "4 a", "4 ?", "5"])
def test_a_resize_keeps_the_page_the_choice_and_the_window(
    opened: str,
) -> None:
    page, *rest = opened.split()
    shell = _space_shell("right", "space") if page == "4" else _history("down")
    for key in rest:
        shell.press_key(key)
    wait(shell, 2)
    before = screen(shell, 120, 36)
    window = shell.stage.window

    for size in ((80, 24), (60, 20), (100, 30)):
        screen(shell, *size)

    assert screen(shell, 120, 36) == before
    assert shell.stage.window is window


def _hostile() -> FakeQbitClient:
    client = _client()
    for item in client.torrents:
        item.update(name=HOSTILE, category=HOSTILE, save_path="/\x1b[2J")
    return client


@pytest.mark.parametrize("size", SMALL[:2])
@pytest.mark.parametrize("keys", ["", "tab", "space", "space a d"])
def test_the_servers_text_in_a_small_window_brings_no_control_character(
    keys: str, size: tuple[int, int]
) -> None:
    shell = _space(_hostile())
    screen(shell, 80, 24)
    for key in keys.split():
        shell.press_key(key)
    _weighed(shell)

    frame = shell.draw(*size)

    assert visible(HOSTILE)[:6] in frame.text()
    assert "[2J]" not in frame.text()
    for cell in (cell for row in frame.rows for cell in row):
        assert cell.glyph == "" or cell.glyph.isprintable()


@pytest.mark.parametrize("size", SMALL[:2])
@pytest.mark.parametrize("tab", ["4", "5"])
def test_an_empty_library_in_a_small_window(
    tab: str, size: tuple[int, int]
) -> None:
    shell = shell_on(library_client(torrents=[]))
    screen(shell, *size)
    for key in (tab, "down", "enter", "space"):
        shell.press_key(key)
        screen(shell, *size)

    assert screen(shell, *size).strip()


@pytest.mark.parametrize("size", SMALL[:2])
def test_the_map_stays_in_a_small_window_when_the_instance_is_lost(
    size: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client()
    shell = _space(client)

    def fail(*args: object, **kwargs: object) -> None:
        raise ConnectionError("refused")

    monkeypatch.setattr(client, "sync_maindata", fail)
    shell.stage.controller.refresh()
    wait(shell, 1)

    said = screen(shell, *size)
    assert "×" in said.split("\n")[0]
    assert "example-1.iso" in said
    assert "Whole Disk" in said


def _shared_films(count: int) -> FakeQbitClient:
    """`count` films, the files of the first also used by a book."""
    films = [_held(k, 10, category="films") for k in range(1, count + 1)]
    book = _held(200, 1, category="books", content_path="/data/example-1.iso")
    client = library_client(torrents=[*films, book])
    client.tags = {"read"}
    return client


def _refuse(monkeypatch: pytest.MonkeyPatch, call: str) -> None:
    """qBittorrent does not answer `call`."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise qbittorrentapi.APIConnectionError("cut")

    monkeypatch.setattr(FakeQbitClient, call, refuse)


def _armed(shell: Shell, size: tuple[int, int]) -> str:
    """What shows, once it has been read and there long enough."""
    for seconds in (0.05, 2):
        screen(shell, *size)
        wait(shell, seconds)
    return screen(shell, *size)


def _asked_from_elsewhere(
    shell: Shell, size: tuple[int, int], count: int, keys: str
) -> None:
    """`keys` of the actions on `count` films, chosen then asked for from
    the other folder: the notes then say they are not shown."""
    screen(shell, *size)
    for number in range(1, count + 1):
        shell.stage.controller.toggle_selection(f"{number:040x}")
    for key in ["tab", "tab", "a", *keys.split()]:
        shell.press_key(key)
        screen(shell, *size)
        wait(shell, 0.05)


@pytest.mark.parametrize("size", SMALL[:2])
@pytest.mark.parametrize("refused", [False, True], ids=["asked", "refused"])
@pytest.mark.parametrize("count", [2, 4, 9])
def test_a_delete_of_shared_files_arms_in_a_small_window(
    count: int,
    refused: bool,
    size: tuple[int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if refused:
        _refuse(monkeypatch, "torrents_delete")
    shell = _space(_shared_films(count))
    _asked_from_elsewhere(shell, size, count, "d")
    window = shell.stage.window
    assert isinstance(window, DeleteWindow)
    _armed(shell, size)
    shell.press_key("down")
    said = _armed(shell, size)
    if refused:
        shell.press_key("enter")
        wait(shell, 2)
        _armed(shell, size)
        shell.press_key("down")
        said = _armed(shell, size)
        assert "Not confirmed" in said

    assert window.arming is not None and window.arming.whole
    assert _whole(shell, *size)
    for part in (
        f"Delete {count} torrents?",
        "You can't undo this.",
        f"{count} of them not shown here.",
        "The files stay on disk",
        "keeps shared files",
        "breaks",
        "Cancel",
    ):
        assert part in said, part
    assert "seedbox.exa" in said.split("\n")[0]
    assert "enter Confirm" in said.split("\n")[-1]


def _refused(shell: Shell, size: tuple[int, int]) -> str:
    """The window of `shell` once sent and refused, still whole and armed."""
    window = shell.stage.window
    assert window is not None
    _armed(shell, size)
    shell.press_key("enter")
    wait(shell, 2)
    said = _armed(shell, size)

    assert shell.stage.window is window
    assert _whole(shell, *size)
    assert window.arming is not None and window.arming.whole
    assert "seedbox.exa" in said.split("\n")[0]
    return said


#: The keys of each other confirmation of a selection, and the request it
#: sends.
REFUSED = {
    "category": ("c space", "torrents_set_category"),
    "tags": ("t space", "torrents_add_tags"),
    "limits": ("l right", "torrents_set_upload_limit"),
    "reannounce": ("n", "torrents_reannounce"),
    "pause": ("p", "torrents_pause"),
}


@pytest.mark.parametrize("size", SMALL[:2])
@pytest.mark.parametrize(("keys", "call"), REFUSED.values(), ids=list(REFUSED))
def test_every_confirmation_arms_with_a_refusal_to_say(
    keys: str,
    call: str,
    size: tuple[int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _refuse(monkeypatch, call)
    shell = _space(_shared_films(9))
    _asked_from_elsewhere(shell, size, 9, keys)

    assert "Not confirmed" in _refused(shell, size)


@pytest.mark.usefixtures("journal")
@pytest.mark.parametrize("size", SMALL[:2])
def test_an_undo_arms_with_a_refusal_to_say(size: tuple[int, int]) -> None:
    client, shell = _with_a_change()
    client.set_category_error = qbittorrentapi.APIConnectionError("cut")
    screen(shell, *size)
    shell.press_key("u")

    assert "Undo" in _refused(shell, size)
    assert client.torrents[0]["category"] == "linux"

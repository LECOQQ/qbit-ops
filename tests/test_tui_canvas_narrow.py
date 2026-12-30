"""The canvas in a window smaller than 120 x 36."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi

from qbit_ops import __version__
from qbit_ops.tui.canvas import narrow
from qbit_ops.tui.canvas.colours import mix
from qbit_ops.tui.canvas.frame import width_of
from qbit_ops.tui.canvas.shell import ALWAYS, Shell
from qbit_ops.tui.canvas.windows.backup import RestoreWindow
from qbit_ops.tui.canvas.windows.delete import DeleteWindow
from qbit_ops.tui.canvas.windows.help import EVERYWHERE
from qbit_ops.tui.canvas.windows.star import REPOSITORY
from qbit_ops.tui.formatting import visible
from tests.canvas_library import (
    library_client,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.support import FakeQbitClient
from tests.test_tui_canvas_backup import (
    _backup_file,
    _categorised,
    _Instances,
    _type,
)
from tests.test_tui_canvas_history import (
    _events,
    _moved,
    _with_a_change,
    journal,  # noqa: F401
)
from tests.test_tui_canvas_history import _shell as _history_shell
from tests.test_tui_canvas_instances import _welcome
from tests.test_tui_canvas_space import _client, _held, _picture, _space
from tests.test_tui_canvas_together import _asked_to_undo, _pause, _Together
from tests.test_tui_canvas_trackers import (
    _OFF,
    _WORKING,
    ALPHA,
    NEW,
    NEW_KEY,
    OLD_KEY,
    client_of,
    shell_with,
)

pytestmark = pytest.mark.tui

SMALL = [(80, 24), (100, 30), (119, 35)]
GIB = 2**30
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
    "opened",
    [
        lambda: shell_on(library_client()),
        lambda: _torrents(),
        lambda: _trackers(),
        lambda: _space_shell(),
        lambda: _history(),
    ],
    ids=["1", "2", "3", "4", "5"],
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


@pytest.mark.parametrize("size", SMALL[:2])
def test_the_first_run_keeps_the_name_over_its_sheet_in_a_small_window(
    size: tuple[int, int],
) -> None:
    shell, _ = _welcome()
    screen(shell, *size)

    for key in "seedbox.example":
        shell.press_key(key)
    said = screen(shell, *size)

    assert "qbit-ops needs" not in said
    assert "Connect to qBittorrent" in said
    assert "seedbox.example" in said
    assert __version__ in said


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


#: The keys that open each window of Trackers, Space and History, and whether
#: it waits for a confirmation.
WINDOWS = {
    "sort": ("2 s", False),
    "tracker-menu": ("3 a", False),
    "tracker-remove": ("3 a d down", True),
    "tracker-help": ("3 ?", False),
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
    pages: dict[str, Callable[[], Shell]] = {
        "2": _torrents,
        "3": _trackers,
        "4": _space_shell,
        "5": _history,
    }
    shell = pages[page]()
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


def _many_instances(count: int) -> _Together:
    """`count` instances of the same twelve torrents, a third stopped."""
    torrents = [
        torrent(
            number,
            state="stoppedUP" if number % 3 == 0 else "uploading",
            category="books" if number % 2 else "films",
            tags="kept, shared",
            content_path=f"/data/{number}",
        )
        for number in range(12)
    ]
    categories = {
        name: {"name": name, "savePath": f"/data/{name}"}
        for name in ("books", "films")
    }
    return _Together(
        **{
            f"instance-{n}": library_client(
                torrents=torrents,
                categories=categories,
                tags=["kept", "shared"],
            )
            for n in range(count)
        }
    )


@pytest.mark.parametrize(
    ("keys", "counted"),
    [
        (("a", "p"), "… and"),
        (("a", "d", "down", "down"), "more instances"),
        (("a", "c", "down", "down", "down"), "… and"),
        (("a", "t", "space", "down", "space"), "On instance-9:"),
        (("a", "l", "right", "down", "right"), "On instance-9:"),
    ],
    ids=["pause", "delete", "category", "tags", "limits"],
)
def test_a_question_about_many_instances_arms_in_a_small_window(
    keys: tuple[str, ...], counted: str
) -> None:
    both = _many_instances(10)
    for key in ("2", "ctrl+a", "/", *"example-1", "enter", *keys):
        both.shell.press_key(key)
        screen(both.shell, 80, 24)
        wait(both.shell, 0.2)
    for _ in range(5):
        screen(both.shell, 80, 24)
        wait(both.shell, 0.5)

    said = screen(both.shell, 80, 24)

    window = both.shell.stage.window
    assert window is not None and window.arming is not None
    assert window.arming.whole and _whole(both.shell, 80, 24)
    assert counted in said and "of them not shown here." in said
    hints = [hint for hint in window.hints() if hint and hint.key == "enter"]
    assert [hint.off for hint in hints] == [False]


def test_an_undo_on_many_instances_counts_those_a_small_window_leaves_out(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    both = _many_instances(10)
    for port, client in enumerate(both.clients.values(), 1):
        client.host = f"http://127.0.0.1:{port}"  # type: ignore[attr-defined]
    _pause(both, "example-1")
    _asked_to_undo(both)
    for _ in range(4):
        screen(both.shell, 80, 24)
        wait(both.shell, 0.5)

    said = screen(both.shell, 80, 24)

    window = both.shell.stage.window
    assert window is not None and window.arming is not None
    assert window.arming.whole and _whole(both.shell, 80, 24)
    listed = sum(f"On instance-{n}:" in said for n in range(10))
    assert 0 < listed < 10
    assert f"… and {10 - listed} more instances" in said


@pytest.mark.parametrize("size", SMALL[:2])
def test_the_sort_window_of_every_instance_is_whole_in_a_small_window(
    size: tuple[int, int],
) -> None:
    both = _Together()
    for key in ("2", "s"):
        both.shell.press_key(key)
        screen(both.shell, *size)
        wait(both.shell, 2)

    said = screen(both.shell, *size)

    assert both.shell.stage.window is not None
    assert "Instance" in said and "Space Freed" in said
    assert _whole(both.shell, *size)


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


@pytest.mark.parametrize(
    "keys",
    [
        *("3 r", "3 a s", "3 a k", "4 ,", "4 i", "4 *", "4 +"),
        *("4 a c down", "4 a l", "4 a n", "5 down down down u"),
    ],
)
def test_a_short_window_leaves_its_buttons_to_the_footer(keys: str) -> None:
    shell = _opened(keys)
    window = shell.stage.window
    assert window is not None

    def buttons(size: tuple[int, int]) -> int:
        screen(shell, *size)
        return sum(zone.bottom - zone.top == 3 for zone in window.zones)

    assert buttons((120, 36))
    assert not buttons((80, 24))


def test_the_help_of_a_short_window_ends_under_its_two_columns() -> None:
    shell = _opened("3 ?")

    said = screen(shell, 80, 24).split("\n")

    (row,) = [row for row in said if __version__ in row]
    assert row.index(__version__) > 40
    assert REPOSITORY not in row
    assert REPOSITORY in screen(shell, 120, 36)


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


def test_a_delete_that_fits_keeps_its_boxes_in_a_small_window() -> None:
    shell = _space_shell("right", "space", "right", "space", "a", "d")
    window = shell.stage.window
    assert isinstance(window, DeleteWindow)
    assert len(window.target.torrents) == 2

    boxes = [
        sum(row.count("╭") for row in _armed(shell, size).split("\n"))
        for size in ((80, 24), (120, 36))
    ]

    assert boxes[0] == boxes[1]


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
        "You can’t undo this.",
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


def _trackers(*keys: str, client: FakeQbitClient | None = None) -> Shell:
    """The Trackers page at 80 x 24, the silent tracker under the cursor."""
    shell = shell_with(client or client_of())
    screen(shell, 80, 24)
    for key in keys:
        shell.press_key(key)
    return shell


def _long_folder(*keys: str) -> Shell:
    torrents = [
        _held(1, 600, category="Public Domain Films"),
        _held(2, 3, category="books"),
    ]
    return _space(library_client(torrents=torrents), *keys)


def _one_tracker() -> Shell:
    return _trackers("shift+tab", client=client_of(((ALPHA, _WORKING),)))


#: A page, its width, and the last line it gives.
FEET: list[tuple[str, Callable[[], Shell], tuple[int, int], str]] = [
    (
        "space-long",
        _long_folder,
        (80, 24),
        "  tab Folder   enter Open Public Doma…   a Actions   ? Help   "
        "i Stats   * Star",
    ),
    (
        "space-long-marked",
        lambda: _long_folder("space"),
        (80, 24),
        "  enter Open Public Doma…   esc Back    a Actions    ? Help   "
        "i Stats   * Star",
    ),
    (
        "space-long",
        _long_folder,
        (100, 30),
        "  tab Folder  enter Open Public Doma…  space Select  a Actions  "
        "? Help  i Stats   * Star   t Theme",
    ),
    (
        "history",
        _history,
        (80, 24),
        "  ↑↓ Move   ←→ Day   tab/shift tab View         ? Help        "
        "i Stats   * Star",
    ),
    (
        "history-moved",
        lambda: _history("down", "down"),
        (80, 24),
        "  ←→ Day   tab View   enter Trackers   esc Back     ? Help    "
        "i Stats   * Star",
    ),
    (
        "trackers-silent",
        _trackers,
        (80, 24),
        "  tab View  enter Torrents    r Replace  a Actions    ? Help  "
        "i Stats   * Star",
    ),
    (
        "trackers-working",
        lambda: _trackers("down"),
        (80, 24),
        "  enter Torrents     r Unregistered   a Actions     ? Help    "
        "i Stats   * Star",
    ),
    (
        "trackers-needs",
        lambda: _trackers("shift+tab"),
        (80, 24),
        "  enter Torrents  esc Back    r Replace  a Actions    ? Help  "
        "i Stats   * Star",
    ),
    (
        "trackers-empty",
        _one_tracker,
        (80, 24),
        "  tab/shift tab View   esc Back      ? Help                   "
        "i Stats   * Star",
    ),
    (
        "trackers-silent",
        _trackers,
        (100, 30),
        "  ←→ Sort  tab View  enter Torrents    r Replace  a Actions    "
        "? Help   i Stats   * Star   t Theme",
    ),
    (
        "trackers-needs",
        lambda: _trackers("shift+tab"),
        (100, 30),
        "  tab View  enter Torrents  esc Back    r Replace  a Actions    "
        "? Help  i Stats   * Star   t Theme",
    ),
    (
        "overview",
        lambda: _overview((80, 24)),
        (80, 24),
        "  ←→ Turn  tab/shift tab Section  o Instances  + Add  ? Help  "
        "i Stats   * Star",
    ),
]


@pytest.mark.parametrize(
    ("opened", "size", "line"),
    [foot[1:] for foot in FEET],
    ids=[f"{foot[0]}-{foot[2][0]}" for foot in FEET],
)
def test_the_foot_of_a_small_page_drops_its_keys_in_order(
    opened: Callable[[], Shell], size: tuple[int, int], line: str
) -> None:
    shell = opened()

    assert screen(shell, *size).split("\n")[-1].rstrip() == line


@pytest.mark.parametrize(
    ("size", "shown"),
    [
        ((80, 24), "Name State Torrents Flow Buffer"),
        ((100, 30), "Name State Torrents Flow Sent Buffer Ratio"),
        ((119, 35), "Name State Torrents Flow Sent Received Buffer Ratio"),
    ],
)
def test_the_trackers_give_up_columns_as_the_window_narrows(
    size: tuple[int, int], shown: str
) -> None:
    shell = _trackers()

    titles = screen(shell, *size).split("\n")[4].split()

    assert [one for one in titles if one not in "↓↑"] == shown.split()


def _received() -> FakeQbitClient:
    """The three trackers, each torrent having received half what it sent."""
    client = client_of()
    for each in client.torrents:
        each["downloaded"] = 1024**3 // 2
    return client


@pytest.mark.parametrize(
    ("field", "title", "value"),
    [
        ("ratio", "Ratio", "2.00"),
        ("sent", "Sent", "3.0 GiB"),
        ("received", "Received", "1.5 GiB"),
    ],
)
def test_a_sorted_column_with_no_room_takes_the_place_of_the_flow(
    field: str, title: str, value: str
) -> None:
    shell = _trackers(client=_received())
    for _ in range(6):
        if shell.page.order.field != field:  # type: ignore[attr-defined]
            shell.press_key("right")
            screen(shell, 80, 24)

    rows = screen(shell, 80, 24).split("\n")

    assert title in rows[4] and "Flow" not in rows[4]
    (alpha,) = [row for row in rows[5:8] if "alpha.example" in row]
    assert value in alpha


@pytest.mark.parametrize(
    ("downloaded", "said"),
    [(0, "none"), (1024**2, "1024")],
    ids=["no-ratio", "wide-ratio"],
)
def test_a_ratio_the_column_cannot_hold_keeps_off_its_neighbour(
    downloaded: int, said: str
) -> None:
    client = client_of(((ALPHA, _WORKING),))
    client.torrents[0]["downloaded"] = downloaded
    shell = _trackers(client=client)

    row = screen(shell, 100, 30).split("\n")[5]

    assert row.split()[-1] == said


def test_a_long_tracker_name_is_cut_and_its_figures_are_not() -> None:
    long = "https://a-very-long-tracker-name.example-community.org/announce"
    client = client_of(((long, _WORKING), (long, _WORKING)))
    for each in client.torrents:
        each["downloaded"] = 1024**3 // 2
    shell = _trackers(client=client)

    row = screen(shell, 80, 24).split("\n")[5]

    assert "a-very-long-trac" in row and "…" in row
    assert "community.org" not in row
    assert "Working" in row and "+1.0 GiB" in row


def test_the_tracker_under_the_cursor_is_said_in_a_small_window() -> None:
    shell = _trackers()

    rows = screen(shell, 80, 24).split("\n")

    assert "1 of 3" in rows[8]
    assert "bravo.example" in rows[9] and rows[9].rstrip().endswith("Replace…")
    assert "Not answering for any of 1 torrent" in rows[10]
    assert "replace it" in rows[11]
    for title in ("Size", "Sent", "Received", "Only Here", "Seeding Time"):
        assert title in rows[13]
    assert "1.0 GiB" in rows[14]
    assert rows[16].lstrip().startswith("Flow")
    assert "Details" not in "".join(rows)


@pytest.mark.parametrize("size", SMALL[:2])
def test_the_replace_button_of_a_small_window_opens_its_sheet(
    size: tuple[int, int],
) -> None:
    shell = _trackers()
    rows = screen(shell, *size).split("\n")
    y, row = next((y, row) for y, row in enumerate(rows) if "Replace…" in row)

    shell.press(row.index("Replace…"), y)
    shell.release(row.index("Replace…"), y)

    assert "1 torrent announces to it" in screen(shell, *size)


def _press_said(shell: Shell, size: tuple[int, int], said: str) -> None:
    """A click on the first place `said` is drawn."""
    rows = screen(shell, *size).split("\n")
    y, row = next((y, row) for y, row in enumerate(rows) if said in row)
    shell.press(row.index(said), y)
    shell.release(row.index(said), y)


@pytest.mark.parametrize("size", SMALL[:2])
def test_the_unregistered_button_of_a_small_window_shows_them(
    size: tuple[int, int],
) -> None:
    shell = _trackers("down")

    _press_said(shell, size, "r Show 1 Unregistered")
    said = screen(shell, *size)

    assert shell.page.title == "Torrents"
    assert "state:unregistered" in said


def test_the_unregistered_button_shows_them_on_every_instance() -> None:
    refused = [
        {
            "url": "https://gone.example/announce",
            "msg": "Unregistered torrent",
            "status": 4,
        }
    ]
    both = _Together(
        **{
            name: library_client(
                torrents=[torrent(1, content_path="/data/a")],
                trackers_by_hash={torrent(1)["hash"]: refused},
            )
            for name in ("home", "attic")
        }
    )
    for controller in both.controllers.values():
        controller.apply_trackers(controller.collect_trackers())
    both.shell.press_key("3")
    wait(both.shell, 1)

    _press_said(both.shell, (80, 24), "r Show 2 Unregistered")

    assert both.shell.page.title == "Torrents"


@pytest.mark.parametrize(
    ("torrents", "said"),
    [
        (((_WORKING, _OFF),), "1 torrent lists it, 1 address off"),
        (((_WORKING,), (_OFF,)), "2 torrents list it, 1 address off"),
        (((_WORKING,),), "1 torrent announces to it"),
        (((_WORKING,), (_WORKING,)), "2 torrents announce to it"),
    ],
)
def test_a_count_of_torrents_agrees_with_what_they_do(
    torrents: tuple[tuple[dict[str, Any], ...], ...], said: str
) -> None:
    """One entry per torrent: what each of its addresses answers."""
    held = [torrent(number) for number in range(len(torrents))]
    client = library_client(
        torrents=held,
        trackers_by_hash={
            item["hash"]: [
                {"url": f"{ALPHA}/{number}", **answer}
                for number, answer in enumerate(answers)
            ]
            for item, answers in zip(held, torrents, strict=True)
        },
    )
    shell = _trackers(client=client)
    shell.press_key("a")
    shell.press_key("r")

    assert said in screen(shell, 80, 24)


@pytest.mark.parametrize("keys", [("r",), ("a", "s")])
@pytest.mark.parametrize("size", [(80, 24), (120, 36)])
def test_a_passkey_nobody_asks_for_is_written_in_off_ink(
    size: tuple[int, int], keys: tuple[str, ...]
) -> None:
    shell = _trackers()
    screen(shell, *size)
    for key in keys:
        shell.press_key(key)
    palette = shell.stage.palette

    def inks() -> tuple[object, object]:
        frame = shell.draw(*size)
        for row, line in zip(frame.rows, frame.text().split("\n"), strict=True):
            if "│  Passkey" in line:
                value = line.find("not needed")
                return (
                    row[line.index("│  Passkey") + 3].ink,
                    row[value].ink if value >= 0 else None,
                )
        raise AssertionError("no passkey field")

    off = (
        mix(palette.soft, palette.background, 0.45),
        mix(palette.faint, palette.background, 0.45),
    )
    assert inks() == off
    shell.press_key("down")
    assert inks()[1] == off[1]
    shell.press_key("up")
    shell.paste("https://new.example/announce/{passkey}")

    assert inks() == (palette.soft, None)


@pytest.mark.parametrize("size", SMALL[:2])
def test_more_trackers_than_lines_scroll_in_a_small_window(
    size: tuple[int, int],
) -> None:
    urls = [f"https://t{k:02}.example/announce" for k in range(30)]
    shell = _trackers(client=client_of(tuple((u, _WORKING) for u in urls)))
    shell.press_key("end")

    said = screen(shell, *size)

    assert "30 of 30" in said and "t29.example" in said
    assert "t00.example" not in said
    assert "Size" in said and "Seeding Time" in said


@pytest.mark.parametrize("size", SMALL[:2])
@pytest.mark.parametrize("opened", ["", "down", "shift+tab", "tab tab"])
def test_every_key_trackers_announces_acts_in_a_small_window(
    opened: str, size: tuple[int, int]
) -> None:
    spelled = {
        "↑↓": ("up", "down"),
        "←→": ("left", "right"),
        "tab/shift tab": ("tab", "shift+tab"),
        "esc": ("escape",),
    }

    def fresh() -> Shell:
        shell = _trackers(*opened.split())
        screen(shell, *size)
        return shell

    announced = [each.key for each in fresh().page.hints() if each]
    assert announced
    for hint in announced:
        moved = []
        for key in spelled.get(hint, (hint,)):
            shell = fresh()
            before = shell.page.title, screen(shell, *size)
            shell.press_key(key)
            moved.append(before != (shell.page.title, screen(shell, *size)))
        assert any(moved), (opened, hint)


#: The keys of each tracker change, what is pasted, and the call it makes.
TRACKER_CHANGES = {
    "replace": (("r",), NEW, "torrents_edit_tracker"),
    "add": (("a", "s"), NEW, "torrents_add_trackers"),
    "remove": (("a", "d", "down"), "", "torrents_remove_trackers"),
}


def _asked_of_a_tracker(
    shell: Shell, size: tuple[int, int], keys: tuple[str, ...], paste: str
) -> None:
    screen(shell, *size)
    for key in keys:
        shell.press_key(key)
        wait(shell, 1)
    shell.paste(paste)
    wait(shell, 1)


_PRIVATE = f"https://bravo.example/{OLD_KEY}/announce"


def _announcing(*lists: tuple[str, ...]) -> Shell:
    """The Trackers page of one torrent per list of addresses."""
    torrents = [torrent(number, size=1024**3) for number in range(len(lists))]
    by_hash = {
        each["hash"]: [{"url": url, **_WORKING} for url in urls]
        for each, urls in zip(torrents, lists, strict=True)
    }
    client = library_client(torrents=torrents, trackers_by_hash=by_hash)
    return _trackers(client=client)


def _every_warning_of_a_replacement() -> Shell:
    """Some move, some are there already, keys are lost and not recorded."""
    other = "https://delta.example/announce"
    return _announcing(*[(_PRIVATE,)] * 12, *[(_PRIVATE, other)] * 3)


def _every_line_of_a_passkey() -> Shell:
    """Long forms, the key elsewhere and written another way."""
    long = "a-rather-long-part-of-the-address-" * 3
    forms = (
        f"{OLD_KEY}/announce",
        f"announce?passkey={OLD_KEY}",
        f"announce?authkey={OLD_KEY}&x=1",
        f"{long}/{OLD_KEY}/announce",
    )
    return _announcing(
        *[(f"https://bravo.example/{form}",) for form in forms * 2],
        (f"https://bravo.example/announce?passkey={OLD_KEY.lower()}",),
        (
            "https://bravo.example/announce",
            f"https://other.example/{OLD_KEY}/announce",
        ),
    )


@pytest.mark.parametrize(
    ("opened", "keys", "typed"),
    [
        (
            _every_warning_of_a_replacement,
            ("a", "r"),
            ("https://delta.example/announce",),
        ),
        (_every_line_of_a_passkey, ("a", "k"), (OLD_KEY, NEW_KEY)),
    ],
    ids=["replace", "passkey"],
)
def test_the_longest_tracker_sheets_stay_whole_in_a_small_window(
    opened: Callable[[], Shell],
    keys: tuple[str, ...],
    typed: tuple[str, ...],
) -> None:
    shell = opened()
    for key in keys:
        shell.press_key(key)
        wait(shell, 1)
    for number, value in enumerate(typed):
        if number:
            shell.press_key("down")
        shell.paste(value)
        wait(shell, 1)

    said = _armed(shell, (80, 24))

    window = shell.stage.window
    assert window is not None and _whole(shell, 80, 24)
    assert window.arming is not None and window.arming.whole
    assert "seedbox.exa" in said.split("\n")[0]
    assert "enter" in said.split("\n")[-1]


@pytest.mark.usefixtures("journal")
@pytest.mark.parametrize("size", SMALL[:2])
@pytest.mark.parametrize(
    ("keys", "paste", "call"),
    TRACKER_CHANGES.values(),
    ids=list(TRACKER_CHANGES),
)
def test_a_tracker_change_arms_and_says_a_refusal_in_a_small_window(
    keys: tuple[str, ...],
    paste: str,
    call: str,
    size: tuple[int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _refuse(monkeypatch, call)
    shell = _trackers()
    _asked_of_a_tracker(shell, size, keys, paste)

    said = _armed(shell, size)
    window = shell.stage.window
    assert window is not None and _whole(shell, *size)
    assert window.arming is not None and window.arming.whole
    assert "seedbox.exa" in said.split("\n")[0]
    assert "enter" in said.split("\n")[-1]

    shell.press_key("enter")
    wait(shell, 2)

    said = _armed(shell, size)
    assert shell.stage.window is window and _whole(shell, *size)
    assert "seedbox.exa" in said.split("\n")[0]
    assert "Try Again" in said


def _overview(
    size: tuple[int, int] = (80, 24), client: FakeQbitClient | None = None
) -> Shell:
    shell = shell_on(client or library_client())
    screen(shell, *size)
    wait(shell, 2)
    screen(shell, *size)
    return shell


def _marked(shell: Shell, size: tuple[int, int]) -> str:
    """The row the Overview's cursor stands on."""
    rows = screen(shell, *size).split("\n")
    return next(row for row in rows if row.startswith("▎"))


@pytest.mark.parametrize("size", SMALL[:2])
def test_the_overview_of_a_small_window_says_its_sections(
    size: tuple[int, int],
) -> None:
    said = screen(_overview(size), *size)

    for expected in (
        "1 download stalled",
        "example-1.iso",
        "example-2.iso",
        "931.3 GiB free",
        "4 countries",
        "peers",
    ):
        assert expected in said


@pytest.mark.parametrize(
    ("size", "listed"),
    [((80, 24), False), ((80, 35), True), ((200, 30), True)],
)
def test_a_small_overview_lists_the_countries_when_it_has_room(
    size: tuple[int, int], listed: bool
) -> None:
    said = screen(_overview(size), *size)

    assert "4 countries" in said
    assert ("United States" in said) is listed


def _on_disks(*free: int) -> Shell:
    """A small Overview with no line left for its disks, one per figure."""
    paths = ["/data", "/ssd", "/cold"][: len(free)]
    client = library_client(api_version="2.15.2")
    client.torrents = [
        *client.torrents,
        *(
            # Its files gone, a second need that takes the lines of the disks.
            torrent(number, save_path=path, state="missingFiles")
            for number, path in enumerate(paths[1:], start=10)
        ),
    ]
    client.default_save_path = paths[0]
    client.free_space_at = dict(zip(paths, free, strict=True))
    shell = _overview((80, 24), client)
    controller = shell.stage.controller
    controller.apply_free_space(controller.collect_free_space())
    wait(shell, 3)
    return shell


@pytest.mark.parametrize(
    ("free", "said"),
    [
        ((2150 * GIB, 61 * GIB), "/data 2.1 TiB  /ssd 61 GiB"),
        ((2150 * GIB, 3481 * GIB), "/data 2.1 TiB  +1 more"),
        ((1000 * GIB, 1000 * GIB), "/data 1000 GiB  +1 more"),
    ],
    ids=["little to lose", "no decimal under 10", "a disk too many"],
)
def test_the_disks_of_a_small_overview_lose_decimals_before_a_disk(
    free: tuple[int, ...], said: str
) -> None:
    lines = screen(_on_disks(*free), 80, 24).split("\n")

    disks = next(line for line in lines if line.startswith("  Disks"))
    assert said in disks
    assert ("more" in disks) is ("more" in said)


def _four_needs(free: int, limited: bool = False) -> _Together:
    """Two instances nobody can reach, a download stalled and one failed:
    four lines of "Needs you" in All Together."""
    instances = {
        name: library_client(
            connection_status="firewalled",
            free_space=free,
            alt_speed_limits=limited,
        )
        for name in ("home", "attic")
    }
    instances["home"].torrents.append(torrent(6, state="missingFiles"))
    both = _Together(**instances)
    # A second of the rates: without one their rows are not drawn.
    for controller in both.controllers.values():
        rates = controller.collect_transfer_rates()
        assert rates is not None
        controller.settle_rate_sample(controller.open_rate_slot(), rates)
    wait(both.shell, 3)
    return both


@pytest.mark.parametrize(
    ("free", "said"),
    [
        (61 * GIB, "home 61 GiB  attic 61 GiB"),
        (10**12, "1.8 TiB free in all"),
    ],
    ids=["side by side", "in all"],
)
def test_four_needs_leave_the_disks_of_a_small_overview(
    free: int, said: str
) -> None:
    lines = screen(_four_needs(free).shell, 80, 24).split("\n")

    assert lines[10].startswith("  Needs you")
    assert said in next(one for one in lines if one.startswith("  Disks"))


def test_the_row_of_the_alternative_limits_is_not_taken() -> None:
    lines = screen(_four_needs(10**12, limited=True).shell, 80, 24).split("\n")

    assert lines[10].startswith("  Alternative limits are on")
    assert lines[11].startswith("  Needs you")


def test_a_small_overview_says_why_no_country_stands_there() -> None:
    shell = _overview()
    shell.stage.peers_by_country = False

    assert "Countries are off" in screen(shell, 80, 24)


@pytest.mark.parametrize("size", SMALL[:2])
def test_the_cursor_of_a_small_overview_reaches_every_line(
    size: tuple[int, int],
) -> None:
    shell = _overview(size)
    shell.press_key("tab")
    seen = [_marked(shell, size)]
    for _ in range(3):
        shell.press_key("down")
        seen.append(_marked(shell, size))

    assert "1 download stalled" in seen[0]
    assert "example-1.iso" in seen[1] + seen[2]
    assert "example-2.iso" in seen[1] + seen[2]
    assert "Disks" in seen[3]

    shell.press_key("enter")

    assert shell.page.title == "Space"


@pytest.mark.parametrize(
    ("turns", "large", "small"),
    [
        (("tab", "tab", "down"), "example-2.iso", "example-2.iso"),
        # No room for the library: the cursor takes the last line shown.
        (("tab", "tab", "tab"), "Library", "Disks"),
    ],
    ids=["arrival", "library"],
)
def test_a_resize_keeps_the_line_under_the_overview_cursor(
    turns: tuple[str, ...], large: str, small: str
) -> None:
    shell = _overview((120, 36))
    for key in turns:
        shell.press_key(key)
    rows = screen(shell).split("\n")
    assert large in next(row for row in rows if "▎" in row)

    assert small in _marked(shell, (80, 24))


def test_a_country_chosen_in_a_small_overview_takes_the_sections_place() -> (
    None
):
    shell = _overview()
    shell.press_key("down")

    said = screen(shell, 80, 24)

    assert "Moving Now" in said
    assert "Needs you" not in said

    shell.press_key("escape")

    assert "Needs you" in screen(shell, 80, 24)


def test_a_small_overview_with_nothing_left_to_choose_takes_its_keys() -> None:
    client = library_client(
        torrents=[torrent(1, state="stalledDL", progress=0.2)],
        free_space=-1,
    )
    shell = _overview((80, 24), client)
    shell.press_key("tab")
    assert "stalled" in _marked(shell, (80, 24))

    client.torrents = [torrent(1, state="uploading")]
    shell.stage.controller.refresh()
    wait(shell, 1)

    for key in ("down", "tab", "enter"):
        shell.press_key(key)
        assert screen(shell, 80, 24)
    assert not shell.finished


def _library() -> FakeQbitClient:
    """Thirty torrents seeding in one category, one of them arriving."""
    seeding = [
        torrent(n, state="uploading", category="linux", size=n * 10**9)
        for n in range(2, 31)
    ]
    arriving = torrent(1, state="downloading", progress=0.5, dlspeed=1_000_000)
    return library_client(torrents=[arriving, *seeding])


def _torrents(
    size: tuple[int, int] = (80, 24), client: FakeQbitClient | None = None
) -> Shell:
    shell = shell_on(client or _library())
    shell.press_key("2")
    screen(shell, *size)
    wait(shell, 2)
    screen(shell, *size)
    return shell


def _titles(said: str) -> list[str]:
    """The words of the row of the titles of the columns."""
    return said.split("\n")[4].split()


@pytest.mark.parametrize(
    ("size", "titles"),
    [
        ((80, 24), ["Name", "Size", "State", "↓", "Flow"]),
        ((100, 30), ["Name", "Size", "State", "↓", "Flow", "Ratio", "Seeds"]),
        (
            (200, 30),
            [
                *("Name", "Size", "State", "↓", "Flow", "Ratio", "Seeds"),
                "Category",
            ],
        ),
    ],
)
def test_the_small_list_of_torrents_keeps_the_columns_that_fit(
    size: tuple[int, int], titles: list[str]
) -> None:
    assert _titles(screen(_torrents(size), *size)) == titles


@pytest.mark.parametrize(
    ("size", "rows", "rule"),
    [((80, 24), 13, 18), ((100, 30), 19, 24), ((80, 35), 22, 27)],
)
def test_the_small_list_of_torrents_takes_the_height_there_is(
    size: tuple[int, int], rows: int, rule: int
) -> None:
    said = screen(_torrents(size), *size).split("\n")

    assert sum(".iso" in line for line in said[5:rule]) == rows
    assert said[rule].endswith(" 1 of 30 ──")


def test_the_search_of_a_small_window_stands_on_its_own_row() -> None:
    shell = _torrents()
    assert "Search" in screen(shell, 80, 24).split("\n")[3]

    shell.press(40, 3)
    for key in "example-1.iso":
        shell.press_key(key)
    wait(shell, 1)

    said = screen(shell, 80, 24).split("\n")
    assert "/ example-1.iso" in said[3]
    assert sum("▎" in line for line in said) == 1
    assert "example-2.iso" not in "\n".join(said)


def test_the_suggestions_of_a_small_window_open_under_the_search() -> None:
    shell = _torrents()
    for key in "/cat":
        shell.press_key(key)
    wait(shell, 1)

    said = screen(shell, 80, 24).split("\n")

    assert said[4].startswith("  ╭")
    assert "category:" in said[5]
    assert "linux" in said[5]


def test_a_title_pressed_in_a_small_window_sorts_by_it() -> None:
    shell = _torrents()
    row = screen(shell, 80, 24).split("\n")[4]

    shell.press(row.index("Size"), 4)
    wait(shell, 1)

    said = screen(shell, 80, 24).split("\n")
    assert "Size ↓" in said[4]
    assert "example-30.iso" in said[5]


@pytest.mark.parametrize(
    ("steps", "title", "said"),
    [
        (1, "Ratio ↓", "1.00"),
        (2, "Seeds ↓", "?"),
        (3, "Category ↓", "linux"),
    ],
)
def test_a_small_list_says_the_order_it_has_no_column_for(
    steps: int, title: str, said: str
) -> None:
    shell = _torrents()
    for _ in range(steps):
        shell.press_key("right")
    wait(shell, 1)

    rows = screen(shell, 80, 24).split("\n")

    assert title in rows[4]
    assert any(said in row for row in rows[5:18])


def test_a_small_list_of_every_instance_names_the_instance() -> None:
    both = _Together()
    both.press("2")

    said = screen(both.shell, 80, 24).split("\n")

    assert "Instance" in said[4]
    assert "Ratio" not in said[4]
    listed = "\n".join(said[5:18])
    assert "home" in listed and "attic" in listed


def test_the_detail_of_a_small_window_is_one_whole_card() -> None:
    shell = _torrents()

    shell.press_key("enter")
    wait(shell, 1)

    said = screen(shell, 80, 24).split("\n")
    card = [row for row in said[4:21] if "│" in row or "╰" in row]
    for expected in ("Ratio", "Uploaded", "Category", "Hash"):
        assert any(expected in row for row in card), expected
    assert "╰" in card[-1]

    shell.press_key("escape")

    assert "Hash" not in screen(shell, 80, 24)


def test_an_open_detail_leaves_the_selection_to_its_count() -> None:
    shell = _torrents()
    shell.press_key("space")
    shell.press_key("space")
    wait(shell, 1)
    closed = screen(shell, 80, 24).split("\n")[19]

    shell.press_key("enter")
    wait(shell, 1)

    assert "GiB" in closed
    opened = screen(shell, 80, 24).split("\n")[19]
    assert opened.split("│")[0].strip() == "2 selected"


@pytest.mark.parametrize("size", SMALL[:2])
@pytest.mark.parametrize("opened", ["", "space", "enter"])
def test_every_key_torrents_announces_acts_in_a_small_window(
    opened: str, size: tuple[int, int]
) -> None:
    spelled = {
        "↑↓": ("up", "down"),
        "←→": ("left", "right"),
        "tab/shift tab": ("tab", "shift+tab"),
        "esc": ("escape",),
    }

    def fresh() -> Shell:
        shell = _torrents(size)
        shell.press_key("down")
        for key in opened.split():
            shell.press_key(key)
        wait(shell, 2)
        screen(shell, *size)
        return shell

    announced = [each.key for each in fresh().page.hints() if each]
    assert announced
    for hint in announced:
        for key in spelled.get(hint, (hint,)):
            shell = fresh()
            before = screen(shell, *size)
            shell.press_key(key)
            wait(shell, 1)
            assert shell.finished or before != screen(shell, *size), key


def _instances(names: tuple[str, ...], size: tuple[int, int]) -> _Together:
    both = _Together(**{name: library_client() for name in names})
    both.shell.press_key("o")
    both.shell.press_key("o")
    wait(both.shell, 1)
    screen(both.shell, *size)
    return both


def test_a_small_window_of_the_instances_keeps_each_row_apart() -> None:
    size = (80, 24)
    said = screen(_instances(("home", "attic"), size).shell, *size)

    rows = [line.split("│")[2].split() for line in said.split("\n")[4:8]]
    assert rows[0] == "✓ All Together 2 of 2 answering 10".split()
    assert rows[1] == ["home", "127.0.0.1:1", "5"]
    assert rows[2] == ["attic", "127.0.0.1:1", "5"]
    # The entry stands in the box of the instances.
    assert rows[3] == "Add an Instance… +".split()


def test_a_small_window_of_the_instances_lists_five_of_them() -> None:
    names = ("home", "attic", "cellar", "spare", "last")
    size = (80, 24)
    said = screen(_instances(names, size).shell, *size)

    assert all(f" {name} " in said for name in names)


def test_a_small_window_of_the_instances_names_qbittorrent_once() -> None:
    size = (80, 24)
    both = _instances(("home", "attic"), size)
    both.shell.press_key("down")
    wait(both.shell, 1)

    said = screen(both.shell, *size)

    assert "Version" not in said
    assert said.count("qBittorrent") == 1
    assert "Version" in screen(both.shell, 100, 30)


def test_the_entry_of_a_small_window_of_the_instances_is_pressed() -> None:
    size = (80, 24)
    both = _instances(("home", "attic"), size)
    lines = screen(both.shell, *size).split("\n")
    row = next(n for n, line in enumerate(lines) if "Add an" in line)

    both.shell.press(lines[row].index("Add an"), row)
    wait(both.shell, 1)

    assert "Address" in screen(both.shell, *size)


@pytest.mark.parametrize("opened", [_torrents, lambda: _Together().shell])
def test_a_narrow_statistics_window_holds_its_titles(
    opened: Callable[[], Shell],
) -> None:
    shell = opened()
    screen(shell, 80, 24)
    shell.press_key("i")
    wait(shell, 2)

    said = screen(shell, 80, 24)

    assert "With Deleted Torrents" in said
    assert "Included" not in said
    assert "Deleted Torrents Included" in screen(shell, 100, 30)


def _restore_window(folder: Path, **fields: Any) -> _Instances:
    """The restore window of an instance, at 80 by 24, its preview read."""
    both = _Instances()
    _categorised(both.clients["attic"])
    both.manage("down")
    both.shell.press_key("r")
    _type(both.shell, str(_backup_file(folder, **fields)))
    wait(both.shell, 0.1)
    _arm_small(both.shell)
    return both


def _arm_small(shell: Shell) -> None:
    screen(shell, 80, 24)
    wait(shell, 0.05)
    screen(shell, 80, 24)
    wait(shell, 1.1)


def _offers_restore(shell: Shell) -> bool:
    """Whether the footer at 80 by 24 offers "enter Restore", not dimmed."""
    frame = shell.draw(80, 24)
    row = frame.text().splitlines()[-1]
    at = row.find("enter Restore")
    return at >= 0 and frame.rows[-1][at].ink != shell.stage.palette.faint


def test_the_fullest_restore_of_a_small_window_can_still_be_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "qbit_ops.changes_store.foretold_too_large", lambda *_: True
    )
    rules = {f"UNMISTAKABLE-{n}": {"enabled": True} for n in range(12)}
    both = _restore_window(
        tmp_path,
        # Long enough to take a line of its own.
        metadata={"qbit_host": f"https://{'seen.' * 20}example"},
        rss_rules={**rules, "held": {"mustContain": "film"}},
    )
    shell, client = both.shell, both.clients["attic"]
    window = shell.stage.window
    assert isinstance(window, RestoreWindow)
    client.rules["held"] = {"mustContain": "show"}
    shell.press_key("enter")  # read again: the instance changed
    _arm_small(shell)

    def refused(*args: object, **kwargs: object) -> None:
        raise RuntimeError("gone " * 1000)

    client.torrents_info = refused  # type: ignore[method-assign]
    shell.press_key("enter")
    _arm_small(shell)

    said = screen(shell, 80, 24)

    for warned in (
        "Restore attic",
        "gone",
        "The instance changed",
        "The 12 rules are on",
        "another address:",
        "https://seen.seen.",
        "1 rule differs here",
        "undo will not restore that change",
        "This change may be too large",
        "restore it.",
    ):
        assert warned in said
    assert _offers_restore(shell)
    # A figure is not a field: a click on one leaves the cursor on the path.
    typed = window.field
    row = next(
        number
        for number, line in enumerate(said.splitlines())
        if "Tags Added" in line
    )
    shell.press(said.splitlines()[row].index("Tags Added"), row)
    assert window.field is typed


def test_a_small_restore_with_room_keeps_one_figure_to_a_line(
    tmp_path: Path,
) -> None:
    shell = _restore_window(tmp_path).shell

    lines = screen(shell, 80, 24).splitlines()

    row = next(line for line in lines if "Categories Filled In" in line)
    assert "RSS Rules Added" not in row and "Already the Same" not in row
    assert _offers_restore(shell)


def test_a_small_back_up_window_keeps_a_blank_line_under_its_note() -> None:
    both = _Instances()
    both.manage("down")
    both.shell.press_key("b")
    _arm_small(both.shell)

    lines = screen(both.shell, 80, 24).splitlines()

    note = next(n for n, line in enumerate(lines) if "tracker keys" in line)
    edge = lines[note].rfind("│", 0, lines[note].index("tracker keys"))
    assert lines[note + 1][edge] == "│" and lines[note + 2][edge] == "╰"


@pytest.mark.parametrize(
    ("size", "rows", "found_by"),
    [((80, 24), 10, False), ((100, 30), 16, True), ((120, 36), 14, True)],
)
def test_the_peers_of_a_country_fit_their_window(
    size: tuple[int, int], rows: int, found_by: bool
) -> None:
    client = library_client()
    client.peers_by_hash[f"{4:040x}"] = [
        {"country_code": "fr", "up_speed": 2_000 * number, "dl_speed": 0}
        for number in range(20)
    ]
    shell = shell_on(client)
    screen(shell, *size)
    shell.press_key("down")
    wait(shell, 1)
    screen(shell, *size)
    shell.press_key("enter")
    wait(shell, 1)

    lines = screen(shell, *size).split("\n")

    top = next(n for n, line in enumerate(lines) if "╭" in line)
    column = lines[top].index("╭")
    bottom = next(
        n
        for n in range(top, len(lines))
        if lines[n][column : column + 1] == "╰"
    )
    counted = next(n for n, line in enumerate(lines) if " of 20" in line)
    listed = [line for line in lines if "example-4" in line]
    assert counted < bottom < len(lines) - 2
    assert f"1 to {rows} of 20" in lines[counted]
    assert len(listed) == rows
    assert any("Found By" in line for line in lines) is found_by
    # A rate is never written over how the peer was found.
    assert all("Tracker/Other" in line for line in listed) is found_by


@pytest.mark.parametrize("key", "12345")
def test_all_together_draws_every_tab_in_a_small_window(key: str) -> None:
    both = _Together()
    both.shell.press_key(key)
    wait(both.shell, 1)

    said = screen(both.shell, 80, 24)

    assert "qbit-ops needs" not in said
    assert "All Together" in said.split("\n")[0]


@pytest.mark.parametrize("size", SMALL)
@pytest.mark.parametrize("together", [False, True], ids=["one", "together"])
def test_the_panel_of_a_small_detail_is_framed_like_a_window(
    together: bool, size: tuple[int, int]
) -> None:
    shell = _Together().shell if together else shell_on(_library())
    shell.press_key("2")
    wait(shell, 2)
    screen(shell, *size)
    shell.press_key("enter")
    wait(shell, 2)

    frame = shell.draw(*size)

    corner = next(c for c in reversed(frame.rows[4]) if c.glyph == "╭")
    assert corner.ink == frame.palette.border

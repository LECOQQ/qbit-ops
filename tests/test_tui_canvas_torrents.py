from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

import pytest

from qbit_core.features.torrents import build_torrent_filter, select_torrents
from qbit_core.shared.sorting import TorrentSortField
from qbit_core.shared.torrent_states import build_torrent_snapshot
from qbit_ops.tui import state
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.canvas.colours import across
from qbit_ops.tui.canvas.listing import Listing
from qbit_ops.tui.canvas.pages.torrents import TorrentsPage
from qbit_ops.tui.canvas.pages.torrents_data import (
    ORDERS,
    TRAIL,
    VIEWS,
    Mood,
    Trails,
    condition,
    percent,
    since,
)
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.windows.sort import SortWindow
from qbit_ops.tui.formatting import visible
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


@pytest.fixture
def client() -> FakeQbitClient:
    return library_client(
        torrents=[
            torrent(1, state="stoppedUP", size=5_000, added_on=100),
            torrent(2, state="stalledUP", size=9_000, added_on=500),
            torrent(3, upspeed=900_000, size=1_000, added_on=400),
            torrent(4, state="stalledDL", progress=0.4, num_complete=0),
            torrent(5, state="downloading", progress=0.1, dlspeed=1_000),
            torrent(6, state="downloading", progress=0.9, dlspeed=500_000),
            torrent(7, state="error", size=3_000, added_on=300),
        ]
    )


@pytest.fixture
def shell(client: FakeQbitClient) -> Shell:
    shell = shell_on(client)
    shell.press_key("2")
    return shell


def _page(shell: Shell) -> TorrentsPage:
    assert isinstance(shell.page, TorrentsPage)
    return shell.page


def _listed(shell: Shell, edge: str = "[ ▎]", mark: str = "[ ●]") -> list[int]:
    """The torrents on screen, from top to bottom."""
    rows = "\n".join(screen(shell).split("\n")[5:27])
    pattern = rf"^{edge}{mark} example-(\d+)\.iso"
    found = re.findall(pattern, rows, re.MULTILINE)
    return [int(number) for number in found]


def _under_cursor(shell: Shell) -> int:
    (number,) = _listed(shell, "▎")
    return number


def _marked(shell: Shell) -> list[int]:
    """The torrents on screen that wear the mark of the selection."""
    return _listed(shell, mark="●")


def _type(shell: Shell, keys: str) -> None:
    for key in keys:
        shell.press_key("space" if key == " " else key)


# -- the list ----------------------------------------------------------------


def test_what_needs_a_look_comes_first(shell: Shell) -> None:
    assert _listed(shell) == [6, 5, 4, 7, 3, 2, 1]


@pytest.mark.parametrize(
    ("view", "listed"),
    [
        ("Downloading", [6, 5, 4]),
        ("Seeding", [3, 2]),
        ("Stopped", [1]),
        ("Needs you", [4, 7]),
    ],
)
def test_a_view_shows_as_many_torrents_as_it_says(
    shell: Shell, view: str, listed: list[int]
) -> None:
    for _ in range(VIEWS.index(view)):
        shell.press_key("tab")

    assert _listed(shell) == listed
    assert f"{view} {len(listed)}" in screen(shell)
    shell.press_key("escape")
    assert len(_listed(shell)) == 7


def test_the_cursor_follows_its_torrent(
    shell: Shell, client: FakeQbitClient
) -> None:
    for _ in range(4):
        shell.press_key("down")
    assert _under_cursor(shell) == 3

    client.torrents[5].update(state="stalledUP", progress=1.0, dlspeed=0)
    read_again(shell)
    wait(shell, 1)

    assert _listed(shell) == [5, 4, 7, 3, 2, 6, 1]
    assert _under_cursor(shell) == 3


def test_a_cursor_nobody_moved_stays_on_what_comes_first(
    shell: Shell, client: FakeQbitClient
) -> None:
    client.torrents[4].update(dlspeed=100_000_000)
    read_again(shell)
    wait(shell, 1)

    assert _under_cursor(shell) == 5


def test_the_cursor_survives_the_torrent_it_was_on(
    shell: Shell, client: FakeQbitClient
) -> None:
    shell.press_key("end")
    gone = client.torrents.pop(0)
    read_again(shell)
    wait(shell, 1)
    assert _under_cursor(shell) == 2

    client.torrents.append(gone)
    read_again(shell)
    wait(shell, 1)
    assert _under_cursor(shell) == 2
    client.torrents[0].update(state="downloading", progress=0.99, dlspeed=9**9)
    read_again(shell)
    wait(shell, 1)
    assert (_listed(shell)[0], _under_cursor(shell)) == (2, 2)


@pytest.mark.parametrize(
    ("line", "number", "listed"), [(0, 7, 2), (1, 4, 2), (2, 6, 7), (3, 5, 7)]
)
def test_what_the_overview_tells_opens_on_its_torrent(
    shell: Shell, line: int, number: int, listed: int
) -> None:
    _type(shell, "/example-2")
    shell.press_key("shift+left")
    shell.press_key("enter")
    for key in ("1", "tab", *["down"] * line, "enter"):
        shell.press_key(key)

    assert _under_cursor(shell) == number
    assert len(_listed(shell)) == listed


def test_what_the_instance_waits_for_is_not_a_torrent(
    client: FakeQbitClient,
) -> None:
    client.connection_status = "disconnected"
    shell = shell_on(client)
    for key in ("tab", "enter"):
        shell.press_key(key)

    assert shell.page.title == "Overview"
    assert "Statistics" in screen(shell)


def test_a_line_can_be_clicked(shell: Shell) -> None:
    shell.draw(120, 36)
    shell.press(30, 8)

    assert _under_cursor(shell) == 7
    assert "example-7.iso" in screen(shell).split("\n")[29]


def test_a_long_list_is_reached_to_its_end() -> None:
    client = library_client(torrents=[torrent(k) for k in range(100, 180)])
    shell = shell_on(client)
    shell.press_key("2")
    seen = set(_listed(shell))
    for _ in range(4):
        shell.press_key("pagedown")
        seen |= set(_listed(shell))

    assert seen == set(range(100, 180))
    assert _under_cursor(shell) == 179
    assert f"{80} of {80}" in screen(shell)
    shell.press_key("home")
    assert _under_cursor(shell) == 100


@pytest.mark.parametrize(
    ("torrents", "keys"),
    [([], ""), ([], "/x"), ([torrent(1)], "/nothing"), ([torrent(1)], "tab")],
)
def test_an_empty_list_says_why(
    torrents: list[dict[str, Any]], keys: str
) -> None:
    shell = shell_on(library_client(torrents=torrents))
    shell.press_key("2")
    for key in ["tab"] if keys == "tab" else keys:
        shell.press_key(key)
    for key in ("down", "end", "pageup"):
        shell.press_key(key)

    said = "Nothing matches" if torrents else "No torrent yet"
    assert said in screen(shell)


def test_nothing_is_said_of_a_library_nobody_read() -> None:
    shell = shell_on(library_client(), read=False)
    for key in ("2", "down", "tab", "right", "s", "escape", "/", "a"):
        shell.press_key(key)

    assert "No torrent" not in screen(shell)


# -- order -------------------------------------------------------------------


def test_every_order_of_the_command_line_is_there() -> None:
    fields = {order.field for order in ORDERS}

    assert fields == {"activity", *TorrentSortField}


@pytest.mark.parametrize("order", ORDERS, ids=lambda order: order.field)
def test_an_order_can_be_turned_around(shell: Shell, order: Any) -> None:
    page = _page(shell)
    page.sort_by(order)
    before, listed = screen(shell).split("\n")[4], _listed(shell)
    page.sort_by(order, reverse=True)
    after = screen(shell).split("\n")[4]

    assert ("↓" in before, "↑" in after) == (True, True)
    # The other orders have ties here, which stay in one order.
    if order.field in ("activity", "name"):
        assert _listed(shell) == listed[::-1]


def test_the_state_goes_from_receiving_to_stopped(shell: Shell) -> None:
    order = next(order for order in ORDERS if order.field == "state")

    _page(shell).sort_by(order)
    received_first = _listed(shell)
    _page(shell).sort_by(order, reverse=True)

    # Received, then stuck, then seeding, then stopped; names break ties.
    assert received_first == [5, 6, 4, 7, 2, 3, 1]
    assert _listed(shell) == [1, 2, 3, 4, 7, 5, 6]


def test_a_title_sorts_then_turns_around(shell: Shell) -> None:
    titles = screen(shell).split("\n")[4]
    assert "State ↓" in titles

    shell.press(titles.index("Size"), 4)
    assert _listed(shell)[:3] == [4, 5, 6]
    shell.press(screen(shell).split("\n")[4].index("Size"), 4)

    assert _listed(shell)[0] == 3


@pytest.mark.parametrize(
    "field", ["down", "up", "added_on", "seeding_time", "wasted", "freed"]
)
def test_the_title_of_an_order_without_a_column_turns_it_around(
    shell: Shell, field: str
) -> None:
    order = next(one for one in ORDERS if one.field == field)
    _page(shell).sort_by(order)
    turned = []
    for _ in range(2):
        shell.press(screen(shell).split("\n")[4].index(order.label), 4)
        page = _page(shell)
        turned.append((page.order, page.reverse))

    assert turned == [(order, True), (order, False)]


def test_the_title_over_the_waves_is_no_order(shell: Shell) -> None:
    shell.press(screen(shell).split("\n")[4].index("Flow"), 4)

    assert (_page(shell).order, _page(shell).reverse) == (ORDERS[0], False)


def test_the_arrows_go_from_column_to_column(shell: Shell) -> None:
    sorted_by = []
    for _ in range(6):
        shell.press_key("right")
        titles = screen(shell).split("\n")[4]
        sorted_by.append(titles[: titles.index("↓")].split()[-1])

        assert titles.split()[-2 if titles.endswith("↓") else -1] == "Category"

    assert sorted_by == ["Ratio", "Seeds", "Category", "Name", "Size", "State"]


def test_an_order_is_tried_then_kept_or_given_back(shell: Shell) -> None:
    _page(shell).sort_by(ORDERS[0], reverse=True)
    before = _listed(shell)
    for key in ("down", "down", "s", "down", "right"):
        shell.press_key(key)
    assert _listed(shell) == [7, 6, 5, 4, 3, 2, 1]

    shell.press_key("escape")
    assert _listed(shell) == before
    assert _under_cursor(shell) == before[2]
    assert shell.stage.window is None

    for key in ("s", "down", "enter"):
        shell.press_key(key)
    assert _listed(shell) == [1, 2, 3, 4, 5, 6, 7]
    assert shell.stage.window is None


@pytest.mark.parametrize(("width", "height"), [(120, 36), (160, 45)])
def test_the_sort_menu_opens_above_the_footer_on_the_right(
    shell: Shell, width: int, height: int
) -> None:
    shell.press_key("s")

    bottom = screen(shell, width, height).split("\n")[height - 3].ljust(width)

    left = width - 2 - SortWindow.width
    assert (bottom[left], bottom[width - 3]) == ("╰", "╯")


def _sort_menu(shell: Shell) -> list[str]:
    """What the sort menu's columns hold, from its title down."""
    lines = screen(shell).split("\n")
    left = 120 - 2 - SortWindow.width
    top = next(n for n, line in enumerate(lines) if "Sort By" in line)
    right = left + SortWindow.width - 1
    return [line[left + 1 : right] for line in lines[top:]]


def _sort_row(shell: Shell, order: Any) -> str:
    (row,) = (
        line.strip()
        for line in _sort_menu(shell)
        if line.lstrip(" ✓").startswith(f"{order.label}  ")
    )
    return row


@pytest.mark.parametrize("chosen", [ORDERS[0], ORDERS[1]], ids=["1st", "2nd"])
def test_the_sort_menu_says_what_each_order_puts_first(
    shell: Shell, chosen: Any
) -> None:
    _page(shell).sort_by(chosen)
    shell.press_key("s")

    for order in ORDERS:
        row = _sort_row(shell, order)
        said = f"‹ {order.forward} ›" if order is chosen else order.forward
        assert (row.endswith(said), "‹" in row) == (True, order is chosen)


def test_the_first_seven_orders_stand_apart(shell: Shell) -> None:
    shell.press_key("s")

    rows = _sort_menu(shell)

    rules = [at for at, row in enumerate(rows) if set(row.strip()) == {"─"}]
    assert rules[:2] == [1, 9]
    assert rows[2].lstrip(" ✓").startswith(ORDERS[0].label)
    assert rows[10].lstrip().startswith(ORDERS[7].label)


def test_the_arrow_to_the_other_way_is_the_lit_one(shell: Shell) -> None:
    shell.press_key("s")
    text, line = shell.stage.palette.text, shell.stage.palette.line

    def arrows() -> list[object]:
        cells = [cell for row in shell.draw(120, 36).rows for cell in row[74:]]
        return [cell.ink for cell in cells if cell.glyph in "‹›"]

    assert arrows() == [line, text]
    shell.press_key("right")
    assert _sort_row(shell, ORDERS[0]).endswith(f"‹ {ORDERS[0].backward} ›")
    assert arrows() == [text, line]


def _click_in_sort_menu(shell: Shell, order: Any, written: str) -> None:
    """Click `written` on the sort menu's row of `order`."""
    lines = screen(shell).split("\n")
    left = 120 - 2 - SortWindow.width
    top = next(n for n, line in enumerate(lines) if "Sort By" in line)
    (row,) = (
        n
        for n in range(top, len(lines))
        if lines[n][left:].lstrip("│ ✓").startswith(f"{order.label}  ")
    )
    shell.press(lines[row].index(written, left), row)


@pytest.mark.parametrize("written", [ORDERS[0].label, "‹", "›"])
def test_a_click_on_the_order_in_force_keeps_it_and_closes(
    written: str,
) -> None:
    # A list long enough to have a row behind the menu, where the click is.
    many = [torrent(number) for number in range(100, 130)]
    shell = shell_on(library_client(torrents=many))
    shell.press_key("2")
    _page(shell).sort_by(ORDERS[0], reverse=True)
    shell.press_key("down")
    under = _under_cursor(shell)
    shell.press_key("s")

    _click_in_sort_menu(shell, ORDERS[0], written)

    page = _page(shell)
    assert shell.stage.window is None
    assert (page.order, page.reverse) == (ORDERS[0], True)
    assert _under_cursor(shell) == under


def test_a_click_on_an_order_applies_it_and_closes(shell: Shell) -> None:
    _page(shell).sort_by(ORDERS[0], reverse=True)
    shell.press_key("s")

    _click_in_sort_menu(shell, ORDERS[1], ORDERS[1].label)

    page = _page(shell)
    assert shell.stage.window is None
    assert (page.order, page.reverse) == (ORDERS[1], False)


def test_a_measure_without_a_column_shows_while_it_sorts(shell: Shell) -> None:
    order = next(order for order in ORDERS if order.field == "added_on")
    assert "days ago" not in "".join(screen(shell).split("\n")[5:27])

    _page(shell).sort_by(order)

    lines = screen(shell).split("\n")
    assert order.label in lines[4]
    assert "days ago" in lines[5]
    assert _listed(shell)[:4] == [2, 3, 7, 1]


@pytest.mark.parametrize(
    ("field", "read", "amount", "figure", "word"),
    [
        ("added_on", "added_on", 5 * 86400, "5 days ago", "today"),
        ("seeding_time", "seeding_time", 3 * 86400, "3 days", "unknown"),
        ("wasted", "total_wasted", 5_000, "4.9 KiB", "unknown"),
    ],
)
def test_a_word_in_place_of_the_waves_steps_back_from_a_figure(
    field: str, read: str, amount: int, figure: str, word: str
) -> None:
    now = int(datetime.now().timestamp())
    # A date counts back from now, and a value nobody set is -1.
    held, other = (now - amount, now) if field == "added_on" else (amount, -1)
    client = library_client(
        torrents=[
            torrent(number, **{read: held if number % 2 else other})
            for number in range(1, 5)
        ]
    )
    shell = shell_on(client)
    shell.press_key("2")
    _page(shell).sort_by(next(o for o in ORDERS if o.field == field))

    under, palette = _under_cursor(shell), shell.stage.palette
    off_cursor = {
        said for number, said in _measures(shell).items() if number != under
    }

    assert off_cursor == {(figure, palette.soft), (word, palette.faint)}


_FREED = next(order for order in ORDERS if order.field == "freed")


@pytest.fixture
def holding() -> FakeQbitClient:
    """Two torrents on one file, one with nothing yet, one of unknown size
    and one which did not fetch every file."""
    held = (
        ("one", {"completed": 5_000}),
        ("pair", {"completed": 9_000}),
        ("pair", {"completed": 9_000}),
        ("four", {"completed": 0}),
        ("five", {}),
        ("six", {"completed": 2_000, "size": 2_000, "total_size": 4_000}),
    )
    torrents = [
        torrent(n, save_path="/data", content_path=f"/data/{path}", **fields)
        for n, (path, fields) in enumerate(held, 1)
    ]
    client = library_client(torrents=torrents)
    client.files_by_hash = {one["hash"]: ["a.bin"] for one in torrents}
    return client


def _by_space_freed(client: FakeQbitClient) -> Shell:
    shell = shell_on(client)
    shell.press_key("2")
    _page(shell).sort_by(_FREED)
    return shell


def _read_estimate(shell: Shell) -> None:
    controller = shell.stage.controller
    controller.apply_estimate(controller.collect_estimate(now=0.0))
    wait(shell, 0.1)


def _measures(shell: Shell) -> dict[int, tuple[str, object]]:
    """What each torrent on screen says in the place of its waves, and the
    ink it starts with."""
    rows = shell.draw(120, 36).rows
    said = {}
    for y, line in enumerate(screen(shell).split("\n")[:27]):
        number = re.search(r"example-(\d+)\.iso", line[:40])
        if number:
            words = line[77:96].strip()
            said[int(number[1])] = (words, rows[y][77].ink)
    return said


def test_the_list_sorts_by_the_space_a_delete_would_free(
    holding: FakeQbitClient,
) -> None:
    shell = _by_space_freed(holding)
    _read_estimate(shell)
    soft, faint = shell.stage.palette.soft, shell.stage.palette.faint
    shell.press_key("down")
    shell.press_key("down")

    assert _listed(shell) == [1, 6, 2, 3, 4, 5]
    # Words step back, but on the line of the cursor.
    assert _measures(shell) == {
        1: ("4.9 KiB", soft),
        6: ("≥ 2.0 KiB", soft),
        2: ("nothing, shared", soft),
        3: ("nothing, shared", faint),
        4: ("0 B", soft),
        5: ("unknown", faint),
    }
    _page(shell).sort_by(_FREED, reverse=True)
    assert _listed(shell) == [2, 3, 4, 6, 1, 5]


def _last_cells(shell: Shell) -> tuple[str, dict[int, str]]:
    """The titles of a small list, and the last cell of each of its six
    lines."""
    lines = screen(shell, 80, 24).split("\n")
    said = {}
    for line in lines[5:11]:
        number = re.search(r"example-(\d+)\.iso", line)
        assert number
        said[int(number[1])] = re.split(r" {2,}", line.rstrip())[-1]
    return lines[4], said


def test_a_small_list_sorted_by_space_freed_says_what_each_would_free(
    holding: FakeQbitClient,
) -> None:
    shell = _by_space_freed(holding)

    _, unread = _last_cells(shell)
    _read_estimate(shell)
    titles, said = _last_cells(shell)

    assert set(unread.values()) == {"not read"}
    assert titles.endswith("Frees ↓")
    assert said == {
        1: "4.9 KiB",
        6: "≥ 2.0 KiB",
        2: "shared",
        3: "shared",
        4: "0 B",
        5: "unknown",
    }


@pytest.mark.parametrize(
    ("held", "of", "written"),
    [
        (int(263.3 * 2**30), 1, "263 GiB"),
        (int(102.4 * 2**20), 1, "102 MiB"),
        (int(39.5 * 2**20), 1, "39.5 MiB"),
        (int(263.3 * 2**30), 2, "≥ 263 GiB"),
    ],
    ids=["GiB", "MiB", "small", "at least"],
)
def test_the_space_freed_is_written_as_the_size_is(
    held: int, of: int, written: str
) -> None:
    alone = torrent(
        1,
        size=held,
        total_size=of * held,
        completed=held,
        content_path="/data/one",
    )
    client = library_client(torrents=[alone])
    shell = _by_space_freed(client)
    _read_estimate(shell)

    lines = screen(shell).split("\n")[:27]
    line = next(line for line in lines if "example-1.iso" in line)
    said = _measures(shell)[1][0]

    assert (said, line.count(written.removeprefix("≥ "))) == (written, 2)


def test_a_space_not_read_yet_is_not_said_to_be_nothing(
    holding: FakeQbitClient,
) -> None:
    shell = _by_space_freed(holding)

    assert _listed(shell) == [1, 2, 3, 4, 5, 6]
    said = {words for words, _ink in _measures(shell).values()}
    assert said == {"not read yet"}


# -- search ------------------------------------------------------------------


def test_a_search_takes_every_character(shell: Shell) -> None:
    _type(shell, "/Q2té*?")

    assert not shell.finished
    assert shell.stage.window is None
    assert shell.page.title == "Torrents"
    assert "Q2té*?" in screen(shell)


def test_a_search_narrows_the_list_as_it_is_typed(shell: Shell) -> None:
    _type(shell, "/EXAMPLE 3")
    assert _listed(shell) == [3]
    shell.press_key("backspace")
    shell.press_key("backspace")
    assert len(_listed(shell)) == 7

    _type(shell, "z")
    shell.press_key("escape")
    assert len(_listed(shell)) == 7

    _type(shell, "/example 5")
    assert "Theme" not in screen(shell)
    shell.press_key("enter")
    shell.press_key("t")

    assert _listed(shell) == [5]
    assert shell.stage.window is not None
    shell.press_key("escape")
    shell.press_key("escape")
    assert len(_listed(shell)) == 7


def test_a_space_alone_hides_nothing(shell: Shell) -> None:
    _type(shell, "/ ")
    assert len(_listed(shell)) == 7
    _type(shell, "3")
    assert _listed(shell) == [3]


def test_a_large_library_is_searched_once_the_typing_pauses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = library_client(torrents=[torrent(k) for k in range(2_000)])
    shell = shell_on(client)
    searches: list[str] = []
    search = shell.stage.controller.set_search

    def counted_search(text: str) -> int:
        searches.append(text)
        return search(text)

    monkeypatch.setattr(shell.stage.controller, "set_search", counted_search)
    _type(shell, "/example-1999")
    assert searches == []
    assert "example-1999" in screen(shell).split("\n")[2]
    assert shell.pace() < 0.1

    wait(shell, 0.3)
    assert searches == ["example-1999"]
    assert _listed(shell) == [1999]
    _type(shell, "0")
    shell.press_key("escape")
    assert (searches[-1], len(_listed(shell))) == ("", 22)


def test_enter_applies_a_search_still_waiting() -> None:
    client = library_client(torrents=[torrent(k) for k in range(2_000)])
    shell = shell_on(client)
    shell.press_key("2")

    _type(shell, "/example-1999")
    shell.press_key("enter")

    assert _listed(shell) == [1999]


@pytest.mark.parametrize("arrives", [True, False], ids=["arrival", "nothing"])
def test_a_search_still_waiting_applies_back_on_its_tab(arrives: bool) -> None:
    client = library_client(torrents=[torrent(k) for k in range(2_100)])
    shell = shell_on(client)
    shell.press_key("2")
    _type(shell, "/example-99")
    page = _page(shell)

    shell.go_to("Overview")
    if arrives:
        client.torrents.append(torrent(9999))
        read_again(shell)
    wait(shell, 1)
    shell.go_to("Torrents")

    # example-99, its ten longer names, and the one that arrived.
    assert page.found == 11 + arrives


def test_done_applies_a_search_still_waiting() -> None:
    client = library_client(
        torrents=[
            torrent(k, category="films" if k < 5 else "") for k in range(2_100)
        ]
    )
    shell = shell_on(client)
    shell.press_key("2")

    _type(shell, "ffilms")
    shell.press_key("enter")
    shell.press_key("ctrl+a")

    assert _page(shell).text == "category:films"
    assert _page(shell).selected == {torrent(k)["hash"] for k in range(5)}


def test_a_long_search_is_applied_whole(shell: Shell) -> None:
    shell.press_key("/")
    shell.paste("-name:absent " * 30 + "3")

    assert _listed(shell) == [3]


@pytest.mark.parametrize("where", ["search", "sheet"])
def test_a_text_too_long_is_refused_and_said(shell: Shell, where: str) -> None:
    before = _listed(shell)

    shell.press_key("/" if where == "search" else "f")
    shell.paste("word " * 5_000)

    assert shell.stage.state.search == ""
    assert _listed(shell) == before
    assert "! Too long: not applied" in screen(shell)

    shell.press_key("escape")
    assert "Too long" not in screen(shell)


def test_a_search_opens_from_any_tab_and_ends_with_the_page(
    shell: Shell,
) -> None:
    shell.press_key("1")
    _type(shell, "/3")
    assert _listed(shell) == [3]

    titles = screen(shell).split("\n")[0]
    shell.press(titles.index("Trackers"), 0)
    assert shell.page.title == "Trackers"
    shell.press_key("2")
    shell.press_key("q")

    assert shell.finished


def test_text_is_pasted_in_the_search_only(shell: Shell) -> None:
    shell.paste("example-3")
    assert len(_listed(shell)) == 7

    shell.press_key("/")
    shell.paste("  example-3.iso\nsecond line")
    assert _listed(shell) == [3]
    assert "second" not in screen(shell)

    shell.paste("\x1b[2J")
    assert "\x1b" not in screen(shell)


def test_a_torrent_that_arrives_is_searched_too(
    shell: Shell, client: FakeQbitClient
) -> None:
    _type(shell, "/example-8")
    assert "Nothing matches" in screen(shell)

    client.torrents.append(torrent(8))
    shell.stage.controller.refresh()
    shell.press_key("8")
    shell.press_key("backspace")

    assert _listed(shell) == [8]


# -- filters -----------------------------------------------------------------


def _sorted_out() -> tuple[Shell, FakeQbitClient]:
    """Three torrents that categories, tags and sizes tell apart."""
    client = library_client(
        torrents=[
            torrent(1, category="films", tags="keep", size=5 * 1024**3),
            torrent(2, category="films", tags="rare", size=2 * 1024**2),
            torrent(3, category="music", size=20 * 1024**3),
        ]
    )
    client.trackers_by_hash = {
        torrent(1)["hash"]: _tracked("first.example.org"),
        torrent(2)["hash"]: _tracked("second.example.org"),
        torrent(3)["hash"]: _tracked("first.example.org"),
    }
    shell = shell_on(client)
    shell.press_key("2")
    return shell, client


def _read_trackers(shell: Shell) -> None:
    controller = shell.stage.controller
    controller.apply_trackers(controller.collect_trackers())
    wait(shell, 0.1)


def test_a_filter_narrows_the_list_and_what_a_refresh_brings() -> None:
    shell, client = _sorted_out()

    _type(shell, "/category:films size:>1GiB")
    assert _listed(shell) == [1]

    client.torrents.append(torrent(4, category="films", size=3 * 1024**3))
    read_again(shell)
    wait(shell, 0.1)

    assert sorted(_listed(shell)) == [1, 4]


def test_the_screen_says_a_value_only_starts_a_name() -> None:
    shell, _ = _sorted_out()

    _type(shell, "/category:fil")
    assert "Starts with: category:fil" in screen(shell)
    assert "Select These" in screen(shell)

    _type(shell, "ms")
    assert "Starts with" not in screen(shell)


def test_a_filter_not_understood_is_said_and_hides_nothing() -> None:
    shell, _ = _sorted_out()

    _type(shell, "/size:10GiB")

    assert len(_listed(shell)) == 3
    assert "! Not understood: size:10GiB" in screen(shell)


@pytest.mark.parametrize(
    "bounds", ["size:>10GiB size:<1GiB", "added:>7d added:<2d"]
)
def test_bounds_that_cross_are_said_in_place_of_nothing_matches(
    bounds: str,
) -> None:
    shell, _ = _sorted_out()

    _type(shell, f"/{bounds}")

    assert _listed(shell) == []
    assert f"Impossible range: {bounds}" in screen(shell)
    assert "Nothing matches" not in screen(shell)
    shell.press_key("escape")
    assert len(_listed(shell)) == 3
    assert "Impossible" not in screen(shell)


def test_the_filters_say_bounds_that_cross_as_they_are_typed() -> None:
    shell, _ = _sorted_out()
    for key in ("f", "tab", "tab"):
        shell.press_key(key)

    _type(shell, "10GiB")
    assert "Impossible" not in screen(shell)
    shell.press_key("right")
    _type(shell, "1GiB")

    assert "! Impossible range: size:>10GiB size:<1GiB" in screen(shell)
    for _ in "1GiB":
        shell.press_key("backspace")
    assert "Impossible" not in screen(shell)


@pytest.mark.parametrize(
    ("line", "kept"),
    [(3, [1, 2, 3, 4]), (4, [5, 6, 7, 8, 9, 10, 11])],
    ids=["state", "except-state"],
)
def test_the_stopped_are_told_from_the_others(
    line: int, kept: list[int]
) -> None:
    states = (
        "stoppedUP stoppedDL pausedUP pausedDL uploading stalledUP "
        "stalledDL downloading error checkingUP queuedUP"
    ).split()
    torrents = [torrent(n, state=each) for n, each in enumerate(states, 1)]
    shell = shell_on(library_client(torrents=torrents))
    shell.press_key("2")

    for key in ("f", "tab", *["down"] * line):
        shell.press_key(key)
    _type(shell, "stopped")
    shell.press_key("enter")

    assert sorted(_listed(shell)) == kept


def test_a_tracker_filter_keeps_nothing_until_the_trackers_are_read() -> None:
    shell, _ = _sorted_out()

    _type(shell, "/tracker:first")
    assert _listed(shell) == []
    assert "! Trackers not read yet" in screen(shell)

    _read_trackers(shell)

    assert sorted(_listed(shell)) == [1, 3]
    assert "not read" not in screen(shell)


def test_a_tracker_filter_says_how_many_torrents_it_could_not_judge() -> None:
    shell, client = _sorted_out()
    client.tracker_error_hashes = {client.torrents[0]["hash"]}
    _read_trackers(shell)

    _type(shell, "/-tracker:first")
    assert "! Trackers unread: 1 torrent " in screen(shell)

    client.torrents.append(torrent(9))
    read_again(shell)
    wait(shell, 0.1)
    assert "! Trackers unread: 2 torrents" in screen(shell)

    shell.press_key("escape")
    _type(shell, "/size:>1")
    assert "unread" not in screen(shell)


def _announcing() -> tuple[Shell, FakeQbitClient]:
    """Trackers that tell the rule of the command from a text prefix: two
    hosts one name starts, a port, a disabled one, a path without a scheme.
    """
    client = library_client(torrents=[torrent(n) for n in range(1, 8)])

    def at(url: str, status: int = 2) -> dict[str, Any]:
        return {"url": url, "status": status, "msg": ""}

    path = "UNMISTAKABLE-passkey/announce"
    announced = {
        1: [at(f"https://tracker.example.org/{path}")],
        2: [at(f"https://tracker.example:2710/{path}")],
        3: [
            at(f"https://tracker.example:2710/{path}"),
            at(f"https://b.test/{path}", 0),
            at(f"https://gone.test/{path}", 0),
        ],
        4: [at(f"https://other.test/{path}")],
        5: [at(f"https://b.test/{path}")],
        6: [at(f"other.test/{path}")],
    }
    client.trackers_by_hash = {
        torrent(number)["hash"]: each for number, each in announced.items()
    }
    shell = shell_on(client)
    shell.press_key("2")
    _read_trackers(shell)
    return shell, client


@pytest.mark.parametrize("excluded", [False, True])
@pytest.mark.parametrize(
    "value",
    [
        "tracker.example",
        "Tracker.Example.ORG",
        "tracker.example:2710",
        "https://other.test/UNMISTAKABLE-other/announce",
        "other.test",
        "b.test",
        "gone.test",
    ],
)
def test_a_tracker_filter_keeps_what_the_command_keeps(
    value: str, excluded: bool
) -> None:
    shell, client = _announcing()
    argument = "trackers_excluded" if excluded else "trackers"
    selector: dict[str, Any] = {argument: (value,)}
    command = build_torrent_filter(**selector)
    expected, _ = select_torrents(client, command)

    _page(shell).search(f"{'-' if excluded else ''}tracker:{value}")

    assert set(_listed(shell)) == {
        int(each.hash, 16) for each in expected.matched
    }


def test_only_a_host_a_torrent_announces_to_is_proposed() -> None:
    shell, _ = _announcing()

    _type(shell, "/tracker:")
    text = screen(shell)

    assert "b.test" in text
    assert "gone.test" not in text
    assert "UNMISTAKABLE" not in text


@pytest.mark.parametrize("where", ["search", "sheet"])
def test_a_pasted_announce_address_keeps_its_host_only(where: str) -> None:
    shell, _ = _announcing()
    address = "https://other.test/UNMISTAKABLE-passkey/announce"

    if where == "search":
        shell.press_key("/")
        shell.paste(f"tracker:{address}")
    else:
        shell.press_key("f")
        for _ in range(4):
            shell.press_key("tab")
        shell.paste(address)

    assert _page(shell).text == "tracker:other.test"
    assert "UNMISTAKABLE" not in screen(shell)


def test_each_pasted_address_is_cut_to_its_host_on_its_own() -> None:
    shell, _ = _announcing()
    first = "tracker:https://other.test/"
    second = f"{first}UNMISTAKABLE-passkey"

    shell.press_key("/")
    shell.paste(f"{first}  word   {second} -{second}")

    assert _page(shell).text == (
        "tracker:other.test  word   tracker:other.test -tracker:other.test"
    )
    assert "UNMISTAKABLE" not in screen(shell)


def test_an_address_that_cannot_be_read_is_never_said_back() -> None:
    shell, _ = _announcing()

    _type(shell, "/tracker:http://x.test:y/UNMISTAKABLE-passkey")
    shell.press_key("enter")

    assert "! Not understood: tracker:…" in screen(shell)


def test_tab_writes_the_key_then_its_values_one_after_the_other() -> None:
    shell, _ = _sorted_out()
    _type(shell, "/cat")
    assert "tab Complete" in screen(shell)

    shell.press_key("tab")
    assert _page(shell).text == "category:"
    films = next(
        line for line in screen(shell).split("\n") if "│  films" in line
    )
    assert films.rstrip(" │").endswith("2 torrents")

    shell.press_key("tab")
    assert _page(shell).text == "category:films"
    assert sorted(_listed(shell)) == [1, 2]

    shell.press_key("tab")
    assert _page(shell).text == "category:music"
    assert _listed(shell) == [3]


def test_the_offered_filters_are_counted_in_one_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each value offered was counted on its own: one walk of the library a
    value, and the same addresses judged again for each torrent."""
    shell, _ = _announcing()
    shell.press_key("/")
    _type(shell, "tracker")
    screen(shell)
    controller = shell.stage.controller
    walk, rule = controller._judged, state.has_tracker_host
    walks: list[bool] = []
    asked: list[tuple[tuple[str, ...], str]] = []

    def judged(trackers: bool) -> Any:
        walks.append(trackers)
        return walk(trackers)

    def has_host(urls: list[str], host: str) -> bool:
        asked.append((tuple(urls), host))
        return rule(urls, host)

    monkeypatch.setattr(controller, "_judged", judged)
    monkeypatch.setattr(state, "has_tracker_host", has_host)
    _type(shell, ":")
    screen(shell)
    monkeypatch.undo()

    assert len({host for _, host in asked}) > 1
    assert len(asked) == len(set(asked))
    assert len(walks) == 1


def test_a_suggestion_can_be_clicked() -> None:
    shell, _ = _sorted_out()
    _type(shell, "/category:")
    lines = screen(shell).split("\n")
    row, line = next(
        (row, line) for row, line in enumerate(lines) if "│  music" in line
    )

    shell.press(line.index("music"), row)

    assert _page(shell).text == "category:music"
    assert _listed(shell) == [3]


def test_a_search_that_answers_nothing_names_the_nearest_word() -> None:
    client = library_client(
        torrents=[torrent(1) | {"name": "Sintel 4K master"}]
    )
    shell = shell_on(client)
    shell.press_key("2")

    _type(shell, "/sintle")

    assert "Did you mean sintel?" in screen(shell)


def test_the_sheet_writes_the_search_and_cancel_gives_it_back() -> None:
    shell, _ = _sorted_out()
    _type(shell, "/example")
    shell.press_key("enter")

    # It opens on the section that filters already, the words' one.
    shell.press_key("f")
    shell.press_key("shift+tab")
    shell.press_key("right")

    assert _page(shell).text == "example category:films"
    assert "2 of 3 torrents" in screen(shell)
    shell.press_key("escape")
    assert (_page(shell).text, shell.stage.window) == ("example", None)

    shell.press_key("f")
    shell.press_key("shift+tab")
    shell.press_key("right")
    shell.press_key("enter")
    assert shell.stage.window is None
    assert sorted(_listed(shell)) == [1, 2]


def test_the_filters_window_has_one_button() -> None:
    shell, _ = _sorted_out()
    shell.press_key("f")

    said = screen(shell)

    # "Done" is the button and its key; "Cancel" only the key of `esc`.
    assert said.count("Done") == 2
    assert said.count("Cancel") == 1


def test_the_filters_window_is_as_tall_for_each_section() -> None:
    shell, _ = _sorted_out()
    shell.press_key("f")

    edges = set()
    for _section in range(5):
        lines = screen(shell).split("\n")[:-2]
        edges.add(
            tuple(
                row
                for row, line in enumerate(lines)
                if any(mark in line for mark in ("Filters", "Done", "╰"))
            )
        )
        shell.press_key("tab")

    (rows,) = edges
    assert len(rows) > 2


def test_the_line_under_the_open_section_takes_the_two_colours() -> None:
    shell, _ = _sorted_out()
    shell.press_key("f")

    frame = shell.draw(120, 36)

    lines = frame.text().split("\n")
    row = next(n for n, line in enumerate(lines) if "Name and State" in line)
    left = lines[row].index("Place")
    brand = shell.stage.palette.brand
    assert [cell.ink for cell in frame.rows[row + 1][left : left + 5]] == [
        across(brand, column / 5) for column in range(5)
    ]


def test_the_footer_says_what_the_arrows_of_a_range_do() -> None:
    shell, _ = _sorted_out()
    shell.press_key("f")
    shell.press_key("tab")
    shell.press_key("tab")

    assert "←→ Other Bound" in screen(shell)

    # "Wasted" has one bound only: the arrows have nowhere to go.
    for _field in range(5):
        shell.press_key("down")
    assert "←→" not in screen(shell).split("\n")[-1]


def test_the_footer_says_a_free_field_takes_its_text() -> None:
    shell, _ = _sorted_out()
    shell.press_key("f")
    assert "type Its Text" not in screen(shell)

    shell.press_key("tab")

    assert "type Its Text" in screen(shell)
    _type(shell, "abc")
    assert _page(shell).text == "abc"


def test_a_field_with_known_values_shows_any_between_its_arrows() -> None:
    shell, _ = _sorted_out()
    shell.press_key("f")

    said = screen(shell)
    assert "‹▏any  ›" in said
    assert said.index("↑↓ Move") < said.index("←→ Known Values")
    assert "  any " in said

    shell.press_key("right")
    assert "‹ films▏ ›" in screen(shell)


def test_the_sheet_takes_a_bound_and_clears_it() -> None:
    shell, _ = _sorted_out()
    shell.press_key("f")
    shell.press_key("tab")
    shell.press_key("tab")

    # The top row of a French keyboard gives its digits.
    _type(shell, "&GiB")
    shell.press_key("right")
    _type(shell, "9GiB")

    assert _page(shell).text == "size:>1GiB size:<9GiB"
    assert "1 of 3 torrents" in screen(shell)
    shell.press_key("ctrl+r")
    assert _page(shell).text == ""
    assert "All 3 torrents" in screen(shell)


def test_the_sheet_gives_back_every_filter_it_read() -> None:
    shell, _ = _sorted_out()
    text = (
        "example name:iso tag:keep tag:rare tag:a,b -category:music "
        "size:>1MiB size:<9GiB size:>2MiB added:<7d private:maybe "
        "done:yes tracker:none state:unregistered seeding:<2d size:10"
    )
    shell.press_key("/")
    shell.paste(text)
    shell.press_key("enter")

    shell.press_key("f")
    # A change, then its opposite: the sheet writes all it holds.
    for _ in range(4):
        shell.press_key("tab")
    for key in ("right", "backspace"):
        shell.press_key(key)

    assert sorted(_page(shell).text.split()) == sorted(text.split())


def test_the_sheet_takes_a_value_with_a_comma_as_one_value() -> None:
    folder = "/data/Films, 2024"
    client = library_client(
        torrents=[
            torrent(1, category="a,b", save_path=folder),
            torrent(2, category="a,b", save_path=folder),
            torrent(3, category="a", save_path=folder),
            torrent(4, category="b", save_path="/data/Films"),
        ]
    )
    shell = shell_on(client)
    shell.press_key("2")

    shell.press_key("f")
    shell.press_key("right")
    for _ in range(5):
        shell.press_key("down")
    shell.press_key("right")

    written = 'category:"a,b" folder:"/data/Films, 2024"'
    assert _page(shell).text == written
    shell.press_key("enter")
    assert sorted(_listed(shell)) == [1, 2]

    # Read back, then a change and its opposite.
    shell.press_key("f")
    shell.press_key("right")
    shell.press_key("left")
    assert _page(shell).text == written


# -- selection ---------------------------------------------------------------


def test_space_selects_then_moves_on(shell: Shell) -> None:
    shell.press_key("space")
    shell.press_key("space")

    assert _marked(shell) == [6, 5]
    assert _under_cursor(shell) == 4

    shell.press_key("up")
    shell.press_key("space")
    assert _marked(shell) == [6]


def test_what_a_search_hides_stays_selected_and_is_counted(
    shell: Shell,
) -> None:
    shell.press_key("space")
    shell.press_key("space")

    _type(shell, "/example-6")
    shell.press_key("enter")

    assert _marked(shell) == [6]
    assert "2 selected  (1 not shown)" in screen(shell)

    shell.press_key("/")
    shell.press_key("escape")
    assert _marked(shell) == [6, 5]
    assert "not shown" not in screen(shell)


def test_select_all_takes_what_is_shown_and_leaves_what_is_hidden(
    shell: Shell,
) -> None:
    shell.press_key("space")
    for _ in range(VIEWS.index("Stopped")):
        shell.press_key("tab")

    shell.press_key("ctrl+a")
    assert _marked(shell) == [1]
    assert "2 selected  (1 not shown)" in screen(shell)

    shell.press_key("ctrl+a")
    assert _marked(shell) == []
    assert "1 selected  (1 not shown)" in screen(shell)

    shell.press_key("ctrl+d")
    assert _page(shell).selected == set()


def test_a_filtered_list_offers_to_select_what_it_shows(shell: Shell) -> None:
    assert "ctrl a" not in screen(shell)

    shell.press_key("tab")

    assert "Select These 3" in screen(shell)


def test_a_single_torrent_shown_is_offered_as_it() -> None:
    shell, _ = _sorted_out()

    _type(shell, "/category:music")

    assert "ctrl a Select It " in screen(shell)


def test_the_offer_to_select_starts_two_columns_in_and_soft() -> None:
    shell, _ = _sorted_out()

    _type(shell, "/category:music")

    frame = shell.draw(120, 36)
    lines = zip(frame.rows, frame.text().splitlines(), strict=True)
    row, line = next(each for each in lines if "Select It" in each[1])
    assert line.startswith("── ctrl a Select It ")
    assert (row[3].ink, row[3].bold) == (shell.stage.palette.soft, True)


def test_a_filter_that_leaves_nothing_out_offers_no_selection() -> None:
    shell, _ = _sorted_out()

    _type(shell, "/size:>1MiB")

    assert _listed(shell) == [1, 2, 3]
    assert "Select These" not in screen(shell)


def test_the_dot_of_a_chosen_torrent_is_not_bold(shell: Shell) -> None:
    shell.press_key("space")

    frame = shell.draw(120, 36)

    dots = [row[1] for row in frame.rows if row[1].glyph == "●"]
    text = shell.stage.palette.text
    assert [(dot.ink, dot.bold) for dot in dots] == [(text, False)]


def test_escape_drops_the_selection_before_the_view(shell: Shell) -> None:
    shell.press_key("tab")
    shell.press_key("space")

    shell.press_key("escape")
    assert _page(shell).selected == set()
    assert _listed(shell) == [6, 5, 4]

    shell.press_key("escape")
    assert _listed(shell) == [6, 5, 4, 7, 3, 2, 1]


@pytest.mark.parametrize("held", ["space", "enter"])
def test_escape_does_what_it_says_when_nothing_matches(
    shell: Shell, held: str
) -> None:
    shell.press_key(held)
    _type(shell, "/zzzz")
    shell.press_key("enter")
    said = screen(shell)
    assert "esc shows them all again" in said
    assert "esc Back" in said

    shell.press_key("escape")

    page = _page(shell)
    assert page.found == page.held
    # The selection, and the open detail, are still there.
    assert page.selected or page.opened


@pytest.mark.parametrize(
    ("paths", "said"),
    [
        (("/data/a", "/data/b", "/data/c"), "6.0 GiB to free"),
        (("/data/a", "/data/b", "/data/a"), "6.0 GiB, 4.0 GiB to free"),
        (("/data/a", "/data/a", "/data/a"), "6.0 GiB, nothing to free"),
    ],
)
def test_the_selection_says_what_a_delete_of_it_would_free(
    paths: tuple[str, ...], said: str
) -> None:
    torrents = [
        torrent(
            number,
            size=size * 2**30,
            completed=size * 2**30,
            content_path=path,
        )
        for number, (size, path) in enumerate(
            zip((2, 4, 1), paths, strict=True), start=1
        )
    ]
    shell = shell_on(library_client(torrents=torrents))
    for key in ("2", "space", "space"):
        shell.press_key(key)
    before = screen(shell)
    assert "2 selected" in before
    assert "to free" not in before

    controller = shell.stage.controller
    controller.apply_freed(controller.collect_freed(shell.page.wants_freed()))

    assert said in screen(shell)


def test_a_torrent_that_leaves_the_library_leaves_the_selection(
    shell: Shell, client: FakeQbitClient
) -> None:
    shell.press_key("space")
    shell.press_key("space")
    assert shell.stage.notice is None

    client.torrents.pop(5)
    read_again(shell)
    wait(shell, 1)

    assert "1 selected" in screen(shell)
    assert shell.stage.notice is not None
    assert not shell.stage.notice.good


@pytest.mark.parametrize("before", [True, False])
def test_a_selection_does_not_follow_to_another_instance(
    shell: Shell, before: bool
) -> None:
    """The other instance holds the very same torrents here."""
    if before:
        shell.press_key("space")
    shell.stage.controller.reset_connection("elsewhere")
    wait(shell, 1)
    if not before:
        shell.press_key("space")
    else:
        assert _page(shell).selected == set()

    read_again(shell)
    wait(shell, 1)

    assert _page(shell).selected == set()
    assert "selected" not in screen(shell)


# -- the detail --------------------------------------------------------------


def _tracked(
    host: str, status: int = 2, msg: str = "UNMISTAKABLE-message"
) -> list[dict[str, Any]]:
    url = f"https://{host}/UNMISTAKABLE-passkey/announce"
    return [{"url": url, "status": status, "msg": msg}]


#: A host that could be a key reads as nothing a screen may write.
_KEY_HOST = "host.example;UNMISTAKABLE-FAKE-KEY-0000"


@pytest.mark.parametrize(
    "pasted",
    [
        f"https://{_KEY_HOST}/announce",
        "UNMISTAKABLE-FAKE-KEY-0000/announce",
    ],
)
@pytest.mark.parametrize("where", ["search", "sheet"])
def test_no_screen_draws_a_host_that_could_be_a_key(
    client: FakeQbitClient, where: str, pasted: str
) -> None:
    client.trackers_by_hash = {torrent(6)["hash"]: _tracked(_KEY_HOST, msg="")}
    shell = shell_on(client)
    shell.press_key("2")
    _read_trackers(shell)
    drawn = [screen(shell)]
    _type(shell, "/tracker:")
    drawn.append(screen(shell))
    shell.press_key("escape")
    shell.press_key("enter")
    drawn.append(screen(shell))
    assert "Tracker unknown" in " ".join(drawn[-1].split())
    shell.press_key("enter")

    if where == "search":
        shell.press_key("/")
        shell.paste(f"tracker:{pasted}")
    else:
        shell.press_key("f")
        for _ in range(4):
            shell.press_key("tab")
        shell.paste(pasted)
    drawn.append(screen(shell))

    assert _page(shell).text == "tracker:?"
    assert "unmistakable" not in "".join(drawn).lower()


def test_a_torrent_with_an_unshown_tracker_is_not_said_failing() -> None:
    client = library_client(torrents=[torrent(1), torrent(2)])
    failing = _tracked("gone.example.org", status=4)
    client.trackers_by_hash = {
        torrent(1)["hash"]: failing,
        torrent(2)["hash"]: [*failing, *_tracked(_KEY_HOST)],
    }
    shell = shell_on(client)
    shell.press_key("2")
    _read_trackers(shell)

    drawn = screen(shell)

    assert re.search(r"example-1\.iso .* × Announces fail ", drawn)
    assert not re.search(r"example-2\.iso .* × Announces fail ", drawn)


def _opened(client: FakeQbitClient) -> Shell:
    """The detail of example-6, the torrent the list opens on."""
    client.trackers_by_hash = {
        torrent(6)["hash"]: _tracked("first.example.org", status=4, msg=""),
        torrent(5)["hash"]: _tracked("second.example.org", msg=""),
    }
    shell = shell_on(client)
    shell.press_key("2")
    shell.press_key("enter")
    return shell


#: The panel of a wide window, and the card of a small one.
_DETAIL_SIZES = [(120, 36), (80, 24)]
#: Thirty-two hex digits, which nothing issued.
_HEX_WORD = "0123456789abcdef" * 2


def _detail_of(msg: str = "", status: int = 4, **fields: Any) -> Shell:
    """The detail of the one torrent of a library, over what its tracker
    answers."""
    client = library_client(torrents=[{**torrent(1), **fields}])
    tracked = _tracked("first.example.org", status=status, msg=msg)
    client.trackers_by_hash = {torrent(1)["hash"]: tracked}
    shell = shell_on(client)
    shell.press_key("2")
    shell.press_key("enter")
    return shell


@pytest.mark.parametrize("size", _DETAIL_SIZES)
def test_the_detail_says_what_a_tracker_answers(size: tuple[int, int]) -> None:
    said = screen(_detail_of("Torrent not registered"), *size)

    assert "“Torrent not registered”" in said


@pytest.mark.parametrize("size", _DETAIL_SIZES)
@pytest.mark.parametrize(
    ("msg", "said"),
    [
        ("Connection timed out", "“Connection timed out”"),
        ("unregistered torrent", "“unregistered torrent”"),
        (
            "Host not found (non-authoritative), try again later",
            "“Host not found…”",
        ),
        # The last clause which fits, and never a word alone.
        (
            "Not found. Ask the staff, they answer fast.",
            "“Not found. Ask the staff…”",
        ),
        ("Refused, your ratio went way down", "“Refused, your ratio"),
        (
            "Sorry, your ratio does not allow it today",
            "“Sorry, your ratio does not…”",
        ),
        (
            "<h1>Account disabled</h1>, <a href='/why'>read why</a> first",
            "“Account disabled…”",
        ),
        ("<br>" * 9, "“<br><br><br><br>"),
        ("Unregisteredtorrentof" * 3, "“UnregisteredtorrentofUnreg"),
    ],
    ids=[
        "timed out",
        "unregistered",
        "host",
        "clauses",
        "one word first",
        "words",
        "web page",
        "nothing but tags",
        "one long word",
    ],
)
def test_the_detail_says_the_cause_on_one_line(
    msg: str, said: str, size: tuple[int, int]
) -> None:
    drawn = screen(_detail_of(msg), *size).split("\n")

    quoted = [line for line in drawn if "“" in line or "”" in line]
    assert len(quoted) == 1
    assert said in quoted[0] and "”" in quoted[0]


@pytest.mark.parametrize(("msg", "status"), [("", 4), ("switched off", 0)])
def test_the_detail_quotes_nothing_without_an_answer(
    msg: str, status: int
) -> None:
    said = screen(_detail_of(msg, status))

    assert "first.example.org" in said
    assert "“" not in said


@pytest.mark.parametrize("size", _DETAIL_SIZES)
def test_the_answer_in_the_detail_keeps_no_key(size: tuple[int, int]) -> None:
    msg = f"no {_HEX_WORD} nor UNMISTAKABLE-passkey"

    said = screen(_detail_of(msg), *size)

    assert "<key>" in said
    assert _HEX_WORD[:8] not in said
    assert "UNMISTAKABLE" not in said


@pytest.mark.parametrize("size", _DETAIL_SIZES)
def test_the_answer_in_the_detail_brings_no_control_character(
    size: tuple[int, int],
) -> None:
    shell = _detail_of(f"bad{_HOSTILE}")

    frame = shell.draw(*size)

    # Spelled out, not dropped: what a stranger sent is seen for what it is.
    assert f"“{visible('bad' + _HOSTILE[:4])}" in frame.text()
    for cell in (cell for row in frame.rows for cell in row):
        assert cell.glyph == "" or cell.glyph.isprintable()


@pytest.mark.parametrize("size", _DETAIL_SIZES)
@pytest.mark.parametrize(
    ("wasted", "said"), [(5 * 1024**2, "5.0 MiB"), (None, "unknown")]
)
def test_the_detail_says_what_was_wasted(
    wasted: int | None, said: str, size: tuple[int, int]
) -> None:
    held: dict[str, Any] = {} if wasted is None else {"total_wasted": wasted}

    drawn = screen(_detail_of(**held), *size)

    assert re.search(rf"Wasted +{said} ", drawn)


def _panel_text(shell: Shell, start: str, size: tuple[int, int]) -> str:
    """The rows of the detail, from the column where `start` is written
    last, joined."""
    rows = screen(shell, *size).split("\n")
    column = max(row.rfind(start) for row in rows)
    room = size[0] - column - 5
    return "".join(row[column : column + room].rstrip() for row in rows)


@pytest.mark.parametrize(("size", "parts"), [((120, 36), 34), ((80, 24), 9)])
def test_the_detail_writes_a_long_name_in_full(
    size: tuple[int, int], parts: int
) -> None:
    name = ".".join(f"Part{number:02d}" for number in range(parts)) + ".iso"

    shell = _detail_of(name=name)

    assert name in _panel_text(shell, name[:12], size)


_REFUSAL = "Torrent not registered with this tracker."


@pytest.mark.parametrize(
    ("length", "msg", "lost", "whole"),
    [
        (13, "", set(), True),
        (13, _REFUSAL, set(), True),
        (40, "", set(), True),
        (40, _REFUSAL, {"Hash"}, True),
        (60, "", set(), True),
        (60, _REFUSAL, {"Hash"}, True),
        (90, "", set(), False),
        (90, _REFUSAL, {"Limits", "Hash"}, True),
    ],
)
def test_the_short_detail_keeps_the_folder_and_the_tags(
    length: int, msg: str, lost: set[str], whole: bool
) -> None:
    numbered = ".".join(f"Part{number:02d}" for number in range(13))
    name = numbered[: length - 4] + ".iso"
    shell = _detail_of(msg, name=name)

    drawn = screen(shell, 80, 24).split("\n")

    card = "\n".join(row[37:] for row in drawn)
    labels = "Ratio Uploaded Wasted Seeds Added Tracker Category Tags Folder"
    wanted = [*labels.split(), "Limits", "Hash"]
    assert {word for word in wanted if word not in card} == lost
    assert ("“Torrent not" in card) == bool(msg)
    assert (name in _panel_text(shell, name[:7], (80, 24))) == whole


def test_a_taller_short_detail_keeps_the_limits_beside_the_answer() -> None:
    drawn = screen(_detail_of(_REFUSAL), 80, 30)

    assert "“Torrent not" in drawn
    assert "Limits" in drawn and "Hash" in drawn


@pytest.mark.parametrize("size", _DETAIL_SIZES)
def test_a_name_without_end_leaves_the_detail_its_figures(
    size: tuple[int, int],
) -> None:
    said = screen(_detail_of(name="endless." * 500), *size)

    assert "Ratio" in said and "Uploaded" in said


@pytest.mark.parametrize(("height", "quoted"), [(50, 3), (36, 1)])
def test_short_of_rows_the_detail_quotes_the_worst_answer(
    height: int, quoted: int
) -> None:
    endless = {**torrent(1), "name": "endless." * 20}
    client = library_client(torrents=[endless, torrent(4)])
    client.trackers_by_hash = {
        torrent(1)["hash"]: [
            {
                "url": f"https://{name}.example.org/announce",
                "status": status,
                "msg": f"{name}: " + "no answer to give yet " * 3,
            }
            for name, status in (("first", 1), ("second", 4), ("third", 1))
        ]
    }
    shell = shell_on(client)
    shell.press_key("2")
    shell.press_key("enter")

    said = screen(shell, 120, height)

    assert said.count("“") == quoted
    assert "“second:" in said
    assert "Limits" in said and "share its files" in said


def test_the_detail_quotes_a_failing_tracker_past_the_third() -> None:
    client = library_client(torrents=[torrent(1)])
    client.trackers_by_hash = {
        torrent(1)["hash"]: [
            {
                "url": f"https://{name}.example.org/announce",
                "status": status,
                "msg": msg,
            }
            for name, status, msg in (
                ("first", 2, ""),
                ("second", 2, ""),
                ("third", 2, ""),
                ("fourth", 4, "Torrent not registered"),
            )
        ]
    }
    shell = shell_on(client)
    shell.press_key("2")
    shell.press_key("enter")

    said = screen(shell, 120, 36)

    assert "× fourth.example.org" in said
    assert "“Torrent not registered”" in said
    assert "and 1 more" in said


#: A tracker's status, and what it answered.
_UP, _LATE, _SILENT = (2, ""), (1, ""), (4, "")
_LATE_SAYS, _FAILS_SAYS = (1, "Not yet"), (4, "Gone")


@pytest.mark.parametrize(
    ("trackers", "shown"),
    [
        ((_UP, _UP, _LATE_SAYS, _FAILS_SAYS), "first ×fourth !third"),
        ((_UP, _UP, _SILENT, _LATE_SAYS), "first !fourth ×third"),
        ((_SILENT, _SILENT, _SILENT, _LATE_SAYS), "×first ×second ×third"),
        ((_SILENT, _SILENT, _SILENT, _FAILS_SAYS), "×first ×second ×fourth"),
    ],
)
def test_the_fourth_tracker_hides_no_worse_line(
    trackers: tuple[tuple[int, str], ...], shown: str
) -> None:
    client = library_client(torrents=[torrent(1)])
    client.trackers_by_hash = {
        torrent(1)["hash"]: [
            {
                "url": f"https://{name}.example.org/announce",
                "status": status,
                "msg": msg,
            }
            for name, (status, msg) in zip(
                ("first", "second", "third", "fourth"), trackers, strict=True
            )
        ]
    }
    shell = shell_on(client)
    shell.press_key("2")
    shell.press_key("enter")

    said = screen(shell, 120, 36)

    lines = re.findall(r"([×!]?) ?\b(\w+)\.example\.org", said)
    assert " ".join(sign + name for sign, name in lines) == shown


def test_the_detail_opens_beside_the_list(client: FakeQbitClient) -> None:
    shell = _opened(client)

    said = screen(shell)
    assert torrent(6)["hash"][:16] in said
    assert "× first.example.org" in said
    assert "UNMISTAKABLE" not in said
    assert _under_cursor(shell) == 6
    assert len(_listed(shell)) == 7

    shell.press_key("enter")
    assert torrent(6)["hash"][:16] not in screen(shell)


def test_the_detail_rows_stand_off_their_card_on_both_sides(
    client: FakeQbitClient,
) -> None:
    shell = _opened(client)

    said = screen(shell)

    assert re.search(r"│  Hash +[0-9a-f]{16}…  │", said)


@pytest.mark.parametrize("size", [(80, 24), (120, 36), (144, 44)])
@pytest.mark.parametrize(
    "rate,said",
    [
        (1024**2, r"↓ 1 MiB/s  ↑ 1 MiB/s "),
        (3 * 1024**2 // 2, r"↓ 1\.5 MiB/s +↑ 1\.5 MiB/s "),
    ],
)
def test_the_two_speed_limits_of_a_torrent_are_written_whole(
    size: tuple[int, int], rate: int, said: str
) -> None:
    client = library_client(
        torrents=[torrent(1, state="uploading", dl_limit=rate, up_limit=rate)]
    )
    shell = shell_on(client)
    shell.press_key("2")
    screen(shell, *size)
    shell.press_key("enter")
    wait(shell, 0.5)

    lines = screen(shell, *size).split("\n")

    [limits] = [line for line in lines if "│  Limits " in line]
    assert re.search(said, limits), limits


def test_the_detail_follows_the_cursor(client: FakeQbitClient) -> None:
    shell = _opened(client)

    shell.press_key("down")
    wait(shell, 0.1)

    said = screen(shell)
    assert torrent(5)["hash"][:16] in said
    assert "second.example.org" in said
    assert "first.example.org" not in said


def test_the_detail_stays_on_its_torrent_when_the_list_is_sorted_again(
    client: FakeQbitClient,
) -> None:
    shell = _opened(client)

    client.torrents[5]["dlspeed"] = 0
    read_again(shell)
    wait(shell, 1)

    assert _listed(shell)[0] != 6
    assert _under_cursor(shell) == 6
    assert torrent(6)["hash"][:16] in screen(shell)


def test_no_detail_is_read_while_the_page_is_not_shown(
    client: FakeQbitClient,
) -> None:
    shell = _opened(client)
    shell.press_key("1")

    # Its torrent leaves: the detail now stands on another one.
    del client.torrents[5]
    client.calls.clear()
    read_again(shell)
    wait(shell, 1)

    def read() -> list[str]:
        return [
            args[0]
            for name, args, _ in client.calls
            if name == "torrents_trackers"
        ]

    assert read() == []

    shell.press_key("2")
    wait(shell, 1)
    assert len(read()) == 1
    assert _under_cursor(shell) != 6


def test_the_detail_is_read_again_only_when_asked(
    client: FakeQbitClient,
) -> None:
    shell = _opened(client)
    client.trackers_by_hash[torrent(6)["hash"]] = _tracked("new.example.org")

    wait(shell, 5)
    assert "first.example.org" in screen(shell)

    shell.press_key("r")
    assert "new.example.org" in screen(shell)


@pytest.mark.parametrize("marked", [False, True])
def test_r_reads_the_library_again_with_no_detail_open(
    client: FakeQbitClient, marked: bool
) -> None:
    reads: list[None] = []
    shell = shell_on(client, refresh=lambda: reads.append(None))
    shell.press_key("2")
    if marked:
        shell.press_key("space")
    # A key of the help: the footer names it with the detail open only.
    assert "Read Again" not in screen(shell).split("\n")[-1]

    shell.press_key("r")

    assert reads == [None]


def test_the_keys_of_a_selection_all_fit_at_120_columns(
    client: FakeQbitClient,
) -> None:
    shell = shell_on(client)
    shell.press_key("2")
    shell.press_key("space")

    footer = screen(shell).split("\n")[-1]

    for hint in ("↑↓ Move", "space Select", "a Actions", "h Copy Hash"):
        assert hint in footer


def test_a_read_that_fails_keeps_what_was_read(
    client: FakeQbitClient,
) -> None:
    shell = _opened(client)
    client.tracker_error_hashes = {torrent(6)["hash"]}

    shell.press_key("r")

    detail = _page(shell)._detail
    assert detail is not None and detail.failed
    assert "first.example.org" in screen(shell)


def test_a_read_that_cannot_start_is_asked_again(
    client: FakeQbitClient,
) -> None:
    """The one before it is still under way."""
    busy = [True]

    def read(work: Any, done: Any) -> bool:
        if busy[0]:
            return False
        done(work(), None)
        return True

    shell = _opened(client)
    shell.stage.read = read
    shell.press_key("enter")
    shell.press_key("enter")
    wait(shell, 0.1)
    assert "first.example.org" not in screen(shell)

    busy[0] = False
    wait(shell, 0.1)

    assert "first.example.org" in screen(shell)


def test_the_detail_says_who_else_uses_the_files() -> None:
    where = {"content_path": "/data/one.iso", "save_path": "/data"}
    client = library_client(
        torrents=[torrent(1, added_on=2, **where), torrent(2, **where)]
    )
    shell = shell_on(client)
    shell.press_key("2")

    shell.press_key("enter")

    assert "files with example-" in screen(shell)


def test_escape_closes_the_detail_before_the_selection(
    client: FakeQbitClient,
) -> None:
    shell = _opened(client)
    shell.press_key("space")

    shell.press_key("escape")
    assert not _page(shell).opened
    assert _page(shell).selected

    shell.press_key("escape")
    assert not _page(shell).selected


def test_the_detail_closes_on_another_instance(
    client: FakeQbitClient,
) -> None:
    shell = _opened(client)

    shell.stage.controller.reset_connection("elsewhere")
    wait(shell, 1)
    read_again(shell)
    wait(shell, 1)

    assert not _page(shell).opened
    assert "example.org" not in screen(shell)


@pytest.mark.parametrize(
    ("keys", "copied"), [((), (6,)), (("space", "space"), (5, 6))]
)
def test_the_hashes_are_copied_one_per_line(
    client: FakeQbitClient, keys: tuple[str, ...], copied: tuple[int, ...]
) -> None:
    held: list[str] = []
    shell = shell_on(client, copy=lambda text: held.append(text) is None)
    shell.press_key("2")
    for key in (*keys, "h"):
        shell.press_key(key)

    assert held == ["\n".join(torrent(number)["hash"] for number in copied)]
    assert shell.stage.notice is not None
    assert shell.stage.notice.good


def test_a_copy_nobody_confirms_shows_the_hash(shell: Shell) -> None:
    shell.press_key("h")

    notice = shell.stage.notice
    assert notice is not None and not notice.good
    assert torrent(6)["hash"] in screen(shell)


async def test_the_terminal_reads_the_detail_and_takes_the_hash(
    client: FakeQbitClient,
) -> None:
    """What the image asks for, through the application and its workers."""
    wanted, held = torrent(6)["hash"], []
    client.trackers_by_hash = {wanted: _tracked("first.example.org")}
    app = CanvasApp(
        client_factory=lambda: client,
        host=HOST,
        refresh_interval=60,
        system_copy=lambda text: held.append(text) is None,
    )

    def said() -> str:
        rows = range(app.size.height)
        return "\n".join(app.canvas.render_line(row).text for row in rows)

    async with app.run_test(size=(120, 36)) as pilot:

        async def until(text: str) -> None:
            for _ in range(200):
                if text in said():
                    return
                await pilot.pause(0.02)
            raise AssertionError(f"never shown: {text}")

        await pilot.press("2")
        await until("example-6.iso")
        await pilot.press("enter")
        await until("first.example.org")
        await pilot.press("h")

        assert held == [wanted]
        assert app.clipboard == wanted


# -- what is said of a torrent -----------------------------------------------


@pytest.mark.parametrize(
    ("fields", "word", "mood"),
    [
        ({"state": "missingFiles"}, "Files missing", Mood.ERROR),
        ({"state": "error"}, "Error", Mood.ERROR),
        ({"state": "stoppedUP"}, "Stopped", Mood.QUIET),
        ({"state": "pausedDL", "progress": 0.5}, "Stopped", Mood.QUIET),
        ({"state": "checkingUP"}, "Checking", Mood.QUIET),
        ({"state": "moving"}, "Moving", Mood.QUIET),
        ({"state": "queuedUP"}, "Queued", Mood.QUIET),
        ({"state": "metaDL", "progress": 0}, "Metadata", Mood.BUSY),
        ({"state": "uploading", "upspeed": 9}, "Seeding", Mood.BUSY),
        ({"state": "forcedUP", "upspeed": 9}, "Seeding", Mood.BUSY),
        ({"state": "uploading"}, "Idle", Mood.QUIET),
        ({"state": "stalledUP"}, "Idle", Mood.QUIET),
        ({"state": "newInTheNextVersion"}, "Unknown", Mood.WARNING),
        (
            {"state": "downloading", "progress": 0.5, "dlspeed": 9},
            "Downloading",
            Mood.BUSY,
        ),
        (
            {
                "state": "stalledDL",
                "progress": 0.5,
                "availability": 0.7,
                "num_complete": 0,
                "num_seeds": 0,
                "num_leechs": 2,
            },
            "No seeds",
            Mood.WARNING,
        ),
        # Neither a peer nor a tracker was heard: nothing proves it.
        (
            {
                "state": "stalledDL",
                "progress": 0.5,
                "availability": 0,
                "num_complete": 0,
                "num_seeds": 0,
            },
            "Stalled",
            Mood.WARNING,
        ),
        (
            {"state": "stalledDL", "progress": 0.5, "num_complete": 4},
            "Stalled",
            Mood.WARNING,
        ),
        ({"state": "stalledDL", "progress": 0.5}, "Stalled", Mood.WARNING),
    ],
)
def test_a_state_in_a_word(
    fields: dict[str, Any], word: str, mood: Mood
) -> None:
    said = condition(build_torrent_snapshot(torrent(1, **fields)))

    assert (said.word, said.mood) == (word, mood)
    assert said.why.endswith(".")


@pytest.mark.parametrize(
    ("seeds", "counted"),
    [
        ({"num_complete": 44}, "from 44 seeds, "),
        ({"num_seeds": 1}, "from 1 seed, "),
        ({"num_seeds": 3, "num_complete": 44}, "from 44 seeds, "),
        ({}, "Downloading, "),
    ],
)
def test_a_download_names_the_seeds_the_column_counts(
    seeds: dict[str, int], counted: str
) -> None:
    fields = {"state": "downloading", "progress": 0.5, "dlspeed": 9}

    said = condition(build_torrent_snapshot(torrent(1, **fields, **seeds)))

    assert counted in said.why


def test_what_the_trackers_say_is_told_once_they_are_read() -> None:
    idle = [torrent(n) for n in (1, 2, 3)]
    client = library_client(
        torrents=[
            *idle,
            torrent(4, upspeed=9),
            torrent(5, state="pausedUP"),
        ]
    )
    lost = _tracked("lost.example.org", status=4, msg="Unregistered torrent")
    client.trackers_by_hash = {
        torrent(1)["hash"]: _tracked("fine.example.org"),
        torrent(2)["hash"]: lost,
        torrent(3)["hash"]: _tracked("gone.example.org", status=4),
        torrent(4)["hash"]: _tracked("fine.example.org"),
        torrent(5)["hash"]: lost,
    }
    shell = shell_on(client)
    shell.press_key("2")
    assert _listed(shell) == [4, 1, 2, 3, 5]
    assert "Announces fail" not in screen(shell)
    assert "fine.example.org" not in screen(shell)

    _read_trackers(shell)

    # Its host, under the list. The passkey in the address stays out.
    said = screen(shell)
    assert "fine.example.org" in said
    assert "UNMISTAKABLE" not in said

    # Above what rests, below what sends. A stopped torrent stays stopped.
    assert _listed(shell) == [4, 2, 3, 1, 5]
    shell.press_key("shift+tab")
    assert _listed(shell) == [2, 3]
    drawn = screen(shell)
    assert re.search(r"example-2\.iso .* ! Unregistered ", drawn)
    assert re.search(r"example-3\.iso .* × Announces fail ", drawn)


#: What opens each of the states the page adds to its list.
_OPENED = {
    "detail": ["enter"],
    "sheet": ["f", "right"],
    "suggestions": list("/category:"),
}
_HOSTILE = "\x1b[2J\x1b]52;c;ZXZpbA==\x07\r\n\x9b31m\u202eevil"


def _open(client: FakeQbitClient, opened: str) -> Shell:
    shell = shell_on(client)
    for key in ("2", *_OPENED[opened]):
        shell.press_key(key)
    wait(shell, 1)
    return shell


@pytest.mark.parametrize("size", [(120, 36), (140, 40), (190, 52), (260, 80)])
@pytest.mark.parametrize("opened", _OPENED)
def test_every_state_of_the_page_keeps_its_shape(
    client: FakeQbitClient, opened: str, size: tuple[int, int]
) -> None:
    frame = _open(client, opened).draw(*size)

    assert [len(row) for row in frame.rows] == [size[0]] * size[1]


@pytest.mark.parametrize("opened", _OPENED)
def test_every_state_of_the_page_takes_an_empty_library(opened: str) -> None:
    shell = _open(library_client(torrents=[]), opened)

    assert "Torrents" in screen(shell)


@pytest.mark.parametrize("opened", _OPENED)
def test_every_state_of_the_page_brings_no_control_character(
    opened: str,
) -> None:
    client = library_client(
        torrents=[
            {
                **torrent(1),
                "name": _HOSTILE,
                "category": _HOSTILE,
                "tags": _HOSTILE,
                "save_path": _HOSTILE,
            }
        ]
    )
    client.trackers_by_hash = {torrent(1)["hash"]: _tracked(_HOSTILE, msg="")}
    shell = _open(client, opened)
    _read_trackers(shell)

    frame = shell.draw(120, 36)

    assert visible(_HOSTILE)[:6] in frame.text()
    for cell in (cell for row in frame.rows for cell in row):
        assert cell.glyph == "" or cell.glyph.isprintable()


@pytest.mark.parametrize("opened", _OPENED)
def test_every_state_of_the_page_says_a_lost_instance(
    client: FakeQbitClient, opened: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = _open(client, opened)

    def fail(*args: object, **kwargs: object) -> None:
        raise ConnectionError("refused")

    monkeypatch.setattr(client, "sync_maindata", fail)
    shell.stage.controller.refresh()
    wait(shell, 1)

    assert "×" in screen(shell).split("\n")[0]


def test_a_download_is_never_said_to_be_over_too_early() -> None:
    assert percent(0.9999) == "99%"


@pytest.mark.parametrize("rate", [9**11, 9**9, 9**7, 9**6, 9**5, 9**4, 9, 1])
def test_the_time_left_leaves_the_percentage_alone(rate: int) -> None:
    slow = torrent(1, state="downloading", size=8 * 10**12, progress=0.45)
    shell = shell_on(library_client(torrents=[{**slow, "dlspeed": rate}]))
    shell.press_key("2")

    line = screen(shell).split("\n")[5]
    assert re.search(r" 45% +(> )?\d+ (s|min|h|d|y) ", line)


def test_how_long_ago_counts_the_nights() -> None:
    now = datetime(2027, 1, 2, 0, 5).astimezone()

    assert since(now - timedelta(minutes=1), now) == "today"
    assert since(now - timedelta(minutes=10), now) == "yesterday"
    assert since(now - timedelta(days=3), now) == "3 days ago"
    assert since(None, now) == "unknown"


def test_rates_are_kept_for_what_moves_and_for_a_while() -> None:
    def reading(**fields: Any) -> list[Any]:
        return [build_torrent_snapshot(torrent(1, **fields))]

    key, trails = torrent(1)["hash"], Trails()
    trails.record(reading())
    assert trails.of(key) == ()

    trails.record(reading(upspeed=9))
    trails.record(reading())
    assert trails.of(key) == ((9, 0), (0, 0))

    for _ in range(TRAIL):
        trails.record(reading())
    assert trails.of(key) == ()

    trails.record(reading(dlspeed=9))
    trails.record([])
    assert trails.of(key) == ()


# -- a long list -------------------------------------------------------------


def test_a_window_on_a_list_always_holds_the_cursor() -> None:
    listing = Listing()
    keys = [str(number) for number in range(50)]
    listing.show(keys)
    listing.fit(10)
    for key in ("end", "up", "pageup", "pageup", "down", "home", "pagedown"):
        listing.press_key(key)
        assert listing.cursor in listing.shown
        assert len(listing.shown) == 10

    listing.press_key("end")
    listing.fit(30)
    assert listing.shown == range(20, 50)
    listing.show(keys[:5])
    assert (listing.cursor, listing.shown) == (4, range(0, 5))
    listing.show([])
    assert (listing.current, listing.shown) == (None, range(0, 0))


@pytest.mark.parametrize("sending", [False, True], ids=["quiet", "sending"])
def test_a_tracker_in_trouble_does_not_light_a_torrent_at_rest(
    sending: bool,
) -> None:
    rate = 900_000 if sending else 0
    client = library_client(
        torrents=[
            torrent(1, state="downloading", progress=0.5, dlspeed=1_000),
            torrent(2, upspeed=rate),
        ]
    )
    client.trackers_by_hash = {
        torrent(2)["hash"]: _tracked("first.example.org", status=4)
    }
    shell = shell_on(client)
    shell.press_key("2")
    _read_trackers(shell)
    palette = shell.stage.palette

    lines = screen(shell).split("\n")
    y = next(y for y, line in enumerate(lines) if "example-2.iso" in line)
    row = shell.draw(120, 36).rows[y]

    assert "Announces fail" in lines[y]
    inks = (row[3].ink, row[lines[y].index("1.00")].ink)
    lit, resting = (palette.text, palette.soft), (palette.soft, palette.faint)
    assert inks == (lit if sending else resting)

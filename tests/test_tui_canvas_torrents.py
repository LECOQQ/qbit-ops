from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

import pytest

from qbit_core.shared.sorting import TorrentSortField
from qbit_core.shared.torrent_states import build_torrent_snapshot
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

    # What deleting would free is read from the files, not from the list.
    assert fields == {"activity", *TorrentSortField} - {"freed"}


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


def test_a_title_sorts_then_turns_around(shell: Shell) -> None:
    titles = screen(shell).split("\n")[4]
    assert "State ↓" in titles

    shell.press(titles.index("Size"), 4)
    assert _listed(shell)[:3] == [4, 5, 6]
    shell.press(screen(shell).split("\n")[4].index("Size"), 4)

    assert _listed(shell)[0] == 3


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


def test_a_measure_without_a_column_shows_while_it_sorts(shell: Shell) -> None:
    order = next(order for order in ORDERS if order.field == "added_on")
    assert "days ago" not in "".join(screen(shell).split("\n")[5:27])

    _page(shell).sort_by(order)

    lines = screen(shell).split("\n")
    assert order.label in lines[4]
    assert "days ago" in lines[5]
    assert _listed(shell)[:4] == [2, 3, 7, 1]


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


def test_a_long_text_pasted_by_mistake_is_cut(shell: Shell) -> None:
    shell.press_key("/")
    shell.paste("word " * 5_000)

    assert len(shell.stage.state.search) <= 255
    assert "Nothing matches" in screen(shell)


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
    assert "2 selected (1 not shown)" in screen(shell)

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
    assert "2 selected (1 not shown)" in screen(shell)

    shell.press_key("ctrl+a")
    assert _marked(shell) == []
    assert "1 selected (1 not shown)" in screen(shell)

    shell.press_key("ctrl+d")
    assert _page(shell).selected == set()


def test_a_filtered_list_offers_to_select_what_it_shows(shell: Shell) -> None:
    assert "ctrl a" not in screen(shell)

    shell.press_key("tab")

    assert "Select These 3" in screen(shell)


def test_escape_drops_the_selection_before_the_view(shell: Shell) -> None:
    shell.press_key("tab")
    shell.press_key("space")

    shell.press_key("escape")
    assert _page(shell).selected == set()
    assert _listed(shell) == [6, 5, 4]

    shell.press_key("escape")
    assert _listed(shell) == [6, 5, 4, 7, 3, 2, 1]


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
        ({"state": "newInTheNextVersion"}, "Unknown", Mood.QUIET),
        (
            {"state": "downloading", "progress": 0.5, "dlspeed": 9},
            "Downloading",
            Mood.BUSY,
        ),
        (
            {"state": "stalledDL", "progress": 0.5, "num_complete": 0},
            "No seeds",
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

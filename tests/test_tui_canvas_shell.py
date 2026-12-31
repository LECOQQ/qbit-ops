from __future__ import annotations

import re
import string
from collections.abc import Callable
from typing import Any

import pytest

from qbit_core.features.status import TransferRates
from qbit_ops.tui.canvas.frame import Frame, width_of
from qbit_ops.tui.canvas.narrow import MIN_HEIGHT, MIN_WIDTH
from qbit_ops.tui.canvas.pages.overview_data import Severity, read_overview
from qbit_ops.tui.canvas.palettes import PALETTES
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import STILL
from qbit_ops.tui.canvas.windows.help import EVERYWHERE
from qbit_ops.tui.canvas.windows.star import (
    OPENED,
    BugWindow,
    LinkWindow,
    StarWindow,
    has_browser,
)
from qbit_ops.tui.data import Reading
from qbit_ops.tui.formatting import visible
from tests.canvas_library import (
    TRAFFIC,
    library_client,
    read_again,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.test_tui_canvas_history import _events, _moved
from tests.test_tui_canvas_instances import _read_row

pytestmark = pytest.mark.tui

SIZES = [(120, 36), (140, 40), (190, 52), (260, 80)]
WINDOWS = {
    "statistics": "i",
    "settings": ",",
    "theme": "t",
    "star": "*",
    "bug": "!",
    "help": "?",
}


@pytest.fixture
def shell() -> Shell:
    return shell_on(library_client())


def _find(shell: Shell, text: str) -> tuple[int, int]:
    """Where `text` is on screen, to click it."""
    for row, line in enumerate(screen(shell).split("\n")):
        if text in line:
            return line.index(text), row
    raise AssertionError(f"{text!r} is not on screen")


def _click(shell: Shell, text: str) -> None:
    x, y = _find(shell, text)
    shell.press(x, y)
    shell.release(x, y)


def _colours(frame: Frame) -> list[tuple[object, ...]]:
    return [tuple(cell) for row in frame.rows for cell in row]


# -- the image ---------------------------------------------------------------


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("keys", ["", *"2345", "2s", *WINDOWS.values()])
def test_every_image_keeps_its_shape(
    shell: Shell, size: tuple[int, int], keys: str
) -> None:
    for key in keys:
        shell.press_key(key)
    wait(shell, 1)

    frame = shell.draw(*size)

    assert (len(frame.rows), {len(row) for row in frame.rows}) == (
        size[1],
        {size[0]},
    )
    for line in frame.text().split("\n"):
        assert width_of(line) <= size[0]


def test_the_overview_says_what_the_library_does(shell: Shell) -> None:
    said = screen(shell)

    for expected in (
        "seedbox.example",
        "4 countries",
        "United States",
        "1 download stalled",
        "example-1.iso",
        "2 of 5",
        "3.00",
    ):
        assert expected in said
    assert said.index("example-1.iso") < said.index("example-2.iso")


@pytest.mark.parametrize("size", [(79, 60), (200, 23), (20, 5), (1, 1)])
def test_a_window_too_small_says_the_size_it_needs(
    shell: Shell, size: tuple[int, int]
) -> None:
    said = screen(shell, *size)

    assert said.strip()
    if size[0] > 60:
        assert f"{MIN_WIDTH} x {MIN_HEIGHT}" in said


def test_the_servers_text_brings_no_control_character() -> None:
    hostile = "\x1b[2J\x1b]52;c;ZXZpbA==\x07\r\n\x9b31m\u202eevil"
    client = library_client(
        torrents=[
            {
                **torrent(k, state="downloading", progress=0.5, dlspeed=9),
                "name": hostile,
                "category": hostile,
                "save_path": "/\x1b[2J",
                "tags": "\x1b[2J",
            }
            for k in (1, 2, 4)
        ]
    )
    shell = shell_on(client)

    shown = visible(hostile)[:6]
    assert shown.isprintable()
    for key in ("", "i", "escape", "2", "/", "e"):
        shell.press_key(key)
        wait(shell, 1)
        frame = shell.draw(120, 36)
        assert shown in frame.text()
        assert key != "2" or frame.text().count(shown) == 9
        for cell in (cell for row in frame.rows for cell in row):
            assert cell.glyph == "" or cell.glyph.isprintable()


# -- keys --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "title"),
    [
        ("2", "Torrents"),
        ("é", "Torrents"),
        ("5", "History"),
        ("(", "History"),
        ("shift+left", "History"),
        ("shift+right", "Torrents"),
    ],
)
def test_a_tab_opens_from_any_keyboard(
    shell: Shell, key: str, title: str
) -> None:
    shell.press_key(key)

    assert shell.page.title == title


@pytest.mark.parametrize("window", ["", "?"])
@pytest.mark.parametrize("key", ["²", "½", "0", "6", "9", "f2", "ß"])
def test_a_key_without_a_meaning_changes_nothing(
    shell: Shell, window: str, key: str
) -> None:
    for opened in window:
        shell.press_key(opened)
    before = shell.stage.window

    shell.press_key(key)

    assert shell.page.title == "Overview"
    assert shell.stage.window is before


def _announced(shell: Shell) -> list[str]:
    window = shell.stage.window
    hints = window.hints() if window else shell.page.hints()
    return [hint.key for hint in hints if hint]


_SPELLED = {
    "↑↓": ("up", "down"),
    "←→": ("left", "right"),
    "tab/shift tab": ("tab", "shift+tab"),
    "esc": ("escape",),
    "ctrl r": ("ctrl+r",),
    # Not a key: any character does it.
    "type": ("a",),
}


@pytest.mark.parametrize(
    "opened",
    [
        "",
        "2 down",
        "2 space",
        "2 down enter z z",
        "2 s",
        "2 / e down",
        "2 / s down",
        "2 f",
        "2 f tab x",
        "2 f tab tab",
        "+",
        "4 enter",
        "4 space",
        *"345",
        *WINDOWS.values(),
    ],
)
def test_every_key_the_footer_announces_does_something(opened: str) -> None:
    def fresh() -> Shell:
        shell = shell_on(library_client())
        for key in opened.split():
            shell.press_key(key)
            wait(shell, 1)
        return shell

    announced = _announced(fresh())
    assert announced
    for hint in announced:
        for key in _SPELLED.get(hint, (hint,)):
            shell = fresh()
            before = _colours(shell.draw(120, 36))
            shell.press_key(key)
            after = _colours(shell.draw(120, 36))
            assert shell.finished or before != after, (opened, key)
    # A key announced alone never has a twin that acts unannounced.
    if "tab" in announced:
        shell = fresh()
        before = _colours(shell.draw(120, 36))
        shell.press_key("shift+tab")
        assert _colours(shell.draw(120, 36)) == before, (opened, "shift+tab")


@pytest.mark.parametrize("key", WINDOWS.values())
@pytest.mark.parametrize("way_out", ["escape", "enter"])
def test_a_window_closes(shell: Shell, key: str, way_out: str) -> None:
    shell.press_key(key)
    assert shell.stage.window is not None
    if isinstance(shell.stage.window, LinkWindow) and way_out == "enter":
        return

    shell.press_key(way_out)

    assert shell.stage.window is None


@pytest.mark.parametrize("keys", [(), ("down",)], ids=["home", "a country"])
def test_the_overview_offers_to_add(
    shell: Shell, keys: tuple[str, ...]
) -> None:
    for key in keys:
        shell.press_key(key)
        wait(shell, 3)

    assert "+ Add" in screen(shell).split("\n")[-1]


def test_choosing_a_country_shows_its_torrents(shell: Shell) -> None:
    shell.press_key("down")
    wait(shell, 3)
    said = screen(shell)
    assert "1 peer, 1 torrent" in said
    assert "example-4.iso" in said

    shell.press_key("escape")
    wait(shell, 1)
    assert "Needs you" in screen(shell)


def test_every_country_can_be_reached(shell: Shell) -> None:
    seen = set()
    for _ in TRAFFIC:
        shell.press_key("down")
        wait(shell, 1)
        seen.add(screen(shell).split("\n")[3][-28:].strip())

    assert seen == {"United States", "France", "Netherlands", "Japan"}


@pytest.mark.parametrize(
    ("code", "said"), [("RE", "Réunion"), ("GP", "Guadeloupe"), ("EU", "EU")]
)
def test_a_place_the_map_does_not_draw_can_be_chosen(
    code: str, said: str
) -> None:
    client = library_client()
    client.peers_by_hash = {
        f"{4:040x}": [{"country_code": code, "up_speed": 9000, "dl_speed": 0}]
    }
    shell = shell_on(client)

    shell.press_key("down")
    wait(shell, 1)

    assert said in screen(shell).split("\n")[3]
    assert "1 country" in screen(shell)
    assert "1 peer," in screen(shell)


def test_a_country_that_arrives_joins_the_list_under_the_cursor() -> None:
    client = library_client()
    shell = shell_on(client)
    shell.press_key("down")
    client.peers_by_hash[f"{4:040x}"].append(
        {"country_code": "de", "up_speed": 9_000_000, "dl_speed": 0}
    )
    read_again(shell)
    wait(shell, 2)

    said = screen(shell)
    assert said.index("United States") < said.index("Germany")

    shell.press_key("up")
    wait(shell, 1)
    assert "Germany" in screen(shell).split("\n")[3]


def test_the_cursor_survives_the_end_of_what_it_was_on() -> None:
    client = library_client()
    shell = shell_on(client)
    shell.press_key("shift+tab")
    client.torrents, client.free_space = [torrent(9)], -1
    read_again(shell)
    shell.advance(shell.stage.now + 0.05)

    shell.press_key("enter")
    assert "Statistics" in screen(shell)

    shell.press_key("enter")
    shell.press_key("tab")
    assert "Needs you" in screen(shell)


def test_a_section_opens_what_it_is_about(shell: Shell) -> None:
    for _ in range(3):
        shell.press_key("tab")
    shell.press_key("enter")

    assert "Statistics" in screen(shell)


# -- themes ------------------------------------------------------------------


def test_a_theme_is_tried_then_kept_or_given_back() -> None:
    kept: list[str] = []
    shell = shell_on(
        library_client(),
        theme="Dusk",
        keep_theme=lambda name: kept.append(name) is None,
    )

    shell.press_key("t")
    shell.press_key("down")
    tried = shell.stage.palette.name
    assert tried != "Dusk"
    shell.press_key("escape")
    assert shell.stage.palette.name == "Dusk"
    assert kept == []

    shell.press_key("t")
    shell.press_key("down")
    shell.press_key("enter")
    assert shell.stage.palette.name == tried
    assert kept == [tried]


def test_a_theme_that_cannot_be_kept_is_said_for_a_moment() -> None:
    shell = shell_on(library_client(), keep_theme=lambda name: False)

    for key in ("t", "down", "enter"):
        shell.press_key(key)

    assert "could not be saved" in screen(shell)
    wait(shell, 7)
    assert "could not be saved" not in screen(shell)


def test_a_theme_that_no_longer_exists_is_no_obstacle() -> None:
    shell = shell_on(library_client(), theme="Gone")

    assert shell.stage.palette.name in PALETTES


# -- the pointer -------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "reached"),
    [
        ("Trackers", lambda shell: shell.page.title == "Trackers"),
        ("Theme", lambda shell: shell.stage.window is not None),
        ("Library", lambda shell: shell.stage.window is not None),
        ("Quit", lambda shell: shell.finished),
    ],
)
def test_what_is_written_can_be_clicked(
    shell: Shell, text: str, reached: Callable[[Shell], bool]
) -> None:
    screen(shell)

    _click(shell, text)

    assert reached(shell)


def test_a_window_keeps_the_click_from_the_page(shell: Shell) -> None:
    shell.press_key("i")
    wait(shell, 1)
    _click(shell, "Trackers")
    assert shell.page.title == "Overview"

    _click(shell, "Done")
    assert shell.stage.window is None


def test_the_globe_turns_under_the_pointer(shell: Shell) -> None:
    before = screen(shell)
    shell.press(60, 18)
    shell.drag(75, 18)
    shell.release(75, 18)

    assert screen(shell) != before
    assert "Needs you" in screen(shell)


def test_a_globe_let_go_from_another_tab_goes_back_to_the_traffic(
    shell: Shell,
) -> None:
    shell.press(60, 18)
    shell.drag(75, 18)
    shell.press_key("2")
    shell.release(75, 18)
    shell.press_key("1")
    assert "esc" in _announced(shell)

    wait(shell, 8)

    assert "esc" not in _announced(shell)


def test_the_country_in_the_middle_can_be_clicked(shell: Shell) -> None:
    shell.press_key("down")
    wait(shell, 8)
    chosen = screen(shell).split("\n")[3][-28:].strip()
    shell.press_key("escape")

    shell.press(60, 18)
    shell.release(60, 18)
    wait(shell, 1)

    assert screen(shell).split("\n")[3][-28:].strip() == chosen


# -- what needs someone ------------------------------------------------------


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({"torrents": [torrent(1)]}, []),
        ({"torrents": [torrent(1, state="error")]}, [Severity.ERROR]),
        ({"torrents": [torrent(1, state="missingFiles")]}, [Severity.ERROR]),
        ({"torrents": [torrent(1, state="stalledDL")]}, [Severity.WARNING]),
        (
            {"torrents": [torrent(1)], "connection_status": "firewalled"},
            [Severity.WARNING],
        ),
        (
            {"torrents": [torrent(1)], "connection_status": "disconnected"},
            [Severity.ERROR],
        ),
        (
            {
                "torrents": [
                    torrent(1, state="stalledDL"),
                    torrent(2, state="error"),
                ]
            },
            [Severity.ERROR, Severity.WARNING],
        ),
    ],
)
def test_only_what_is_wrong_needs_someone(
    settings: dict[str, object], expected: list[Severity]
) -> None:
    controller = shell_on(library_client(**settings)).stage.controller

    data = read_overview(controller.state, controller.library)

    assert [one.severity for one in data.attention] == expected


_WORKING: dict[str, object] = {"status": 2}
_REFUSED: dict[str, object] = {"status": 4, "msg": "Unregistered torrent"}
_FAILING: dict[str, object] = {"status": 4, "msg": "Connection timed out"}
_SILENT = {**_FAILING, "url": "https://silent.example/announce"}


def _asked_about_trackers(
    *answers: dict[str, object], states: tuple[str, ...] = (), **settings: Any
) -> Shell:
    """A shell whose trackers have been read, one torrent per answer, all
    on one tracker unless the answer names another."""
    torrents = [
        torrent(k, state=states[k] if states else "uploading")
        for k in range(len(answers))
    ]
    trackers = {
        item["hash"]: [
            {"url": "https://tracker.example/announce", "msg": "", **answer}
        ]
        for item, answer in zip(torrents, answers, strict=True)
    }
    shell = shell_on(
        library_client(torrents=torrents, trackers_by_hash=trackers, **settings)
    )
    controller = shell.stage.controller
    controller.apply_trackers(controller.collect_trackers())
    wait(shell, 1)
    return shell


def _needs(shell: Shell) -> list[tuple[str, str]]:
    controller = shell.stage.controller
    data = read_overview(controller.state, controller.library)
    return [(one.title, one.detail) for one in data.attention]


@pytest.mark.parametrize(
    ("answers", "settings", "needs"),
    [
        ((_WORKING, _WORKING), {}, []),
        # Before qBittorrent 5.2 a refusal and no answer look alike.
        (
            (_FAILING, _FAILING),
            {},
            [("tracker.example", "fails on 2 torrents")],
        ),
        (
            (_FAILING, _FAILING),
            {"api_version": "2.14.1"},
            [("tracker.example", "no answer, 2 torrents")],
        ),
        (
            (_FAILING, _SILENT),
            {},
            [("2 trackers failing", "their announces fail")],
        ),
        # One torrent left unread: it may have had a reply, and nothing is
        # said of the tracker.
        (
            (_FAILING, _FAILING),
            {"tracker_error_hashes": {f"{1:040x}"}},
            [("1 seed failing", "its announces fail")],
        ),
        # The tracker answers for another torrent.
        (
            (_FAILING, _FAILING, _WORKING),
            {},
            [("2 seeds failing", "their announces fail")],
        ),
        (
            (_REFUSED, _WORKING),
            {},
            [("1 unregistered", "no tracker knows it")],
        ),
        (
            (_REFUSED, _REFUSED, _WORKING),
            {},
            [("2 unregistered", "no tracker knows them")],
        ),
        (
            (_REFUSED, _WORKING),
            {"tracker_error_hashes": {f"{1:040x}"}},
            [("1+ unregistered", "no tracker knows them")],
        ),
        (
            (_FAILING,),
            {"connection_status": "disconnected"},
            [("qBittorrent is offline", "it reaches no peer")],
        ),
        (
            (_FAILING, _FAILING),
            {
                "connection_status": "disconnected",
                "tracker_error_hashes": {f"{1:040x}"},
            },
            [("qBittorrent is offline", "it reaches no peer")],
        ),
        # An address without a host: no tracker is named, the seed is.
        (
            ({**_FAILING, "url": "tracker.example/announce"},),
            {},
            [("1 seed failing", "its announces fail")],
        ),
    ],
)
def test_needs_you_says_what_the_trackers_say_and_no_more(
    answers: tuple[dict[str, object], ...],
    settings: dict[str, Any],
    needs: list[tuple[str, str]],
) -> None:
    shell = _asked_about_trackers(*answers, **settings)

    assert _needs(shell) == needs
    for title, _ in needs:
        assert title in screen(shell)


def test_needs_you_says_what_removing_the_unregistered_would_free() -> None:
    torrents = [
        torrent(
            1, size=2 * 2**30, completed=2 * 2**30, content_path="/data/gone"
        ),
        torrent(2, content_path="/data/kept"),
    ]
    trackers = {
        item["hash"]: [
            {"url": "https://tracker.example/announce", "msg": "", **answer}
        ]
        for item, answer in zip(torrents, (_REFUSED, _WORKING), strict=True)
    }
    client = library_client(torrents=torrents, trackers_by_hash=trackers)
    shell = shell_on(client)
    controller = shell.stage.controller
    controller.apply_trackers(controller.collect_trackers())
    wait(shell, 1)

    said = screen(shell)
    listed = len(client.calls)
    wait(shell, 1)

    assert "2.0 GiB to free" in said
    # Asked once, not at each frame.
    assert [call for call in client.calls[listed:] if "files" in call[0]] == []


@pytest.mark.parametrize(
    ("state", "needs"),
    [
        ("stoppedUP", []),
        ("error", ["1 torrent failed"]),
        ("stalledDL", ["1 unregistered"]),
        ("newInTheNextVersion", ["1 torrent unknown"]),
    ],
)
def test_a_torrent_is_counted_once_by_what_matters_most(
    state: str, needs: list[str]
) -> None:
    shell = _asked_about_trackers(_REFUSED, _WORKING, states=(state, "moving"))

    assert [title for title, _ in _needs(shell)] == needs


def test_a_torrent_removed_since_is_no_longer_unregistered() -> None:
    shell = _asked_about_trackers(_REFUSED, _WORKING)
    client = shell.stage.controller._client
    assert client is not None
    del client.torrents[0]

    read_again(shell)
    wait(shell, 1)

    assert _needs(shell) == []
    assert "unregistered" not in screen(shell)


def test_needs_you_stops_at_the_room_it_has() -> None:
    shell = _asked_about_trackers(
        _REFUSED,
        _SILENT,
        _SILENT,
        states=("uploading", "stalledDL", "error"),
        connection_status="firewalled",
    )

    assert [title for title, _ in _needs(shell)] == [
        "1 torrent failed",
        "silent.example",
        "1 download stalled",
        "1 unregistered",
    ]
    assert "Arriving" in screen(shell)


def _warned(*, state: str) -> Shell:
    """Two downloads on their way and what needs someone: a fourth warning
    when the last torrent's `state` is "error"."""
    torrents = [
        torrent(1, state="downloading", progress=0.9, dlspeed=1_000_000),
        torrent(2, state="downloading", progress=0.5, dlspeed=1_000_000),
        torrent(3, state="stalledDL"),
        torrent(4, state=state),
        torrent(5),
    ]
    answers = [_WORKING, _WORKING, _SILENT, _WORKING, _REFUSED]
    trackers = {
        item["hash"]: [
            {"url": "https://tracker.example/announce", "msg": "", **answer}
        ]
        for item, answer in zip(torrents, answers, strict=True)
    }
    shell = shell_on(
        library_client(torrents=torrents, trackers_by_hash=trackers)
    )
    controller = shell.stage.controller
    controller.apply_trackers(controller.collect_trackers())
    wait(shell, 3)
    return shell


def _line_of(lines: list[str], text: str) -> int:
    return next(k for k, line in enumerate(lines) if text in line)


@pytest.mark.parametrize("size", [(120, 36), (160, 45)])
def test_four_warnings_leave_a_line_before_the_next_section(
    size: tuple[int, int],
) -> None:
    shell = _warned(state="error")
    assert len(_needs(shell)) == 4

    lines = screen(shell, *size).split("\n")

    column = lines[_line_of(lines, "Arriving")].index("Arriving")
    for title in ("Arriving", "Library"):
        assert not lines[_line_of(lines, title) - 1][column:].strip()

    arrival = _line_of(lines, "example-2.iso")
    shell.press(column, arrival)
    wait(shell, 3)

    assert shell.page.title == "Torrents"
    assert "▎" in next(
        line
        for line in screen(shell, *size).split("\n")
        if "example-2.iso" in line
    )


def test_a_fourth_warning_leaves_the_cursor_on_what_it_was_on() -> None:
    shell = _warned(state="uploading")
    for key in ("tab", "tab", "down"):
        shell.press_key(key)
        wait(shell, 1)

    def under_cursor() -> str:
        said = screen(shell).split("\n")
        return next(line for line in said if "▎" in line)

    assert "example-2.iso" in under_cursor()
    client = shell.stage.controller._client
    assert client is not None
    client.torrents[3]["state"] = "error"
    read_again(shell)
    wait(shell, 3)

    assert len(_needs(shell)) == 4
    assert "example-2.iso" in under_cursor()


@pytest.mark.parametrize(
    ("seeds", "alone"),
    [
        ([0], "nobody seeds it"),
        ([0, 0], "nobody seeds them"),
        ([0, 4], "nobody seeds 1 of them"),
        ([4], "seeds do not answer"),
        ([None], "nothing arrives"),
    ],
)
def test_nobody_seeds_is_said_only_when_it_is_known(
    seeds: list[int | None], alone: str
) -> None:
    client = library_client(
        torrents=[
            torrent(
                k,
                state="stalledDL",
                availability=0.7,
                num_leechs=2,
                num_seeds=count,
                num_complete=-1 if count is None else count,
            )
            for k, count in enumerate(seeds)
        ]
    )

    assert alone in screen(shell_on(client))


def test_the_ratio_counts_every_day_and_the_figures_today() -> None:
    controller = shell_on(library_client()).stage.controller

    data = read_overview(controller.state, controller.library)

    assert data.ratio == 3
    # Nothing is recorded for today: unknown, not the total.
    assert data.sent_bytes is data.received_bytes is None


def test_an_empty_library_is_not_one_nobody_read() -> None:
    def said(**fields: bool) -> str:
        shell = shell_on(library_client(torrents=[]), **fields)
        shell.press_key("i")
        wait(shell, 1)
        return screen(shell)

    assert "Nothing read" in said(read=False)
    assert "Nothing read" not in said()


def test_an_instance_nobody_can_reach_is_not_shown_as_healthy() -> None:
    def colour(status: str) -> object:
        shell = shell_on(library_client(connection_status=status))
        row = shell.draw(120, 36).rows[0]
        return next(cell.ink for cell in row if cell.glyph == "●")

    assert colour("connected") != colour("firewalled")


def test_a_free_space_the_server_does_not_know_is_not_shown() -> None:
    assert "Main disk" in screen(shell_on(library_client()))
    assert "Main disk" not in screen(shell_on(library_client(free_space=-1)))


# -- what arrives and what is sent --------------------------------------------

_BOTH_SIZES = pytest.mark.parametrize("size", [(120, 36), (80, 24)])


def _sending(*rates: int, arriving: int = 0) -> Shell:
    """A torrent sending at each of `rates`, then downloads on their way."""
    sent = [
        torrent(number, state="uploading", upspeed=rate)
        for number, rate in enumerate(rates, start=1)
    ]
    coming = [
        torrent(number, state="downloading", progress=0.5, dlspeed=10**6)
        for number in range(11, 11 + arriving)
    ]
    return shell_on(library_client(torrents=[*sent, *coming]))


def _side(shell: Shell, size: tuple[int, int]) -> tuple[str, list[str]]:
    """The title lit of the two, and the torrents listed under them."""
    frame = shell.draw(*size)
    lines = frame.text().split("\n")
    row = _line_of(lines, "Arriving  Sending")
    column = lines[row].index("Arriving")
    lit = [
        name
        for name, start in (("Arriving", column), ("Sending", column + 10))
        if frame.rows[row][start].bold
    ]
    under = "\n".join(line[column:] for line in lines[row + 1 : row + 6])
    return " ".join(lit), re.findall(r"example-\d+", under)


def _to_the_sides(shell: Shell, size: tuple[int, int]) -> str:
    """Put the cursor on what moves. Returns the footer."""
    screen(shell, *size)
    while "example-" not in _under_cursor(shell, size):
        shell.press_key("tab")
    return screen(shell, *size).split("\n")[-1]


def _under_cursor(shell: Shell, size: tuple[int, int]) -> str:
    said = screen(shell, *size).split("\n")
    return next((line for line in said if "▎" in line), "")


@_BOTH_SIZES
def test_what_is_sent_shows_by_itself_when_nothing_arrives(
    size: tuple[int, int],
) -> None:
    mib = 2**20

    quiet = _side(_sending(mib, 6 * mib, 3 * mib), size)
    busy = _side(_sending(mib, 6 * mib, arriving=1), size)

    assert quiet == ("Sending", ["example-2", "example-3"])
    assert busy == ("Arriving", ["example-11"])
    assert _side(_sending(), size) == ("Arriving", [])


@_BOTH_SIZES
def test_a_torrent_sent_says_its_rate_and_its_part_of_them_all(
    size: tuple[int, int],
) -> None:
    said = screen(_sending(2**20, 2 * 2**20, 5 * 2**20), *size)

    lines = said.split("\n")
    first = _line_of(lines, "example-3")
    assert re.search(r"example-3\.iso .*5\.0 M", lines[first])
    # Beside the name in a small window, under it otherwise.
    (bar,) = re.findall(r"[━╾─]+", lines[first + (size[0] == 120)])
    half = 2 * bar.count("━") + bar.count("╾")
    assert half == round(5 / 8 * 2 * len(bar))


@_BOTH_SIZES
def test_the_arrows_switch_the_side_under_the_cursor(
    size: tuple[int, int],
) -> None:
    shell = _sending(2**20, 2**21, arriving=1)
    assert "←→ Switch" not in screen(shell, *size)

    assert "←→ Switch" in _to_the_sides(shell, size)
    shell.press_key("right")

    assert _side(shell, size) == ("Sending", ["example-2", "example-1"])
    shell.press_key("down")
    assert "example-1.iso" in _under_cursor(shell, size)

    shell.press_key("left")

    # A single line there: the cursor is on it, not in the next section.
    assert _side(shell, size) == ("Arriving", ["example-11"])
    assert "example-11.iso" in _under_cursor(shell, size)


def test_the_arrows_turn_the_globe_from_every_other_section(
    shell: Shell,
) -> None:
    before = _side(shell, (120, 36))

    shell.press_key("tab")
    assert "stalled" in _under_cursor(shell, (120, 36))
    shell.press_key("right")

    assert _side(shell, (120, 36)) == before
    assert "←→ Turn" in screen(shell).split("\n")[-1]


@_BOTH_SIZES
def test_a_click_on_a_title_shows_its_side(size: tuple[int, int]) -> None:
    shell = _sending(2**20, arriving=1)
    lines = screen(shell, *size).split("\n")
    row = _line_of(lines, "Arriving  Sending")
    column = lines[row].index("Arriving")

    shell.press(column + 10, row)
    assert _side(shell, size)[0] == "Sending"

    shell.press(column + 7, row)
    assert _side(shell, size)[0] == "Arriving"


@_BOTH_SIZES
def test_a_side_with_nothing_leaves_the_way_back(size: tuple[int, int]) -> None:
    shell = _sending(2**20)
    _to_the_sides(shell, size)

    shell.press_key("left")

    assert _side(shell, size) == ("Arriving", [])
    assert "nothing" in _under_cursor(shell, size)

    shell.press_key("right")

    assert "example-1.iso" in _under_cursor(shell, size)

    shell.press_key("left")
    shell.press_key("enter")

    assert shell.page.title == "Torrents"


def test_the_side_asked_for_stays_when_a_download_starts() -> None:
    shell = _sending(2**20)
    _to_the_sides(shell, (120, 36))
    shell.press_key("right")
    client = shell.stage.controller._client
    assert client is not None

    client.torrents.append(torrent(11, state="downloading", dlspeed=10**6))
    read_again(shell)
    wait(shell, 1)

    assert _side(shell, (120, 36)) == ("Sending", ["example-1"])


# -- when qBittorrent does not answer ----------------------------------------


def test_a_lost_instance_is_said_and_the_last_page_stays(
    shell: Shell, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = shell.stage.controller._client
    assert client is not None

    def fail(*args: object, **kwargs: object) -> None:
        raise ConnectionError("refused")

    monkeypatch.setattr(client, "sync_maindata", fail)
    shell.stage.controller.refresh()
    wait(shell, 1)
    lost = screen(shell)
    assert "×" in lost.split("\n")[0]
    assert "example-1.iso" in lost

    monkeypatch.undo()
    shell.stage.controller.refresh()
    wait(shell, 1)
    assert "×" not in screen(shell).split("\n")[0]


def _inks(shell: Shell, row: int) -> list[object]:
    frame = shell.draw(120, 36)
    return [cell.ink for cell in frame.rows[row] if cell.glyph != " "]


@pytest.mark.parametrize(
    "keys",
    [
        ("i",),
        ("*",),
        ("?",),
        ("2", "f"),
        ("4", "?"),
        ("+",),
        (",",),
        ("2", "enter", ","),
        ("3", ","),
        ("4", ","),
        ("5", ","),
        ("down", "enter"),
    ],
    ids=" ".join,
)
def test_a_window_dims_the_top_bar_with_the_page(
    shell: Shell, keys: tuple[str, ...]
) -> None:
    *way, opening = keys
    for key in way:
        shell.press_key(key)
    wait(shell, 1)
    lit = [_inks(shell, row) for row in (0, 1)]

    shell.press_key(opening)
    wait(shell, 1)

    assert shell.stage.window is not None
    for row, before in zip((0, 1), lit, strict=True):
        dimmed = _inks(shell, row)
        assert len(dimmed) == len(before)
        assert all(a != b for a, b in zip(dimmed, before, strict=True))


def test_a_lost_instance_stays_lit_above_a_window(
    shell: Shell, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise ConnectionError("refused")

    client = shell.stage.controller._client
    monkeypatch.setattr(client, "sync_maindata", fail)
    shell.stage.controller.refresh()
    wait(shell, 1)
    lit = _inks(shell, 0)

    shell.press_key("?")
    wait(shell, 1)
    window = shell.stage.window
    assert window is not None
    # The veil alone: what fades near a tall window is another rule.
    window.shades = False

    # The corner turned red: it is what says the instance is gone.
    assert _inks(shell, 0) == lit


def test_nothing_is_said_before_the_first_answer() -> None:
    said = screen(shell_on(library_client(), read=False))

    assert "Needs you" not in said
    assert "country" not in said


def test_a_library_without_peers_says_so() -> None:
    client = library_client()
    client.peers_by_hash.clear()

    assert "No peer connected" in screen(shell_on(client))


def test_peers_without_a_country_are_explained() -> None:
    client = library_client()
    client.peers_by_hash = {
        f"{4:040x}": [{"country_code": "", "up_speed": 5, "dl_speed": 0}]
    }

    said = screen(shell_on(client))
    assert "1 peer" in said
    assert "no known country" in said


# -- rest --------------------------------------------------------------------


def test_without_animation_two_images_are_the_same() -> None:
    shell = shell_on(library_client(), calm=True)
    before = _colours(shell.draw(120, 36))

    wait(shell, 5)

    assert _colours(shell.draw(120, 36)) == before
    assert shell.pace() >= 1


def test_a_reading_changes_only_what_it_brings() -> None:
    def right_column() -> list[str]:
        return [line[92:] for line in screen(shell).split("\n")[2:34]]

    client = library_client()
    shell = shell_on(client)
    before = right_column()

    read_again(shell)
    wait(shell, 1)
    assert right_column() == before

    client.torrents = client.torrents[:-1]
    read_again(shell)
    wait(shell, 1)
    changed = [
        line
        for line, was in zip(right_column(), before, strict=True)
        if line != was
    ]
    assert len(changed) == 1 and "1 of 4" in changed[0]


def test_a_page_at_rest_is_given_all_the_time_that_went_by(
    shell: Shell, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[float] = []
    monkeypatch.setattr(shell.page, "advance", given.append)

    shell.advance(shell.stage.now + STILL)
    shell.advance(shell.stage.now + 3600)

    assert given[0] == pytest.approx(STILL)
    assert given[1] < 5


def test_a_rate_no_longer_measured_is_not_shown_as_the_current_one(
    shell: Shell,
) -> None:
    controller = shell.stage.controller

    def second(rate: int | None) -> str:
        tick = controller.open_rate_slot()
        if rate is not None:
            controller.settle_rate_sample(tick, TransferRates(0, rate))
        return "\n".join(line[:26] for line in screen(shell).split("\n"))

    assert "7.0 MiB/s" in second(7 * 1024**2)
    assert "7.0 MiB/s" in second(None)
    for _ in range(6):
        said = second(None)
    assert "7.0 MiB/s" not in said
    assert "unknown" in said


# -- the help ----------------------------------------------------------------

#: Every line the help may list, in its order and with its blank lines: a
#: list per tab, as the tabs are numbered. A list shows what acts today.
_TAB_ORDERS = (
    (
        ("Choose a Country", "↑ ↓"),
        ("Turn the Globe", "← →"),
        ("Next Section", "tab"),
        ("Previous Section", "shift tab"),
        ("Open", "enter"),
        ("Back to the Traffic", "esc"),
        None,
        ("Arriving or Sending", "← →"),
        ("Alternative Limits", "space"),
    ),
    (
        ("Move", "↑ ↓"),
        ("Sort by Column", "← →"),
        ("Next View", "tab"),
        ("Previous View", "shift tab"),
        ("Details", "enter"),
        ("Clear", "esc"),
        None,
        ("Filters", "f"),
        ("Sort", "s"),
        ("Copy Hash", "h"),
        ("Read Again", "r"),
        None,
        ("Select", "space"),
        ("Select All Shown", "ctrl a"),
        ("Deselect", "ctrl d"),
        ("Actions", "a"),
    ),
    (
        ("Move", "↑ ↓"),
        ("Sort by Column", "← →"),
        ("Next View", "tab"),
        ("Previous View", "shift tab"),
        ("Show Torrents", "enter"),
        ("All Trackers", "esc"),
        None,
        ("Actions", "a"),
        ("Suggested Action", "r"),
    ),
    (
        ("Move", "↑ ↓ ← →"),
        ("Next Folder", "tab"),
        ("Previous Folder", "shift tab"),
        ("Open Folder, Torrent", "enter"),
        ("Whole Disk", "esc"),
        None,
        ("Filters", "f"),
        ("Select", "space"),
        ("Select Lit", "ctrl a"),
        ("Actions", "a"),
    ),
    (
        ("Move", "↑ ↓"),
        ("Day Before, After", "← →"),
        ("Next View", "tab"),
        ("Previous View", "shift tab"),
        ("Show in Torrents", "enter"),
        ("Today", "esc"),
        None,
        ("Undo This Change", "u"),
    ),
)
_EVERYWHERE_ORDER = (
    ("Switch Tabs", "1 to 5"),
    ("Tab Before, After", "shift ← →"),
    ("Instances", "o"),
    None,
    ("Search", "/"),
    ("Add Torrents", "+"),
    ("Undo", "u"),
    ("Reset This Page", "ctrl r"),
    None,
    ("Statistics", "i"),
    ("Settings", ","),
    ("Theme", "t"),
    ("Star on GitHub", "*"),
    ("Report a Bug", "!"),
    ("Help", "?"),
    ("Quit", "q"),
)
#: The keys every tab lists first, in this order.
_FIRST_KEYS = ("↑ ↓", "← →", "tab", "shift tab", "enter", "esc")
#: What the help writes, as the keys it stands for.
_HELP_KEYS = {
    "↑ ↓": ("up", "down"),
    "← →": ("left", "right"),
    "↑ ↓ ← →": ("up", "down", "left", "right"),
    "shift tab": ("shift+tab",),
    "shift ← →": ("shift+left", "shift+right"),
    "esc": ("escape",),
    "ctrl a": ("ctrl+a",),
    "ctrl d": ("ctrl+d",),
    "ctrl r": ("ctrl+r",),
    "1 to 5": tuple("12345"),
    # `f1` is a second name of the help key.
    "?": ("?", "f1"),
}
#: Left out of the help on purpose: they page through a list and go to its
#: ends, as on any list.
_UNLISTED = frozenset({"pageup", "pagedown", "home", "end"})
_KEYBOARD = (
    *string.ascii_lowercase,
    *"0123456789/+*!?,.-=",
    *("space", "enter", "escape", "tab", "shift+tab", "backspace", "delete"),
    *("up", "down", "left", "right", "shift+left", "shift+right"),
    *("shift+up", "shift+down", "ctrl+a", "ctrl+d", "ctrl+r", "f1"),
    *sorted(_UNLISTED),
)
#: What may have to be pressed first for a key to have something to do.
_BEFORE = (
    "",
    "down",
    "tab",
    "down space",
    "down enter z z",
    # On the map of Space, a block with another above it, then below it.
    "right right",
    "right right up",
    # The change of the history, the only line that can be undone.
    "down down down",
    # A switch of Space on: what is lit can then be selected.
    "f down space enter",
)


def _fed(tab: int, before: str = "") -> Shell:
    """A still shell with something on every tab, the trackers read, on
    `tab`, then `before` pressed."""
    client = library_client()
    # Unequal sizes: the map of Space then has blocks above one another.
    for one, size in zip(client.torrents, (8, 4, 2, 1, 1), strict=True):
        one["size"] = size * 10**9
    # A seed nobody asked for in years: what a switch of Space lights.
    client.torrents[4]["last_activity"] = 1
    client.trackers_by_hash = {
        one["hash"]: [
            (
                {
                    "url": "https://tracker.example/announce",
                    "msg": "",
                    **_WORKING,
                }
                if number
                else {"msg": "", **_SILENT}
            )
        ]
        for number, one in enumerate(client.torrents)
    }
    shell = shell_on(client, calm=True)
    controller = shell.stage.controller
    controller.apply_trackers(controller.collect_trackers())
    controller.apply_space(controller.collect_space())
    controller.state.history = Reading(_events())
    controller.state.changes = Reading((_moved(5),))
    controller.state.history_recording = True
    for key in (str(tab), *before.split()):
        shell.press_key(key)
        wait(shell, 1)
        # Seen before the next key: the map is laid out as it is drawn.
        shell.draw(120, 36)
    return shell


def _ways(tab: int) -> list[str]:
    """The preparations that stay on `tab` with no window over it: the
    others show what a key does somewhere else."""
    return [
        before
        for before in _BEFORE
        if (shell := _fed(tab, before)).current == tab - 1
        and shell.stage.window is None
    ]


def _acts(shell: Shell, key: str) -> bool:
    before = _colours(shell.draw(120, 36))
    shell.press_key(key)
    return shell.finished or _colours(shell.draw(120, 36)) != before


def _lines(shell: Shell, tab: int) -> list[tuple[str, str]]:
    keys = (*shell.pages[tab - 1].keys, *EVERYWHERE)
    return [entry for entry in keys if entry]


@pytest.mark.parametrize("tab", [1, 2, 3, 4, 5])
def test_the_help_keeps_a_blank_between_a_line_and_its_key(
    shell: Shell, tab: int
) -> None:
    for key in (str(tab), "?"):
        shell.press_key(key)
    wait(shell, 1)

    said = screen(shell)

    for does, key in _lines(shell, tab):
        assert re.search(f"{re.escape(does)} +{re.escape(key)}", said), does


def test_every_tab_lists_the_same_keys_first(shell: Shell) -> None:
    for page in shell.pages:
        keys = [entry[1] if entry else "" for entry in page.keys]
        # A map moves both ways at once, told in one line.
        if keys[0] == "↑ ↓ ← →":
            keys[:1] = _FIRST_KEYS[:2]
        assert tuple(keys[:6]) == _FIRST_KEYS, page.title
        # A blank line, then what the tab does, when there is more.
        assert keys[6:7] in ([], [""]), page.title


def _as_listed(
    order: tuple[tuple[str, str] | None, ...],
    listed: set[tuple[str, str] | None],
) -> list[tuple[str, str] | None]:
    """`order` cut down to the lines of `listed`, with one blank line between
    the groups that are left."""
    shown: list[tuple[str, str] | None] = []
    for line in order:
        if line in listed if line else bool(shown and shown[-1]):
            shown.append(line)
    if shown and not shown[-1]:
        shown.pop()
    return shown


def test_every_list_of_the_help_follows_the_whole_order(shell: Shell) -> None:
    lists = [*(page.keys for page in shell.pages), EVERYWHERE]
    orders = (*_TAB_ORDERS, _EVERYWHERE_ORDER)

    for number, (keys, order) in enumerate(zip(lists, orders, strict=True)):
        assert list(keys) == _as_listed(order, set(keys)), number + 1


@pytest.mark.parametrize("tab", [1, 2, 3, 4, 5])
def test_every_line_of_the_help_does_something(tab: int) -> None:
    shell = _fed(tab)
    ways = _ways(tab)
    for line in _lines(shell, tab):
        does, said = line
        # A digit and the arrows between tabs act from another one.
        everywhere = line in EVERYWHERE
        for key in _HELP_KEYS.get(said, (said,)):
            assert any(
                _acts(_fed(tab, before), key)
                for before in (*ways, *(("shift+right",) * everywhere))
            ), (does, key)


@pytest.mark.parametrize("tab", [1, 2, 3, 4, 5])
def test_every_key_that_acts_is_listed_in_the_help(tab: int) -> None:
    listed = {
        key
        for _, said in _lines(_fed(tab), tab)
        for key in _HELP_KEYS.get(said, (said,))
    }
    unlisted: set[str] = set()
    for before in _ways(tab):
        shell = _fed(tab, before)
        for key in _KEYBOARD:
            if key not in listed and _acts(shell, key):
                unlisted.add(key)
                shell = _fed(tab, before)

    # The lists of Torrents, Trackers and History can be paged.
    assert unlisted - _UNLISTED == set()
    if tab in (2, 3, 5):
        assert unlisted == _UNLISTED


def _as_opened(tab: int, now: float) -> list[tuple[object, ...]]:
    """What `tab` shows at `now` to someone who has pressed nothing on it."""
    opened = _fed(tab)
    wait(opened, now - opened.stage.now)
    return _colours(opened.draw(120, 36))


@pytest.mark.parametrize(
    "moved",
    [
        "1 down",
        "1 tab",
        "2 right tab down space enter",
        "2 / e",
        "2 down space",
        "3 down",
        "3 right down",
        "3 tab",
        "4 right",
        "4 tab down",
        "4 down space",
        "5 down down down",
        "5 tab down",
        "5 left",
    ],
)
def test_ctrl_r_gives_a_tab_back_as_it_opens(moved: str) -> None:
    tab, *keys = moved.split()
    shell = _fed(int(tab))
    for key in keys:
        shell.press_key(key)
        wait(shell, 1)
    # What a key said is gone by then.
    wait(shell, 8)
    # Colours too: a cursor moves the light of a line, not always its words.
    assert _colours(shell.draw(120, 36)) != _as_opened(
        int(tab), shell.stage.now
    )

    shell.press_key("ctrl+r")
    wait(shell, 8)

    assert _colours(shell.draw(120, 36)) == _as_opened(
        int(tab), shell.stage.now
    )


@pytest.mark.parametrize("tab", [1, 2, 3, 4, 5])
@pytest.mark.parametrize("read", [False, True])
def test_ctrl_r_breaks_nothing_with_nothing_to_show(
    tab: int, read: bool
) -> None:
    shell = shell_on(library_client(torrents=[]), read=read, calm=True)

    for key in (str(tab), "ctrl+r"):
        shell.press_key(key)
        wait(shell, 1)

    assert shell.current == tab - 1
    # Marked as a notice: nothing was done to the instance.
    said = screen(shell).split("\n")[-3]
    assert said.strip().startswith("! ")
    assert "back to how it opens" in said


def test_ctrl_r_under_a_window_leaves_the_page_alone() -> None:
    shell = _fed(2, "down space")
    selected = screen(shell)

    for key in ("?", "ctrl+r", "escape"):
        shell.press_key(key)

    assert screen(shell) == selected


# -- the star ----------------------------------------------------------------


def _star(shell: Shell, *, local: bool, opens: bool = True) -> list[str]:
    opened: list[str] = []

    def browse(address: str) -> bool:
        opened.append(address)
        return opens

    window = StarWindow(shell.stage, local=local, browse=browse)
    shell.stage.show(window)
    shell.press_key("enter")
    wait(shell, 1)
    return opened


def test_the_star_opens_the_repository(shell: Shell) -> None:
    assert _star(shell, local=True) == ["https://github.com/LECOQQ/qbit-ops"]
    assert shell.stage.window is None


def test_a_browser_that_does_not_open_is_said(shell: Shell) -> None:
    _star(shell, local=True, opens=False)

    assert "copy the address" in screen(shell)


def test_no_browser_opens_on_a_distant_machine(shell: Shell) -> None:
    assert _star(shell, local=False) == []
    assert "copy the address" in screen(shell)


@pytest.mark.parametrize(
    ("environ", "platform", "expected"),
    [
        ({"SSH_CONNECTION": "1"}, "darwin", False),
        ({}, "darwin", True),
        ({}, "linux", False),
        ({"DISPLAY": ":0"}, "linux", True),
    ],
)
def test_where_a_browser_would_show(
    environ: dict[str, str], platform: str, expected: bool
) -> None:
    assert has_browser(environ, platform) is expected


# -- a bug -------------------------------------------------------------------


@pytest.mark.parametrize("before", ["1", "2", "3", "4", "5", "?", "3 ?"])
def test_the_bug_key_opens_its_window_and_closes_it(
    shell: Shell, before: str
) -> None:
    for key in (*before.split(), "!"):
        shell.press_key(key)
        wait(shell, 1)

    assert isinstance(shell.stage.window, BugWindow)

    shell.press_key("!")

    assert shell.stage.window is None


def test_the_help_lists_the_bug_between_the_star_and_help() -> None:
    at = EVERYWHERE.index(("Star on GitHub", "*"))

    assert EVERYWHERE[at + 1 : at + 3] == (
        ("Report a Bug", "!"),
        ("Help", "?"),
    )


def test_the_star_opens_from_the_help(shell: Shell) -> None:
    for key in ("?", "*"):
        shell.press_key(key)
        wait(shell, 1)

    assert isinstance(shell.stage.window, StarWindow)


@pytest.mark.parametrize(("first", "other"), [("*", "!"), ("!", "*")])
def test_a_key_does_not_pass_from_one_invitation_to_the_other(
    shell: Shell, first: str, other: str
) -> None:
    shell.press_key(first)
    window = shell.stage.window

    shell.press_key(other)

    assert shell.stage.window is window


@pytest.mark.parametrize("key", ["*", "!"])
def test_in_a_field_the_key_of_an_invitation_is_written(
    shell: Shell, key: str
) -> None:
    for pressed in ("2", "/", "a", key):
        shell.press_key(pressed)
        wait(shell, 1)

    assert shell.stage.window is None
    assert f"a{key}" in screen(shell)


def _bug(shell: Shell, *, local: bool) -> list[str]:
    opened: list[str] = []

    def browse(address: str) -> bool:
        opened.append(address)
        return True

    shell.stage.show(BugWindow(shell.stage, local=local, browse=browse))
    shell.press_key("enter")
    wait(shell, 1)
    return opened


def test_the_bug_window_opens_the_form_and_adds_nothing(
    shell: Shell,
) -> None:
    assert _bug(shell, local=True) == [
        "https://github.com/LECOQQ/qbit-ops/issues/new?template=bug.yml"
    ]
    assert shell.stage.window is None


def test_no_form_opens_on_a_distant_machine(shell: Shell) -> None:
    assert _bug(shell, local=False) == []
    said = screen(shell)
    assert "github.com/LECOQQ/qbit-ops/issues" in said
    assert "copy the address" in said


@pytest.mark.parametrize("window", [StarWindow, BugWindow])
def test_an_opened_browser_is_thanked_for_a_moment(
    shell: Shell, window: type[LinkWindow]
) -> None:
    shell.stage.show(
        window(shell.stage, local=True, browse=lambda address: True)
    )
    shell.press_key("enter")

    wait(shell, 4.5)
    said = shell.stage.notice
    assert said is not None
    assert (said.text, said.good) == (OPENED, True)
    assert f"✓ {OPENED}" in screen(shell)

    wait(shell, 1)
    assert shell.stage.notice is None


@pytest.mark.parametrize("say", ["tell", "warn"])
def test_a_notice_stays_five_seconds(shell: Shell, say: str) -> None:
    getattr(shell.stage, say)("Done.")

    wait(shell, 4.5)
    assert shell.stage.notice is not None

    wait(shell, 1)
    assert shell.stage.notice is None


def _edges(shell: Shell) -> set[tuple[int, int]]:
    """Where a window marks the line chosen, the list behind it apart."""
    return {
        (row, column)
        for row, line in enumerate(screen(shell).split("\n"))
        for column, glyph in enumerate(line)
        if glyph == "▎" and column
    }


@pytest.mark.parametrize(
    "keys",
    [
        ("t",),
        ("2", "s"),
        ("2", "a"),
        ("2", "a", "c"),
        ("2", "a", "d", "down"),
        ("4", "f"),
        ("o",),
    ],
    ids=["theme", "sort", "menu", "sheet", "delete", "switches", "instances"],
)
def test_the_line_chosen_in_a_window_is_marked_without_its_colour(
    keys: tuple[str, ...],
) -> None:
    client = library_client(categories={"films": {}, "books": {}})
    rows = (_read_row("home", current=True), _read_row("attic"))
    shell = shell_on(client, instances=lambda: rows)
    controller = shell.stage.controller
    controller.apply_space(controller.collect_space())
    for key in keys:
        screen(shell)
        shell.press_key(key)
        wait(shell, 1)
    before = _edges(shell)

    shell.press_key("down")

    assert before
    assert _edges(shell) not in (set(), before)


@pytest.mark.parametrize("window", [StarWindow, BugWindow])
@pytest.mark.parametrize(("local", "opens"), [(True, False), (False, True)])
def test_no_thanks_when_no_browser_opened(
    shell: Shell, window: type[LinkWindow], local: bool, opens: bool
) -> None:
    shell.stage.show(
        window(shell.stage, local=local, browse=lambda address: opens)
    )

    shell.press_key("enter")

    assert shell.stage.notice is None

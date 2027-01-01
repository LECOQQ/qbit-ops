"""The Trackers page of the canvas."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi

from qbit_core.features.history import (
    RecordedHistory,
    Silence,
    advance,
    library_reading,
)
from qbit_core.features.undo import foretold_notes, irreversible_reason
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.parsers import format_byte_rate
from qbit_ops import changes_store
from qbit_ops.cli.commands._shared import CLI_COMMAND_PATH
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.canvas.colours import mix
from qbit_ops.tui.canvas.frame import Cell, width_of
from qbit_ops.tui.canvas.menu import Entry, Menu
from qbit_ops.tui.canvas.pages.torrents import TorrentsPage
from qbit_ops.tui.canvas.pages.trackers import TrackersPage
from qbit_ops.tui.canvas.pages.trackers_data import answer_words, silent_since
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.windows.tracker_change import RemoveWindow
from qbit_ops.tui.data import Reading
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
from tests.test_tui_canvas_add import Later

pytestmark = pytest.mark.tui

SIZES = [(120, 36), (160, 45), (260, 80)]

ALPHA = "https://alpha.example/announce"
BRAVO = "https://bravo.example/announce"
CHARLIE = "https://charlie.example/announce"

_WORKING: dict[str, Any] = {"status": 2, "msg": ""}
_FAILING: dict[str, Any] = {"status": 4, "msg": "Connection timed out"}
_REFUSED: dict[str, Any] = {"status": 4, "msg": "Unregistered torrent"}

#: Three trackers: a busy one, one that answers nothing, one that refuses a
#: torrent out of two.
_LIBRARY: tuple[tuple[str, dict[str, Any]], ...] = (
    (ALPHA, _WORKING),
    (ALPHA, _WORKING),
    (ALPHA, _WORKING),
    (BRAVO, _FAILING),
    (CHARLIE, _WORKING),
    (CHARLIE, _REFUSED),
)


def client_of(
    library: tuple[tuple[str, dict[str, Any]], ...] = _LIBRARY,
    **settings: Any,
) -> FakeQbitClient:
    torrents = [
        torrent(
            number,
            state="uploading",
            upspeed=1_000 * (number + 1),
            uploaded=1024**3,
            size=1024**3,
        )
        for number in range(len(library))
    ]
    trackers = {
        item["hash"]: [{"url": url, **answer}]
        for item, (url, answer) in zip(torrents, library, strict=True)
    }
    return library_client(
        torrents=torrents, trackers_by_hash=trackers, **settings
    )


def shell_with(
    client: FakeQbitClient, *, read: bool = True, **fields: Any
) -> Shell:
    shell = shell_on(client, **fields)
    shell.press_key("3")
    if read:
        read_trackers(shell)
    return shell


def read_trackers(shell: Shell) -> None:
    controller = shell.stage.controller
    controller.apply_trackers(controller.collect_trackers())
    wait(shell, 1)


@pytest.fixture
def shell() -> Shell:
    return shell_with(client_of())


def _page(shell: Shell) -> TrackersPage:
    assert isinstance(shell.page, TrackersPage)
    return shell.page


def _under_cursor(shell: Shell) -> str:
    current = _page(shell).current
    assert current is not None
    return current.name


def _row(shell: Shell, name: str, width: int = 120, height: int = 36) -> str:
    lines = screen(shell, width, height).splitlines()
    return next(line for line in lines if line.lstrip("▎ ").startswith(name))


# -- the list ----------------------------------------------------------------


def test_the_one_that_answers_nothing_comes_first(shell: Shell) -> None:
    screen(shell)

    assert _under_cursor(shell) == "bravo.example"
    assert "Not answering" in _row(shell, "bravo.example")
    assert "1 unregistered" in _row(shell, "charlie.example")
    assert "Working" in _row(shell, "alpha.example")


@pytest.mark.parametrize(("width", "height"), SIZES)
def test_the_list_holds_at_every_size(
    shell: Shell, width: int, height: int
) -> None:
    text = screen(shell, width, height)

    for name in ("alpha.example", "bravo.example", "charlie.example"):
        assert name in _row(shell, name, width, height)
    assert "Received" in text and "Ratio" in text
    for part in ("Details", "One mark per torrent", "Flow"):
        assert part in text


def test_an_arrow_sorts_by_the_next_column(shell: Shell) -> None:
    screen(shell)

    shell.press_key("right")

    assert _page(shell).order.field == "torrents"
    assert _under_cursor(shell) == "alpha.example"


def test_tab_keeps_those_that_need_someone(shell: Shell) -> None:
    screen(shell)

    shell.press_key("tab")
    # A tracker that refuses one torrent still answers: it is working.
    working = screen(shell)
    assert "charlie.example" in working and "bravo.example" not in working

    shell.press_key("tab")
    text = screen(shell)

    assert "bravo.example" in text
    assert "alpha.example" not in text

    shell.press_key("escape")
    assert "alpha.example" in screen(shell)


def test_a_view_with_nothing_says_so() -> None:
    shell = shell_with(client_of(((ALPHA, _WORKING),)))

    shell.press_key("shift+tab")
    text = screen(shell)

    assert "answers." in text and "1 trackers" not in text


# -- what the page affirms ---------------------------------------------------

_OFF: dict[str, Any] = {"status": 0, "msg": ""}
_WAITING: dict[str, Any] = {"status": 1, "msg": ""}


def _of_alpha(*answers: dict[str, Any], **settings: Any) -> FakeQbitClient:
    return client_of(tuple((ALPHA, answer) for answer in answers), **settings)


def _leave_unread(client: FakeQbitClient, number: int) -> FakeQbitClient:
    """One lookup fails: the library is read in part."""
    ask = client.torrents_trackers
    lost = client.torrents[number]["hash"]

    def refuse_one(torrent_hash: str) -> list[dict[str, Any]]:
        if torrent_hash == lost:
            raise qbittorrentapi.APIConnectionError("down")
        return ask(torrent_hash)

    client.torrents_trackers = refuse_one  # type: ignore[method-assign]
    return client


def _below_the_views(shell: Shell) -> str:
    lines = screen(shell, 160, 45).splitlines()
    return "\n".join(line for line in lines if "Needs you" not in line)


@pytest.mark.parametrize(
    ("answers", "never"),
    [
        ((_WORKING, _OFF, _OFF, _WAITING), "for all"),
        ((_WORKING, _WAITING), "for all"),
        ((_WORKING, _OFF), "for all"),
        ((_FAILING, _WAITING, _WAITING), "for any of"),
        ((_FAILING, _OFF), "for any of"),
        ((_FAILING, _WAITING), "Failing 2"),
    ],
    ids=["off-and-waiting", "waiting", "off", "one-tried", "one-on", "marks"],
)
def test_no_count_speaks_for_announces_it_did_not_see(
    answers: tuple[dict[str, Any], ...], never: str
) -> None:
    text = " ".join(_below_the_views(shell_with(_of_alpha(*answers))).split())

    assert "alpha.example" in text and never not in text


def test_a_stopped_torrent_is_not_said_to_announce_soon() -> None:
    running, stopped = _of_alpha(_WAITING), _of_alpha(_WAITING)
    stopped.torrents[0]["state"] = "stoppedUP"

    assert "in a moment" in _below_the_views(shell_with(running))
    assert "in a moment" not in _below_the_views(shell_with(stopped))


@pytest.mark.parametrize("answer", [_OFF, _WORKING], ids=["off", "on"])
def test_an_address_turned_off_is_not_said_to_announce(
    answer: dict[str, Any],
) -> None:
    shell = shell_with(_of_alpha(_WORKING, answer))

    text = _ask(shell, "a", "r")

    assert ("announce to it" in text) is (answer is _WORKING)


@pytest.mark.parametrize(
    "library",
    [
        ((ALPHA, _WORKING), (ALPHA, _WORKING)),
        ((BRAVO, _FAILING), (BRAVO, _FAILING), (ALPHA, _WORKING)),
        ((ALPHA, _WAITING), (ALPHA, _WORKING)),
    ],
    ids=["healthy", "failing", "waiting"],
)
def test_a_library_read_in_part_is_never_said_working(
    library: tuple[tuple[str, dict[str, Any]], ...],
) -> None:
    client = _leave_unread(client_of(library), len(library) - 1)
    name = library[0][0].split("/")[2]

    shell = shell_with(client)
    text = _below_the_views(shell)
    row = _row(shell, name)
    shell.press_key("tab")

    assert "Working" not in row and "Working" not in text
    assert "answer" not in text.lower()
    assert name not in _below_the_views(shell)


@pytest.mark.parametrize(
    "library",
    [
        ((ALPHA, _WORKING), (BRAVO, _OFF)),
        ((ALPHA, _WORKING), (BRAVO, _WAITING)),
    ],
    ids=["one-off", "one-waiting"],
)
def test_not_every_tracker_is_said_to_answer(
    library: tuple[tuple[str, dict[str, Any]], ...],
) -> None:
    shell = shell_with(client_of(library))

    shell.press_key("shift+tab")

    assert "answer" not in screen(shell)


def test_a_view_read_in_part_does_not_say_all_answer() -> None:
    client = _leave_unread(client_of(((ALPHA, _WORKING),) * 2), 1)
    shell = shell_with(client)

    shell.press_key("shift+tab")

    assert "answer" not in screen(shell)


def test_a_silent_tracker_is_reported_past_500_torrents() -> None:
    # No list embedded: such a server is never read whole.
    library = ((BRAVO, _FAILING),) * 3 + ((ALPHA, _WORKING),) * 499
    shell = shell_with(client_of(library))

    shell.press_key("shift+tab")
    text = screen(shell)

    assert "2 torrents not read" in text
    assert "bravo.example" in text and "alpha.example" not in text


def test_the_page_says_it_has_not_read_the_trackers() -> None:
    shell = shell_with(client_of(), read=False)

    assert "Reading the trackers" in screen(shell)


def test_a_read_that_fails_says_why_without_the_address(
    shell: Shell,
) -> None:
    empty = shell_with(client_of(), read=False)
    error = RuntimeError(
        "no route to https://alpha.example/announce/UNMISTAKABLE-KEY-7f3a9c"
    )

    empty.stage.controller.apply_read_failure("trackers", error)
    wait(empty, 1)
    text = screen(empty)

    assert "Trackers not read" in text
    assert "UNMISTAKABLE" not in text


def test_an_empty_library_has_no_tracker_to_list() -> None:
    shell = shell_with(library_client(torrents=[]))

    assert "No tracker yet" in screen(shell)
    for key in ("up", "down", "left", "right", "tab", "escape"):
        shell.press_key(key)
    assert "No tracker yet" in screen(shell)


@pytest.mark.parametrize(
    "url",
    [
        "https://alpha.example/announce/UNMISTAKABLE-0KEY0A1B2C3D4E5F6",
        "https://alpha.example/a.php?passkey=UNMISTAKABLE-0KEY0A1B2C3D4E5F6",
        "https://unmistakable-0key0a1b2c3d4e5f6.alpha.example/announce",
        "https://9f1c2d3e-77aa-4abc-8def-0123456789ab.alpha.example/announce",
        "https://user:UNMISTAKABLE-0KEY0A1B2C3D4E5F6@alpha.example/announce",
    ],
    ids=["path", "query", "subdomain", "uuid-subdomain", "userinfo"],
)
@pytest.mark.parametrize("width", [120, 160])
def test_no_key_of_an_address_is_drawn(url: str, width: int) -> None:
    refused = {"status": 4, "msg": f"Unregistered torrent {url}"}
    shell = shell_with(client_of(((url, refused),)))

    listed = screen(shell, width).lower()
    shell.press_key("enter")
    wait(shell, 1)

    for text in (listed, screen(shell, width).lower()):
        assert "alpha.example" in text
        assert "0key" not in text
        assert "9f1c2d3e" not in text


def test_text_from_the_server_draws_no_control_character() -> None:
    hostile = {"status": 4, "msg": "Unregistered \x1b[2J\x07\ntorrent"}
    shell = shell_with(client_of(((ALPHA, hostile),)))

    text = screen(shell)

    assert "\x1b" not in text and "\x07" not in text


def test_a_lost_instance_keeps_what_was_read(shell: Shell) -> None:
    controller = shell.stage.controller

    controller.apply_read_failure("trackers", ConnectionError("gone"))
    wait(shell, 1)

    assert "Trackers not read" in screen(shell)


def test_the_frame_says_what_happens_to_the_tracker(shell: Shell) -> None:
    text = screen(shell)

    assert "Not answering for any of 1 torrent." in text
    assert "× Failing" in text


def test_a_silence_the_history_recorded_says_since_when(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    shell = shell_with(client_of())
    controller = shell.stage.controller
    result = controller.collect_refresh()
    controller.apply_refresh_success(result)
    trackers = controller.collect_trackers()
    assert trackers is not None
    # It answered at the reading before, then stopped.
    for answers in (True, False):
        said = {**trackers.answers, "bravo.example": answers}
        controller.apply_trackers(replace(trackers, answers=said))
        controller.apply_recorded(controller.history_job(result)())
    wait(shell, 1)

    history = controller.state.history.current
    assert history is not None and history.state is not None
    silence = history.state.silent_trackers["bravo.example"]
    began = datetime.fromtimestamp(silence.since).astimezone()
    assert f"of 1 torrent, since {began:%H:%M} today." in screen(shell)

    # A history that can no longer be read says nothing of it.
    controller.state.history = controller.state.history.failed("unreadable")

    assert "Not answering for any of 1 torrent." in screen(shell)


@pytest.mark.parametrize(
    ("readings", "dated"),
    [
        (((36_000, True), (0, False)), False),
        (((0, False),), False),
        (((5_100, True), (5_000, False), (0, False)), False),
        (((1_800, True), (900, False), (0, False)), True),
        (((900, False), (600, True), (300, False), (0, False)), True),
        (((240, True), (200, None), (0, False)), True),
        (((5_000, True), (200, None), (0, False)), False),
    ],
    ids=[
        "answered-long-ago",
        "first-reading",
        "gap-in-the-silence",
        "read-on-a-schedule",
        "back-then-silent",
        "nothing-said-between",
        "nothing-said-for-long",
    ],
)
def test_a_new_silence_is_dated_only_after_an_answer_just_before(
    readings: tuple[tuple[int, bool | None], ...], dated: bool
) -> None:
    """Each reading is `(seconds ago, what bravo.example did)`."""
    shell = shell_with(client_of())
    now, state = datetime.now().astimezone(), None
    for ago, answers in readings:
        said = {} if answers is None else {"bravo.example": answers}
        at = now - timedelta(seconds=ago)
        reading = library_reading([], at=at, tracker_answers=said)
        state = advance(state, reading).state
    assert state is not None
    controller = shell.stage.controller
    controller.state.history = Reading(RecordedHistory(state=state))

    text = screen(shell)

    if dated:
        silence = state.silent_trackers["bravo.example"]
        began = datetime.fromtimestamp(silence.since).astimezone()
        assert f"of 1 torrent, since {began:%H:%M} " in text
    else:
        assert "of 1 torrent." in text


_NOW = datetime(2026, 5, 4, 18, 20).astimezone()


def _silence(
    began: datetime, *, heard: int = 0, watched: bool = True
) -> Silence:
    """A silence last heard of `heard` seconds before `_NOW`."""
    return Silence(
        int(began.timestamp()), int(_NOW.timestamp()) - heard, watched
    )


@pytest.mark.parametrize(
    ("silence", "said"),
    [
        (_silence(_NOW.replace(hour=8, minute=5)), ", since 08:05 today"),
        (_silence(_NOW.replace(day=3)), ", since 18:20 yesterday"),
        (_silence(_NOW.replace(day=1)), ", since 18:20 on 1 May"),
        (_silence(_NOW, heard=300), ", since 18:20 today"),
        (_silence(_NOW, heard=301), ""),
        (_silence(_NOW, watched=False), ""),
        (None, ""),
    ],
    ids=["today", "yesterday", "older", "slack", "stale", "unwatched", "none"],
)
def test_a_silence_is_dated_only_when_watched_up_to_now(
    silence: Silence | None, said: str
) -> None:
    assert silent_since(silence, _NOW) == said


def test_the_frame_marks_each_kind_of_torrent(shell: Shell) -> None:
    shell.press_key("down")

    text = screen(shell)

    assert "1 of 2 torrents are no longer registered." in text
    assert "It answers “Unregistered torrent”." in text
    assert "! Lost or stalled" in text and "↑ Sending" in text


@pytest.mark.parametrize("others", [0, 30])
def test_every_kind_of_torrent_has_its_line_in_the_frame(others: int) -> None:
    states = {
        "error": "× Failing",
        "stalledDL": "! Lost or stalled",
        "uploading": "↑ Sending",
        "downloading": "↓ Receiving",
        "stalledUP": "● Quiet",
        "stoppedUP": "· Stopped",
    }
    torrents = [
        torrent(number, state=state, upspeed=1_000 * (state == "uploading"))
        for number, state in enumerate(states)
    ]
    more = [torrent(100 + number) for number in range(others)]
    # Another tracker works for them: their own state is what is said.
    trackers = {
        item["hash"]: [
            {"url": ALPHA, "status": 4, "msg": "Try again later. " * 20},
            {"url": BRAVO, **_WORKING},
        ]
        for item in torrents
    } | {
        item["hash"]: [
            {"url": f"https://tracker{number}.example/announce", **_WORKING}
        ]
        for number, item in enumerate(more)
    }
    shell = shell_with(
        library_client(torrents=torrents + more, trackers_by_hash=trackers)
    )

    lines = screen(shell).splitlines()

    assert _under_cursor(shell) == "alpha.example"
    for said in states.values():
        assert [one for one in lines if said in one and one.count("│") == 4]
    assert [line for line in lines if line[3:7] == "Flow"]


@pytest.mark.parametrize("size", [(120, 36), (160, 45), (80, 24)])
def test_a_tracker_that_fails_is_quoted_whole(size: tuple[int, int]) -> None:
    message = "Host not found (non-authoritative), try again later"
    failing = {"status": 4, "msg": message}
    shell = shell_with(client_of(((ALPHA, _WORKING), (BRAVO, failing))))

    text = screen(shell, *size)

    assert f"“{message}”" in text
    assert "If it has moved, replace it." in text
    assert "Seeding Time" in text and "Received" in text

    shell.press_key("down")

    assert _under_cursor(shell) == "alpha.example"
    assert "“" not in screen(shell, *size)


def test_a_long_answer_takes_two_lines_of_the_page() -> None:
    message = " ".join(f"word{number}" for number in range(24))
    failing = {"status": 4, "msg": message}
    shell = shell_with(client_of(((BRAVO, failing),)))

    lines = screen(shell).split("\n")

    first = next(n for n, line in enumerate(lines) if "“word0" in line)
    # Beside the button that acts on it, which takes the end of a line.
    said = [re.split(r" {2,}", line.strip())[0] for line in lines[first:]]
    assert " ".join(said[:2]) == f"“{message}”"
    assert said[2].startswith("If it has moved")
    assert "Total Seeding Time" in "\n".join(lines)


def test_an_answer_quoted_keeps_no_key_nor_tag() -> None:
    answer = "<b>Refused</b>: https://bravo.example/UNMISTAKABLE/announce"
    failing = {"status": 4, "msg": f"{answer} 0a1b2c3d4e5f60718293"}

    text = screen(shell_with(client_of(((BRAVO, failing),))))

    assert "“Refused : <redacted-url> <key>”" in text
    assert "UNMISTAKABLE" not in text and "0a1b2c3d" not in text


@pytest.mark.parametrize(
    ("message", "said"),
    [
        ("passkey=<b>0a1b2c3d4e5f</b>", "passkey= <secret>"),
        ("Your <b>passkey</b>: 0a1b2c3d4e5f", "Your passkey : <secret>"),
        ("ratio <min required, seed>12h", "ratio <min required, seed>12h"),
        ("seed <a day> or <b more>", "seed <a day> or <b more>"),
        (
            "<!DOCTYPE html><BR/>Gone, <a href='/why'>read why</a>",
            "Gone, read why",
        ),
    ],
    ids=["key in a tag", "name in a tag", "not a tag", "nearly tags", "page"],
)
def test_only_the_tags_of_a_web_page_leave_an_answer(
    message: str, said: str
) -> None:
    assert answer_words(message) == said


def test_ten_thousand_torrents_of_one_tracker_fit_its_frame() -> None:
    library = ((ALPHA, _WORKING),) * 10_000
    shell = shell_with(client_of(library, include_trackers_supported=True))

    text = screen(shell)

    assert "One mark for " in text
    assert len(text.splitlines()) == 36


def test_a_library_read_in_part_says_how_much_was_left() -> None:
    # A server that embeds no tracker list is asked about 500 torrents only.
    shell = shell_with(client_of(((ALPHA, _WORKING),) * 502))

    assert "2 torrents not read" in screen(shell)
    assert "500+ torrents announce to it" in _ask(shell, "a", "r")


def test_trackers_that_answer_no_question_are_not_called_none() -> None:
    client = client_of()

    def refuse(torrent_hash: str) -> list[dict[str, Any]]:
        raise qbittorrentapi.APIConnectionError("down")

    client.torrents_trackers = refuse  # type: ignore[method-assign]

    text = screen(shell_with(client))

    assert "6 torrents not read" in text
    assert "No tracker yet" not in text


def test_a_tracker_that_moves_nothing_says_so() -> None:
    client = client_of(((ALPHA, _WORKING),))
    client.torrents[0]["upspeed"] = 0
    shell = shell_with(client)

    assert "Nothing is moving" in screen(shell)


def test_needs_you_opens_the_silent_tracker() -> None:
    shell = shell_with(client_of())
    shell.press_key("1")
    wait(shell, 1)
    screen(shell)

    shell.press_key("tab")
    shell.press_key("enter")
    wait(shell, 1)

    assert _under_cursor(shell) == "bravo.example"


def _read_without_two_names(shell: Shell, *, swapped: bool = False) -> None:
    """A reading where bravo and charlie both read `unknown`, with one
    answer between them in what is kept by name."""
    controller = shell.stage.controller
    reading = controller.collect_trackers()
    assert reading is not None
    alpha, *others = reading.report.trackers
    if swapped:
        others.reverse()
    rows = (alpha, *(replace(row, identity="unknown") for row in others))
    controller.apply_trackers(
        replace(
            reading,
            report=replace(reading.report, trackers=rows),
            answers={"alpha.example": True, "unknown": False},
        )
    )
    wait(shell, 1)


def test_two_rows_that_read_the_same_stay_apart() -> None:
    shell = shell_with(client_of(), read=False)
    _read_without_two_names(shell)
    text = screen(shell)

    lines = [line.lstrip("▎ ") for line in text.splitlines()]
    rows = [line for line in lines if line.startswith("unknown ")]
    assert "Not answering" in rows[0] and "1 unregistered" in rows[1]
    silent, refusing = (f"↑ {format_byte_rate(n)}" for n in (4_000, 11_000))
    assert silent in text and refusing not in text

    shell.press_key("down")
    for swapped in (False, True):
        _read_without_two_names(shell, swapped=swapped)
        text = screen(shell)
        assert "1 of 2 torrents are no longer registered." in text
        assert refusing in text and silent not in text


def test_a_row_without_a_name_is_read_and_never_acted_on() -> None:
    client = client_of()
    shell = shell_with(client, read=False)
    _read_without_two_names(shell)

    for _ in ("silent", "refusing"):
        text = screen(shell)
        for said in ("Replace", "Actions", "If it has moved", "enter Torrents"):
            assert said not in text
        for key in ("a", "r", "enter"):
            shell.press_key(key)
            assert shell.stage.window is None
            assert isinstance(shell.page, TrackersPage)
        shell.press_key("down")

    assert "Actions" in screen(shell)
    shell.press_key("a")
    assert isinstance(shell.stage.window, Menu)
    assert client.reannounced_hashes == []


def test_ten_thousand_torrents_stay_on_one_page() -> None:
    urls = [f"https://tracker{n}.example/announce" for n in range(40)]
    library = tuple((urls[n % 40], _WORKING) for n in range(10_000))
    shell = shell_with(client_of(library, include_trackers_supported=True))

    text = screen(shell)

    assert "tracker0.example" in text
    assert len(text.splitlines()) == 36


# -- the menu ----------------------------------------------------------------


def _menu(shell: Shell, pressed: list[str]) -> None:
    groups = (
        (
            Entry("enter", "Show", lambda: pressed.append("show")),
            Entry("n", "Announce", lambda: pressed.append("n"), off="Off"),
        ),
        (
            Entry("r", "Replace", lambda: pressed.append("r")),
            Entry("d", "Remove", lambda: pressed.append("d"), danger=True),
        ),
    )
    shell.stage.show(
        Menu(shell.stage, "alpha.example", groups, at=lambda: (50, 6))
    )
    wait(shell, 1)


def test_the_menu_says_each_entry_and_marks_danger(shell: Shell) -> None:
    _menu(shell, [])

    lines = screen(shell).splitlines()

    off = next(line for line in lines if "Announce" in line)
    assert "Off" in off
    assert not any("! Remove" in line for line in lines)
    assert _cell(shell, "Remove").ink == shell.stage.palette.error
    assert _cell(shell, "Replace").ink != shell.stage.palette.error


def _inks(shell: Shell, label: str) -> tuple[object, object]:
    """How the entry named `label` and its key are inked."""
    frame = shell.draw(120, 36)
    for row, line in zip(frame.rows, frame.text().splitlines(), strict=True):
        if found := re.search(f"│[ ▎] {label}", line):
            at = found.start() + 3
            return row[at].ink, row[line.index("│", at) - 3].ink
    raise AssertionError(f"no entry: {label!r}")


def test_the_key_under_the_cursor_is_inked_like_its_entry(
    shell: Shell,
) -> None:
    _menu(shell, [])
    palette = shell.stage.palette

    assert _inks(shell, "Show") == (palette.text, palette.text)
    assert _inks(shell, "Replace") == (palette.text, palette.faint)

    shell.press_key("up")

    assert _inks(shell, "Remove") == (palette.error, palette.error)
    assert _inks(shell, "Show") == (palette.text, palette.faint)


def test_an_entry_out_of_reach_is_dimmer_than_its_reason(shell: Shell) -> None:
    _menu(shell, [])
    palette = shell.stage.palette
    dim = mix(palette.faint, palette.background, 0.45)

    assert _inks(shell, "Announce") == (dim, dim)
    assert _cell(shell, "Off").ink == palette.faint


def _cell(shell: Shell, said: str) -> Cell:
    """The first cell of the first place the screen writes `said`."""
    frame = shell.draw(120, 36)
    for row, line in zip(frame.rows, frame.text().splitlines(), strict=True):
        if said in line:
            return row[line.index(said)]
    raise AssertionError(f"not on screen: {said!r}")


def test_a_letter_acts_and_closes_the_menu(shell: Shell) -> None:
    pressed: list[str] = []
    _menu(shell, pressed)

    shell.press_key("r")

    assert pressed == ["r"]
    assert shell.stage.window is None


def test_an_entry_off_answers_neither_letter_nor_cursor(shell: Shell) -> None:
    pressed: list[str] = []
    _menu(shell, pressed)

    shell.press_key("n")
    assert pressed == [] and shell.stage.window is not None

    shell.press_key("down")
    shell.press_key("enter")
    assert pressed == ["r"]


def test_escape_leaves_the_menu_without_acting(shell: Shell) -> None:
    pressed: list[str] = []
    _menu(shell, pressed)

    shell.press_key("escape")

    assert pressed == [] and shell.stage.window is None


@pytest.mark.parametrize(
    ("key", "walked"),
    [
        ("tab", ["Replace", "Remove", "Show"]),
        ("shift+tab", ["Remove", "Replace", "Show"]),
    ],
)
def test_tab_walks_the_menu_both_ways(
    shell: Shell, key: str, walked: list[str]
) -> None:
    _menu(shell, [])
    menu = shell.stage.window
    assert isinstance(menu, Menu)

    seen = []
    for _ in walked:
        shell.press_key(key)
        assert menu.chosen is not None
        seen.append(menu.chosen.label)

    assert seen == walked


# -- acting on a tracker -----------------------------------------------------

NEW = "https://delta.example/announce"
OLD_KEY = "UNMISTAKABLE-0LD0A1B2C3D4E5F6A7B8"
NEW_KEY = "UNMISTAKABLE-N3W0E5F6A7B8C9D0E1F2"


def _hash(number: int) -> str:
    return f"{number:040x}"


@pytest.fixture(autouse=True)
def own_journal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))


def _journal(shell: Shell) -> list[str]:
    read = shell.stage.controller.collect_changes()
    entries = read.entries if read else ()
    return [entry.record.action for entry in entries if entry.record]


def _ask(shell: Shell, *keys: str, paste: str = "", read: bool = True) -> str:
    """The keys, each once what the one before asked for is there, the
    paste, the pause, then what shows. With `read`, long enough for what
    shows to be confirmed."""
    screen(shell)
    for key in keys:
        shell.press_key(key)
        wait(shell, 1)
    if paste:
        shell.paste(paste)
    wait(shell, 1)
    return _read(shell) if read else screen(shell)


def _read(shell: Shell) -> str:
    """What shows, once it has been there long enough to be confirmed."""
    screen(shell)
    wait(shell, 0.05)
    screen(shell)
    wait(shell, 1)
    return screen(shell)


def test_the_menu_of_a_tracker_offers_its_actions(shell: Shell) -> None:
    text = _ask(shell, "a")

    for said in (
        "Replace…",
        "Add a Second Tracker…",
        "Change Passkey…",
        "Remove…",
        "Reannounce",
        "Show Torrents",
    ):
        assert said in text


@pytest.mark.parametrize(
    "by", [("enter",), ("a", "enter")], ids=["key", "menu"]
)
@pytest.mark.parametrize("row", [0, 1, 2])
def test_enter_opens_the_torrents_of_the_line(
    row: int, by: tuple[str, ...]
) -> None:
    client = client_of()
    # A torrent of two trackers is counted on both lines, and found by both.
    client.trackers_by_hash[_hash(0)] = [
        {"url": ALPHA, **_WORKING},
        {"url": CHARLIE, **_WORKING},
    ]
    shell = shell_with(client)
    screen(shell)
    for _ in range(row):
        shell.press_key("down")
    assert "enter Torrents" in screen(shell)
    line = _page(shell).current
    assert line is not None

    _ask(shell, *by)

    page = shell.page
    assert isinstance(page, TorrentsPage)
    assert page.text == f"tracker:{line.identity}"
    assert page.found == line.figures.torrent_count


def test_the_torrents_of_a_line_show_on_arrival_in_a_large_library() -> None:
    client = client_of(
        ((ALPHA, _WORKING),) * 2_099 + ((BRAVO, _WORKING),),
        include_trackers_supported=True,
    )
    shell = shell_with(client)
    # A search typed on the Torrents page, still waiting as the tab is left.
    shell.go_to("Torrents")
    for key in "/name":
        shell.press_key(key)
    shell.go_to("Trackers")
    screen(shell)
    line = _page(shell).current
    assert line is not None
    assert line.figures.torrent_count == 2_099

    shell.press_key("enter")

    page = shell.page
    assert isinstance(page, TorrentsPage)
    assert page.text == f"tracker:{line.identity}"
    assert page.found == line.figures.torrent_count
    wait(shell, 1)
    assert page.found == line.figures.torrent_count


@pytest.mark.parametrize("by", ["r", "click"])
def test_the_unregistered_of_a_line_open_in_torrents(by: str) -> None:
    shell = shell_with(_of_alpha(_REFUSED, _WORKING, _WORKING))
    said = screen(shell)
    assert "Show 1 Unregistered" in said and "r Unregistered" in said

    if by == "r":
        shell.press_key("r")
    else:
        lines = said.split("\n")
        y = next(n for n, line in enumerate(lines) if "Show 1 Un" in line)
        x = lines[y].index("Show 1 Un") + 2
        shell.press(x, y)
        shell.release(x, y)
    wait(shell, 0.2)

    page = shell.page
    assert isinstance(page, TorrentsPage)
    assert page.text.startswith("tracker:")
    assert page.text.endswith(" state:unregistered")
    assert page.found == 1


def test_no_unregistered_are_offered_when_the_search_would_miss_some() -> None:
    client = _of_alpha(_REFUSED, _WORKING)
    # Another tracker still registers it: the search would not show it.
    client.trackers_by_hash[_hash(0)] = [
        {"url": ALPHA, **_REFUSED},
        {"url": CHARLIE, **_WORKING},
    ]
    shell = shell_with(client)
    said = screen(shell)

    assert "no longer registered" in said
    assert "Show 1 Unregistered" not in said and "r Unregistered" not in said
    shell.press_key("r")
    assert isinstance(shell.page, TrackersPage)


@pytest.mark.parametrize(
    ("library", "why"),
    [
        (((ALPHA, _OFF), (ALPHA, _OFF)), "off"),
        (((ALPHA, _WORKING), (ALPHA, _OFF)), "some off"),
        # Written with no scheme, its host is one the search knows only as
        # the start of the other.
        (
            (
                ("delta.example/announce", _WORKING),
                ("https://delta.example.org/announce", _WORKING),
            ),
            "unlisted",
        ),
    ],
    ids=["off", "partly", "namesake"],
)
def test_a_line_the_search_cannot_hold_offers_no_torrents(
    library: tuple[tuple[str, dict[str, Any]], ...], why: str
) -> None:
    shell = shell_with(client_of(library))
    screen(shell)
    while _under_cursor(shell) == "delta.example.org":
        shell.press_key("down")

    assert "enter Torrents" not in screen(shell)
    shell.press_key("enter")
    assert isinstance(shell.page, TrackersPage)
    assert why in _ask(shell, "a")


def test_a_replacement_is_shown_then_written() -> None:
    client = client_of()
    shell = shell_with(client)

    text = _ask(shell, "r", paste=NEW)

    assert "1 torrent moves to delta.example" in text
    assert client.edited_trackers == []

    shell.press_key("enter")
    wait(shell, 1)

    assert client.edited_trackers == [(_hash(3), BRAVO, NEW)]
    assert shell.stage.window is None
    assert "Replaced bravo.example with delta.example" in screen(shell)
    assert _journal(shell) == ["trackers_replace"]


def test_a_preview_that_no_longer_holds_sends_nothing() -> None:
    client = client_of()
    shell = shell_with(client)
    _ask(shell, "r", paste=NEW)
    client.trackers_by_hash[_hash(0)] = [{"url": BRAVO, **_FAILING}]

    shell.press_key("enter")
    wait(shell, 1)
    text = screen(shell)

    assert client.edited_trackers == []
    assert "Changed since the preview" in text
    assert "2 torrents move to delta.example" in text

    shell.press_key("enter")
    assert client.edited_trackers == []

    _read(shell)
    shell.press_key("enter")

    assert len(client.edited_trackers) == 2


def test_a_second_tracker_is_added_next_to_the_first() -> None:
    client = client_of()
    shell = shell_with(client)

    text = _ask(shell, "a", "s", paste=NEW)
    assert "1 torrent also announces to delta.example" in text
    assert client.added_trackers == []

    shell.press_key("enter")

    assert client.added_trackers == [(_hash(3), NEW)]
    assert client.edited_trackers == []
    assert _journal(shell) == ["trackers_add_if_present"]


def test_a_removal_is_chosen_before_it_is_confirmed() -> None:
    client = client_of()
    shell = shell_with(client)

    text = _ask(shell, "a", "d")
    assert "Remove bravo.example?" in text
    assert "None of them has another tracker" in text

    shell.press_key("down")
    shell.press_key("enter")

    assert client.removed_trackers == [(_hash(3), [BRAVO])]
    assert shell.stage.window is None
    assert _journal(shell) == ["trackers_remove"]


def test_cancel_leaves_the_tracker_where_it_is() -> None:
    client = client_of()
    client.trackers_by_hash[_hash(3)].append({"url": NEW, **_WORKING})
    shell = shell_with(client)

    assert "Each one keeps another tracker" in _ask(shell, "a", "d")

    shell.press_key("down")
    shell.press_key("up")
    shell.press_key("enter")

    assert client.removed_trackers == []
    assert shell.stage.window is None


def _foot(shell: Shell) -> list[tuple[str, str]]:
    window = shell.stage.window
    assert window is not None
    return [(hint.key, hint.label) for hint in window.hints() if hint]


def test_nothing_is_chosen_when_a_removal_opens() -> None:
    shell = shell_with(client_of())
    _ask(shell, "a", "d")
    palette = shell.stage.palette
    removal = _cell(shell, "Remove From 1 Torrent")
    cancel = _cell(shell, "Cancel")

    assert (removal.ink, removal.bold) == (palette.error, True)
    assert (cancel.ink, cancel.bold) == (palette.text, True)
    assert palette.hover not in (removal.paper, cancel.paper)
    assert "! Remove" not in screen(shell)
    # The sentence under the title is quieter than what can be chosen.
    assert _cell(shell, "The torrents and their files").ink == palette.faint


def test_enter_with_nothing_chosen_removes_nothing() -> None:
    client = client_of()
    shell = shell_with(client)
    _ask(shell, "a", "d")

    shell.press_key("enter")
    wait(shell, 1)

    assert client.removed_trackers == []
    assert isinstance(shell.stage.window, RemoveWindow)


@pytest.mark.parametrize(
    ("key", "removal", "cancel", "said"),
    [
        ("down", True, False, "Confirm"),
        ("tab", True, False, "Confirm"),
        ("up", False, True, "Cancel"),
        ("shift+tab", False, True, "Cancel"),
    ],
)
def test_a_removal_shows_and_names_only_what_was_chosen(
    key: str, removal: bool, cancel: bool, said: str
) -> None:
    shell = shell_with(client_of())
    _ask(shell, "a", "d")
    assert _foot(shell) == [("↑↓", "Choose"), ("esc", "Cancel")]

    shell.press_key(key)

    hover = shell.stage.palette.hover
    chosen = _cell(shell, "Remove From 1 Torrent").paper == hover
    assert (chosen, _cell(shell, "Cancel").paper == hover) == (removal, cancel)
    assert _foot(shell) == [
        ("↑↓", "Choose"),
        ("enter", said),
        ("esc", "Cancel"),
    ]


def test_a_removal_chosen_is_dropped_when_the_preview_is_read_anew() -> None:
    first, second = client_of(), client_of()
    clients = iter([first, second])
    controller = TuiController(client_factory=lambda: next(clients), host=HOST)
    shell = Shell(controller)
    controller.refresh()
    shell.press_key("3")
    read_trackers(shell)
    _ask(shell, "a", "d", "down")

    # The page lists another client: the preview is read from it anew.
    controller.reset_connection(HOST)
    controller.refresh()
    wait(shell, 1)
    _read(shell)

    assert "Remove From 1 Torrent" in screen(shell)
    assert _foot(shell) == [("↑↓", "Choose"), ("esc", "Cancel")]
    shell.press_key("enter")
    wait(shell, 1)
    assert first.removed_trackers == second.removed_trackers == []
    assert isinstance(shell.stage.window, RemoveWindow)


@pytest.mark.parametrize("keys", [("a",), ("r",)], ids=["menu", "sheet"])
def test_the_foot_of_a_tracker_window_says_to_move_once(
    keys: tuple[str, ...],
) -> None:
    shell = shell_with(client_of())
    _ask(shell, *keys)

    window = shell.stage.window
    assert window is not None
    moves = [
        hint.key for hint in window.hints() if hint and hint.label == "Move"
    ]
    assert moves == ["↑↓"]


def _written(client: FakeQbitClient) -> list[Any]:
    """What tracker changes sent to the instance."""
    return [
        *client.edited_trackers,
        *client.added_trackers,
        *client.removed_trackers,
    ]


#: A tracker change of each window: the keys that ask for it.
_ASKED = [
    pytest.param(("r",), NEW, id="replace"),
    pytest.param(("a", "d", "down"), "", id="remove"),
]


@pytest.mark.parametrize(("keys", "paste"), _ASKED)
def test_a_tracker_change_waits_until_its_preview_was_read(
    keys: tuple[str, ...], paste: str
) -> None:
    client = client_of()
    shell = shell_with(client)
    _ask(shell, *keys, paste=paste, read=False)

    shell.press_key("enter")
    wait(shell, 1)
    assert _written(client) == []

    _read(shell)
    shell.press_key("enter")
    wait(shell, 1)
    assert _written(client)


@pytest.mark.parametrize(("keys", "paste"), _ASKED)
def test_a_tracker_change_waits_again_at_another_size(
    keys: tuple[str, ...], paste: str
) -> None:
    client = client_of()
    shell = shell_with(client)
    _ask(shell, *keys, paste=paste)

    screen(shell, 160, 45)
    shell.press_key("enter")
    wait(shell, 1)

    assert _written(client) == []


@pytest.mark.parametrize(
    ("keys", "paste", "other"),
    [
        (("r",), NEW, ("left",)),
        (("a", "d", "down"), "", ("up", "down")),
    ],
    ids=["replace", "remove"],
)
def test_another_key_starts_the_wait_of_a_tracker_change_over(
    keys: tuple[str, ...], paste: str, other: tuple[str, ...]
) -> None:
    client = client_of()
    shell = shell_with(client)
    _ask(shell, *keys, paste=paste, read=False)
    screen(shell)
    wait(shell, 0.5)
    for key in other:
        shell.press_key(key)
    wait(shell, 0.3)

    screen(shell)
    shell.press_key("enter")
    wait(shell, 1)

    assert _written(client) == []


def test_a_click_on_a_removal_not_read_yet_sends_nothing() -> None:
    client = client_of()
    shell = shell_with(client)
    text = _ask(shell, "a", "d", read=False)
    lines = text.splitlines()
    y = next(n for n, line in enumerate(lines) if "Remove From" in line)

    shell.press(lines[y].index("Remove From"), y)
    wait(shell, 1)

    assert _written(client) == []


def test_the_foot_of_a_removal_greys_enter_while_it_waits() -> None:
    shell = shell_with(client_of())
    _ask(shell, "a", "d", "down", read=False)

    window = shell.stage.window
    assert window is not None
    off = [hint.off for hint in window.hints() if hint and hint.key == "enter"]
    assert off == [True]

    _read(shell)
    off = [hint.off for hint in window.hints() if hint and hint.key == "enter"]
    assert off == [False]


def test_a_passkey_held_in_long_addresses_can_still_be_changed() -> None:
    # Three lengths, for three ways of holding the key.
    client = client_of(
        tuple(
            (f"https://alpha.example/{'news/' * length}{OLD_KEY}", _WORKING)
            for length in (600, 601, 602)
        )
    )
    shell = shell_with(client)
    _ask(shell, "a", "k", paste=OLD_KEY)
    _ask(shell, "down", paste=NEW_KEY)

    shell.press_key("enter")
    wait(shell, 1)

    assert len(client.edited_trackers) == 3


@pytest.mark.parametrize(
    "keys",
    [("r",), ("a", "s"), ("a", "k"), ("a", "d")],
    ids=["replace", "add", "passkey", "remove"],
)
def test_the_line_of_a_tracker_stays_bright_under_its_window(
    keys: tuple[str, ...],
) -> None:
    shell = shell_with(client_of())
    frame = shell.draw(120, 36)
    lines = frame.text().splitlines()
    under = "bravo.example"
    assert _under_cursor(shell) == under
    y = next(
        number
        for number, line in enumerate(lines)
        if line.lstrip("▎ ").startswith(under)
    )
    x = lines[y].index(under)
    bright = frame.rows[y][x].ink

    _ask(shell, *keys)

    assert shell.stage.window is not None
    assert shell.draw(120, 36).rows[y][x].ink == bright


def test_the_foot_of_a_removal_says_to_choose_once() -> None:
    shell = shell_with(client_of())
    _ask(shell, "a", "d")

    window = shell.stage.window
    assert window is not None
    chooses = [
        hint.key for hint in window.hints() if hint and hint.label == "Choose"
    ]
    assert chooses == ["↑↓"]


_KEYED = (
    (f"{ALPHA}/{OLD_KEY}", _WORKING),
    (f"{ALPHA}/{OLD_KEY}", _WORKING),
    (f"{BRAVO}?passkey={OLD_KEY}", _FAILING),
    (CHARLIE, _WORKING),
)


def test_a_passkey_changes_on_the_tracker_it_was_asked_from() -> None:
    client = client_of(
        (*_KEYED, (f"https://BRAVO.example/announce/{OLD_KEY}", _FAILING))
    )
    client.trackers_by_hash[_hash(0)] = [
        {"url": f"{ALPHA}/{OLD_KEY}", **_WORKING},
        {"url": f"{BRAVO}?passkey={OLD_KEY}", **_FAILING},
    ]
    shell = shell_with(client)

    text = _ask(shell, "a", "k", paste=OLD_KEY)
    assert "unmistakable" not in text.lower()
    text = _ask(shell, "down", paste=NEW_KEY)
    assert "unmistakable" not in text.lower()
    assert "https://alpha." not in text
    assert "also on 1 other tracker: left" in text
    assert client.edited_trackers == []

    shell.press_key("enter")
    wait(shell, 1)

    assert sorted(torrent for torrent, _, _ in client.edited_trackers) == [
        _hash(0),
        _hash(2),
        _hash(4),
    ]
    assert all("bravo" in old.lower() for _, old, _ in client.edited_trackers)
    assert all(NEW_KEY in new for _, _, new in client.edited_trackers)
    text = screen(shell)
    assert "Passkey changed" in text and "unmistakable" not in text.lower()
    assert _journal(shell) == ["trackers_replace_passkey"]


@pytest.mark.parametrize("quits", [True, False])
def test_a_change_given_up_while_read_again_sends_nothing(
    quits: bool,
) -> None:
    client, leaving = client_of(), []
    shell = shell_with(client, leaving=lambda: bool(leaving))
    _ask(shell, "r", paste=NEW)
    read = client.torrents_info

    def give_up(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        client.torrents_info = read  # type: ignore[method-assign]
        if quits:
            leaving.append(True)
        else:
            shell.press_key("escape")
        return read(*args, **kwargs)

    client.torrents_info = give_up  # type: ignore[method-assign]
    shell.press_key("enter")
    wait(shell, 1)

    assert client.torrents_info is read
    assert client.edited_trackers == []
    assert _journal(shell) == []


@pytest.mark.parametrize("quits", [True, False], ids=["quit", "close"])
@pytest.mark.parametrize(
    ("library", "keys", "paste"),
    [
        (_LIBRARY, ("r",), NEW),
        (_LIBRARY, ("a", "d", "down"), ""),
        (_KEYED, ("a", "d", "down"), ""),
    ],
    ids=["replace", "remove", "remove-keyed"],
)
def test_a_change_given_up_before_its_first_send_leaves_nothing(
    library: tuple[tuple[str, dict[str, Any]], ...],
    keys: tuple[str, ...],
    paste: str,
    quits: bool,
) -> None:
    """Given up on each lookup in turn, until none is left to cut at."""
    for cut in range(1, 40):
        reached, sent, journal = _cut_at(cut, library, keys, paste, quits)
        if not reached:
            break
        assert (cut, sent, journal) == (cut, [], [])

    assert cut > len(library) and sent and journal


def _cut_at(
    cut: int,
    library: tuple[tuple[str, dict[str, Any]], ...],
    keys: tuple[str, ...],
    paste: str,
    quits: bool,
) -> tuple[bool, list[Any], list[str]]:
    """Confirm, given up on lookup number `cut`: whether it was reached,
    what was sent, and what the journal holds."""
    client, leaving = client_of(library), []
    shell = shell_with(client, leaving=lambda: bool(leaving))
    _ask(shell, *keys, paste=paste)
    lookup, asked = client.torrents_trackers, []

    def give_up(torrent_hash: str) -> list[dict[str, Any]]:
        asked.append(torrent_hash)
        if len(asked) == cut:
            if quits:
                leaving.append(True)
            else:
                shell.press_key("escape")
        return lookup(torrent_hash)

    client.torrents_trackers = give_up  # type: ignore[method-assign]
    shell.press_key("enter")
    wait(shell, 1)
    sent = [*client.edited_trackers, *client.removed_trackers]
    return len(asked) >= cut, sent, _journal(shell)


def test_a_bulk_action_given_up_while_recorded_sends_nothing() -> None:
    client, given_up = client_of(), []
    controller = shell_with(client).stage.controller
    read = controller.mutations.collect_aim_read()
    plan = controller.mutations.build_bulk_plan("pause", (_hash(0),), read=read)
    listing = client.torrents_info

    def give_up(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        given_up.append(True)
        return listing(*args, **kwargs)

    client.torrents_info = give_up  # type: ignore[method-assign]
    sent = controller.mutations.apply_bulk_plan(
        plan, should_proceed=lambda: not given_up
    )

    assert given_up and not sent
    assert client.paused_hashes == []
    read = controller.collect_changes()
    assert read is None or not read.entries


@pytest.mark.parametrize(
    "keys", [("r",), ("a", "d")], ids=["replace", "remove"]
)
def test_why_it_failed_is_wrapped_to_its_last_word(
    keys: tuple[str, ...],
) -> None:
    client = client_of()

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("refused " + "for a long while " * 16 + "LASTWORD")

    client.torrents_edit_tracker = refuse  # type: ignore[method-assign]
    client.torrents_remove_trackers = refuse  # type: ignore[method-assign]
    shell = shell_with(client)
    if keys == ("r",):
        _ask(shell, *keys, paste=NEW)
    else:
        _ask(shell, *keys)
        shell.press_key("down")

    shell.press_key("enter")
    wait(shell, 1)

    assert "LASTWORD" in screen(shell)


def test_a_warning_of_the_preview_is_wrapped_never_cut() -> None:
    otherwise = (f"{BRAVO}?passkey={OLD_KEY.lower()}", _FAILING)
    library = ((f"{BRAVO}?passkey={OLD_KEY}", _FAILING), *([otherwise] * 10))
    shell = shell_with(client_of(library))

    _ask(shell, "a", "k", paste=OLD_KEY)
    lines = _ask(shell, "down", paste=NEW_KEY).splitlines()

    row = next(n for n, line in enumerate(lines) if "another way" in line)
    assert "…" not in lines[row] and " so " in lines[row + 1]


def test_the_new_host_of_a_preview_is_shown_whole() -> None:
    host = "a-rather-long-tracker-host-name.example.org"
    shell = shell_with(client_of())

    text = _ask(shell, "r", paste=f"https://{host}/announce")

    preview = [line for line in text.splitlines() if "Address" not in line]
    assert any(host in line for line in preview)


def test_a_passkey_the_tracker_does_not_hold_changes_nothing() -> None:
    client = client_of(_KEYED)
    shell = shell_with(client)
    shell.press_key("right")  # by torrents: charlie is last
    shell.press_key("down")
    shell.press_key("down")
    assert _under_cursor(shell) == "charlie.example"

    _ask(shell, "a", "k", paste=OLD_KEY)
    text = _ask(shell, "down", paste=NEW_KEY)
    shell.press_key("enter")

    assert "No address of charlie.example holds the old key" in text
    assert client.edited_trackers == []


def _in_window(shell: Shell) -> str:
    """The words of the open window, its wrapped lines joined."""
    lines = screen(shell).splitlines()
    assert shell.stage.window is not None
    zones = shell.stage.window.zones
    left = min(zone.left for zone in zones)
    right = max(zone.right for zone in zones)
    inside = " ".join(line[left:right] for line in lines)
    return " ".join(re.sub("[│╭╮╰╯─]", " ", inside).split())


_BRAVO_KEYED = ((f"{BRAVO}/{OLD_KEY}", _FAILING),)


@pytest.mark.parametrize(
    ("library", "steps", "operation"),
    [
        (
            _BRAVO_KEYED,
            [(("r",), NEW)],
            MutationOperation.TRACKERS_REPLACE,
        ),
        (
            _LIBRARY,
            [(("a", "s"), f"{NEW}/{OLD_KEY}")],
            MutationOperation.TRACKERS_ADD_IF_PRESENT,
        ),
        (
            _BRAVO_KEYED,
            [(("a", "d"), "")],
            MutationOperation.TRACKERS_REMOVE,
        ),
        (
            _BRAVO_KEYED,
            [(("a", "k"), OLD_KEY), (("down",), NEW_KEY)],
            MutationOperation.TRACKERS_REPLACE_PASSKEY,
        ),
    ],
    ids=["replace", "add", "remove", "passkey"],
)
def test_a_preview_says_what_undo_will_not_give_back(
    library: tuple[tuple[str, dict[str, Any]], ...],
    steps: list[tuple[tuple[str, ...], str]],
    operation: MutationOperation,
) -> None:
    shell = shell_with(client_of(library))
    for keys, paste in steps:
        _ask(shell, *keys, paste=paste)

    window: Any = shell.stage.window
    plan = window._change.shown.plan
    lasting = irreversible_reason(operation)
    foretold = foretold_notes(plan)
    notes = (lasting,) if lasting else foretold

    assert notes
    said = _in_window(shell)
    assert [note for note in notes if said.count(note) != 1] == []


@pytest.mark.parametrize(
    ("keys", "paste"),
    [(("r",), NEW), (("a", "d"), "")],
    ids=["replace", "remove"],
)
def test_a_preview_says_a_change_may_be_too_large_to_record(
    monkeypatch: pytest.MonkeyPatch, keys: tuple[str, ...], paste: str
) -> None:
    monkeypatch.setattr(changes_store, "MAX_ENTRY_BYTES", 1)
    shell = shell_with(client_of())

    _ask(shell, *keys, paste=paste)

    assert changes_store.MAY_BE_TOO_LARGE in _in_window(shell)


_TWO_PATHS = ((BRAVO, _FAILING), ("https://bravo.example/other", _FAILING))


@pytest.mark.parametrize(
    ("keys", "operation"),
    [
        (("r",), MutationOperation.TRACKERS_REPLACE),
        (("a", "s"), MutationOperation.TRACKERS_ADD_IF_PRESENT),
    ],
    ids=["replace", "add"],
)
def test_an_ambiguous_address_sends_to_the_command_that_takes_it(
    keys: tuple[str, ...], operation: MutationOperation
) -> None:
    shell = shell_with(client_of(_TWO_PATHS))

    _ask(shell, *keys, paste=NEW)

    said = _in_window(shell)
    assert f"{CLI_COMMAND_PATH[operation]} --source-index" in said


def test_a_removal_that_grew_is_chosen_again() -> None:
    client = client_of()
    shell = shell_with(client)
    _ask(shell, "a", "d")
    client.trackers_by_hash[_hash(0)] = [{"url": BRAVO, **_FAILING}]

    shell.press_key("down")
    shell.press_key("enter")
    wait(shell, 1)
    assert "Remove From 2 Torrents" in screen(shell)
    shell.press_key("enter")
    wait(shell, 1)

    assert client.removed_trackers == []


@pytest.mark.parametrize(
    "keys", [("a", "d"), ("a", "d", "down")], ids=["unchosen", "chosen"]
)
def test_enter_held_while_a_removal_is_read_removes_nothing(
    keys: tuple[str, ...],
) -> None:
    client = client_of()
    shell = shell_with(client)
    screen(shell)
    for key in keys:
        shell.press_key(key)
    assert "Reading the library…" in screen(shell)

    # Held until well past the preview and the wait to confirm it.
    for _ in range(60):
        shell.press_key("enter")
        screen(shell)
        wait(shell, 0.05)
    # Once let go and read, `enter` still has nothing chosen to send.
    assert "Remove From 1 Torrent" in _read(shell)
    shell.press_key("enter")
    wait(shell, 1)

    assert client.removed_trackers == []
    assert isinstance(shell.stage.window, RemoveWindow)


def test_a_removal_tried_again_is_chosen_again() -> None:
    client = client_of(_LIBRARY)
    remove, calls = client.torrents_remove_trackers, []

    def refused_once(**kwargs: Any) -> None:
        calls.append(kwargs)
        if len(calls) == 1:
            raise RuntimeError("Refused")
        remove(**kwargs)

    client.torrents_remove_trackers = refused_once  # type: ignore[method-assign]
    shell = shell_with(client)

    # Chosen and sent, then "Try Again", then `enter` on the new preview.
    for keys in (("a", "d", "down"), ("enter",), ("down", "enter"), ("enter",)):
        _ask(shell, *keys)

    assert len(calls) == 1
    assert "Remove From" in screen(shell)


def test_another_tracker_that_has_the_new_key_already_is_counted() -> None:
    client = client_of(((f"{BRAVO}/{OLD_KEY}", _FAILING), (CHARLIE, _WORKING)))
    client.trackers_by_hash[_hash(1)] = [
        {"url": f"{CHARLIE}/{OLD_KEY}", **_WORKING},
        {"url": f"{CHARLIE}/{NEW_KEY}", **_WORKING},
    ]
    shell = shell_with(client)

    _ask(shell, "a", "k", paste=OLD_KEY)
    _ask(shell, "down", paste=NEW_KEY)

    assert "1 other tracker" in _in_window(shell)


#: Written with no scheme, a host shaped like a key is never shown.
_HIDDEN = ("trackernode0001/announce", "trackernode0002/announce")


def test_other_trackers_no_name_is_shown_for_are_counted_apart() -> None:
    shell = shell_with(
        client_of(
            (
                (f"{CHARLIE}/{OLD_KEY}", _WORKING),
                (f"{CHARLIE}/{OLD_KEY}", _WORKING),
                (f"{_HIDDEN[0]}/{OLD_KEY}", _WORKING),
                (f"{_HIDDEN[1]}/{OLD_KEY}", _WORKING),
            )
        )
    )

    _ask(shell, "a", "k", paste=OLD_KEY)
    _ask(shell, "down", paste=NEW_KEY)

    assert "also on 2 other trackers" in _in_window(shell)


def test_a_passkey_changes_in_every_address_of_the_tracker_of_its_row() -> None:
    client = client_of(
        (
            (f"https://{_HIDDEN[0]}/{OLD_KEY}", _WORKING),
            (f"{_HIDDEN[0]}/{OLD_KEY}", _WORKING),
        )
    )
    shell = shell_with(client)

    _ask(shell, "a", "k", paste=OLD_KEY)
    _ask(shell, "down", paste=NEW_KEY)
    shell.press_key("enter")
    wait(shell, 1)

    assert sorted(torrent for torrent, _, _ in client.edited_trackers) == [
        _hash(0),
        _hash(1),
    ]


@pytest.mark.parametrize(
    ("steps", "call", "keyed"),
    [
        ([(("r",), NEW)], "torrents_edit_tracker", False),
        ([(("a", "s"), NEW)], "torrents_add_trackers", False),
        ([(("a", "d", "down"), "")], "torrents_remove_trackers", False),
        (
            [(("a", "k"), OLD_KEY), (("down",), NEW_KEY)],
            "torrents_edit_tracker",
            True,
        ),
    ],
    ids=["replace", "add", "remove", "passkey"],
)
def test_a_change_failing_halfway_says_how_many_are_done(
    steps: list[tuple[tuple[str, ...], str]], call: str, keyed: bool
) -> None:
    url = f"{BRAVO}/{OLD_KEY}" if keyed else BRAVO
    client = client_of(((url, _FAILING), (url, _FAILING), (url, _FAILING)))
    written, calls = getattr(client, call), []

    def refuse_the_second(*args: Any, **kwargs: Any) -> None:
        calls.append(True)
        if len(calls) == 2:
            raise RuntimeError("refused")
        written(*args, **kwargs)

    setattr(client, call, refuse_the_second)
    shell = shell_with(client)
    for keys, paste in steps:
        _ask(shell, *keys, paste=paste)

    shell.press_key("enter")
    wait(shell, 1)

    assert "1 of 3" in _in_window(shell)
    assert len(calls) == 2


def _columns(line: str, sign: str) -> list[int]:
    """The cells where `sign` stands: a wide character takes two."""
    return [width_of(line[:at]) for at, one in enumerate(line) if one == sign]


@pytest.mark.parametrize("before", ["", "x"], ids=["even", "odd"])
def test_a_failure_in_wide_characters_stays_in_its_window(
    before: str,
) -> None:
    client = client_of()

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError(before + "漢" * 200)

    client.torrents_remove_trackers = refuse  # type: ignore[method-assign]
    shell = shell_with(client)
    _ask(shell, "a", "d", "down")

    shell.press_key("enter")
    wait(shell, 1)

    lines = screen(shell).splitlines()
    (edge,) = next(_columns(one, "╮") for one in lines if "╮" in one)
    rows = [one for one in lines if "漢" in one]
    assert rows and all(edge in _columns(one, "│") for one in rows)


#: A part of a name shorter than a key is a name like another: only a
#: whole one says it is a key, where nothing else does.
_AS_LONG_AS_A_KEY = OLD_KEY.lower()[:-2]


@pytest.mark.parametrize(
    ("address", "never"),
    [
        (f"https://delta.example/announce/{OLD_KEY}", "unmistak"),
        (f"https://delta.example/a.php?passkey={OLD_KEY}", "unmistak"),
        (f"https://{OLD_KEY}.delta.example/announce", _AS_LONG_AS_A_KEY),
        (f"https://u:{OLD_KEY}@delta.example/a", _AS_LONG_AS_A_KEY),
        (f"delta.example/announce/{OLD_KEY}", "unmistak"),
        (f"delta.example?passkey={OLD_KEY}", "unmistak"),
        (f"{OLD_KEY}.delta.example", _AS_LONG_AS_A_KEY),
        (OLD_KEY, _AS_LONG_AS_A_KEY),
    ],
    ids=[
        "path",
        "query",
        "subdomain",
        "userinfo",
        "bare-path",
        "bare-query",
        "bare-subdomain",
        "key-alone",
    ],
)
def test_no_key_typed_in_an_address_is_drawn(address: str, never: str) -> None:
    shell = shell_with(client_of())
    _ask(shell, "r")

    for character in address:
        shell.press_key(character)
        assert never not in screen(shell).lower()
    wait(shell, 1)

    assert never not in screen(shell).lower()


@pytest.mark.parametrize(
    ("address", "shown"),
    [
        ("https://delta.example/announce", None),
        ("https://delta.example:2710/announce.php", None),
        ("https://delta.example/announce/{passkey}", None),
        ("https://delta.example/{passkey}/announce/", None),
        ("https://delta.example/ANNOUNCE", "https://delta.example/…"),
        ("https://delta.example//announce", "https://delta.example/…"),
        ("https://delta.example/announce//", "https://delta.example/…"),
        ("https://delta.example/%61nnounce", "https://delta.example/…"),
        ("https://delta.example/announce/UNMIST", "https://delta.example/…"),
        ("https://delta.example/UNMIST/announce", "https://delta.example/…"),
        ("https://delta.example/announce?x=1", "https://delta.example/…"),
        ("https://delta.example/announce#x", "https://delta.example/…"),
        ("https://u:x@delta.example/announce", "https://delta.example/…"),
        ("https://delta.example:x/announce", "https://…"),
    ],
    ids=[
        "announce",
        "port",
        "placeholder",
        "placeholder-first",
        "case",
        "doubled",
        "doubled-last",
        "encoded",
        "unknown-last",
        "unknown-first",
        "query",
        "fragment",
        "userinfo",
        "bad-port",
    ],
)
def test_the_path_typed_shows_only_when_every_piece_is_known(
    address: str, shown: str | None
) -> None:
    shell = shell_with(client_of())
    _ask(shell, "r")

    for character in address:
        shell.press_key(character)
        assert "unmist" not in screen(shell).lower()

    assert _field(shell, "Address") == (shown or address)


@pytest.mark.parametrize(
    ("address", "shown"),
    [
        ("delta.example:2710", None),
        ("https:", None),
        ("delta.example/announce", "delta.example/…"),
        ("delta.example?UNMIST", "…"),
        ("delta.example#UNMIST", "…"),
        ("delta.example;UNMIST", "…"),
        ("UNMIST@delta.example", "…"),
    ],
    ids=["port", "scheme", "path", "query", "fragment", "semicolon", "user"],
)
def test_an_address_without_a_scheme_shows_a_host_and_nothing_else(
    address: str, shown: str | None
) -> None:
    shell = shell_with(client_of())
    _ask(shell, "r")

    for character in address:
        shell.press_key(character)

    assert _field(shell, "Address") == (shown or address)


def test_no_key_in_the_host_shows_with_a_known_path() -> None:
    shell = shell_with(client_of())
    _ask(shell, "r")

    for character in f"https://{OLD_KEY}.delta.example/announce":
        shell.press_key(character)
        assert _AS_LONG_AS_A_KEY not in screen(shell).lower()

    assert _field(shell, "Address").endswith(".delta.example/announce")


def _field(shell: Shell, label: str) -> str:
    """What a field of the open window shows, its cursor left out."""
    found = re.search(rf"{label} +(\S+?)▏", screen(shell))
    assert found is not None
    return found.group(1)


#: A key glued after a host reaches neither the screen nor the instance.
_GLUED_KEY = "UNMISTAKABLE-KEY"


@pytest.mark.parametrize(
    "address",
    [
        f"https://delta.example;{_GLUED_KEY}/announce",
        f"https://delta.example,{_GLUED_KEY}/announce",
        f"https://delta.example\\{_GLUED_KEY}/announce",
        f"https://delta.example|{_GLUED_KEY}",
        f"udp://delta.example={_GLUED_KEY}:80/announce",
        "https://{passkey}/announce",
        "https://{passkey}.delta.example/announce",
        f"https://delta.example:{_GLUED_KEY}/announce",
    ],
    ids=[
        "semicolon",
        "comma",
        "bslash",
        "bar",
        "equals",
        "as-host",
        "sub",
        "port",
    ],
)
@pytest.mark.parametrize("key", ["r", "s"], ids=["replace", "add"])
def test_a_host_no_name_is_made_of_is_refused_unshown(
    key: str, address: str
) -> None:
    client = client_of()
    shell = shell_with(client)
    keys = ("r",) if key == "r" else ("a", "s")

    _ask(shell, *keys, paste=address)
    if "{passkey}" in address:
        _ask(shell, "down", paste=_GLUED_KEY)
    said = _in_window(shell)
    shell.press_key("enter")
    wait(shell, 1)

    assert "torrent moves" not in said and "also announces" not in said
    assert "unmistakable-key/" not in screen(shell).lower()
    assert client.edited_trackers == client.added_trackers == []


@pytest.mark.parametrize(
    "address",
    [
        "https://[2001:db8::1]:8443/announce",
        "HTTPS://Delta.Example:443/announce",
        "udp://tracker-2.delta_x.example:80",
        "https://u:p@delta.example/announce",
        "wss://delta.example./announce",
        "https://a1b2c3d4e5f6.delta.example:2710/announce",
    ],
)
def test_a_host_a_name_is_made_of_is_previewed(address: str) -> None:
    shell = shell_with(client_of())

    _ask(shell, "r", paste=address)

    assert "1 torrent moves" in _in_window(shell)


def test_a_key_filled_into_an_address_is_not_drawn() -> None:
    client = client_of()
    shell = shell_with(client)

    _ask(shell, "r", paste=NEW + "/{passkey}")
    text = _ask(shell, "down", paste=OLD_KEY)

    assert "unmistakable" not in text.lower()
    assert "1 torrent moves to delta.example" in text
    shell.press_key("enter")
    assert client.edited_trackers == [(_hash(3), BRAVO, f"{NEW}/{OLD_KEY}")]


#: Too short, and too cut up, to look like a key on its own.
_SHORT_KEY = "UNMISTAKABLE-Key_01"


@pytest.mark.parametrize("templated", [True, False])
def test_a_failure_says_why_without_a_key_and_reads_again(
    templated: bool,
) -> None:
    client = client_of()

    def refuse(torrent_hash: str, original_url: str, new_url: str) -> None:
        raise RuntimeError(f"refused {new_url} by key {_SHORT_KEY}")

    client.torrents_edit_tracker = refuse  # type: ignore[method-assign]
    shell = shell_with(client)
    if templated:
        _ask(shell, "r", paste=NEW + "/{passkey}")
        _ask(shell, "down", paste=_SHORT_KEY)
    else:
        _ask(shell, "r", paste=f"{NEW}/{_SHORT_KEY}")

    shell.press_key("enter")
    wait(shell, 1)
    text = screen(shell)

    assert "refused" in text.lower() and "Try Again" in text
    assert _SHORT_KEY.lower() not in text.lower()

    shell.press_key("enter")
    wait(shell, 1)

    assert "1 torrent moves to delta.example" in screen(shell)


@pytest.mark.parametrize("quits", [True, False])
def test_a_change_not_started_is_given_up(quits: bool) -> None:
    client, later, leaving = client_of(), Later(), []
    shell = shell_with(client, run=later, leaving=lambda: bool(leaving))
    _ask(shell, "r", paste=NEW)
    later.end()
    wait(shell, 1)
    _read(shell)
    shell.press_key("enter")
    changing = screen(shell)
    shell.paste("later")
    shell.press_key("enter")
    shell.press_key("x")
    assert screen(shell) == changing and "Changing…" in changing

    if not quits:
        shell.press_key("escape")
    leaving += [True] * quits
    later.end()
    wait(shell, 1)

    assert client.edited_trackers == []
    if not quits:
        assert "Not changed" in screen(shell)


def test_a_change_is_never_sent_to_another_client() -> None:
    first, second = client_of(), client_of()
    clients = iter([first, second])
    controller = TuiController(client_factory=lambda: next(clients), host=HOST)
    shell = Shell(controller)
    controller.refresh()
    shell.press_key("3")
    read_trackers(shell)
    assert "1 torrent moves" in _ask(shell, "r", paste=NEW)

    controller.reset_connection(HOST)
    controller.collect_instance_lists()
    shell.press_key("enter")
    wait(shell, 1)

    assert first.edited_trackers == second.edited_trackers == []
    assert "Not changed, the connection changed" in screen(shell)


@pytest.mark.parametrize("key", ["n", "r", "s", "k", "d"])
def test_nothing_is_asked_of_an_instance_that_does_not_answer(
    key: str,
) -> None:
    client = client_of()
    shell = shell_with(client)
    shell.stage.controller.apply_refresh_failure(
        qbittorrentapi.APIConnectionError("gone")
    )

    _ask(shell, "a", key)

    assert shell.stage.window is None
    assert "Actions wait" in screen(shell)
    assert client.reannounced_hashes == []


def test_a_reannounce_goes_to_the_torrents_of_the_tracker() -> None:
    client = client_of()
    shell = shell_with(client)

    text = _ask(shell, "a", "n")

    assert client.reannounced_hashes == [[_hash(3)]]
    assert "Reannounced 1 torrent of bravo.example" in text


async def test_the_trackers_are_read_again_after_a_change() -> None:
    client = client_of()

    def remove(torrent_hash: str, urls: list[str]) -> None:
        client.trackers_by_hash[torrent_hash] = []

    client.torrents_remove_trackers = remove  # type: ignore[method-assign]
    app = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=60.0
    )

    async with app.run_test(size=(120, 36)) as pilot:

        async def until(reached: Callable[[], bool]) -> None:
            for _ in range(200):
                if reached():
                    return
                await pilot.pause(0.02)
            raise AssertionError("never reached")

        def shows(said: str) -> bool:
            lines = range(app.size.height)
            return any(said in app.canvas.render_line(n).text for n in lines)

        await pilot.press("3")
        await until(lambda: shows("Not answering"))
        await pilot.press("a", "d")
        await until(lambda: shows("None of them"))
        await pilot.press("down")

        def armed() -> bool:
            window = app.shell.stage.window
            return isinstance(window, RemoveWindow) and window._ready()

        await until(armed)
        await pilot.press("enter")

        # Its own reading is four minutes apart.
        await until(lambda: not shows("Not answering"))


# -- what has no effect ------------------------------------------------------


@pytest.mark.parametrize("key", ["r", "s", "k", "d"])
def test_a_tracker_turned_off_offers_no_change(key: str) -> None:
    shell = shell_with(client_of(((ALPHA, _OFF),)))
    _ask(shell, "a")

    shell.press_key(key)

    assert isinstance(shell.stage.window, Menu)
    hinted = [hint.key for hint in shell.stage.window.hints() if hint]
    assert hinted == ["esc"]


@pytest.mark.parametrize("key", ["left", "right"])
def test_a_view_with_no_line_neither_moves_nor_sorts(key: str) -> None:
    shell = shell_with(client_of(((ALPHA, _WORKING),)))
    before = _ask(shell, "tab", "tab")

    shell.press_key(key)

    hinted = [hint.key for hint in _page(shell).hints() if hint]
    assert _page(shell).current is None and screen(shell) == before
    assert "↑↓" not in hinted and "←→" not in hinted


@pytest.mark.parametrize("title", ["Sent", "Received", "Buffer", "Ratio"])
def test_what_is_unknown_stays_last_both_ways(title: str) -> None:
    library = ((ALPHA, _WORKING), (BRAVO, _WORKING), (CHARLIE, _WORKING))
    client = client_of(library)
    for item, amount in zip(client.torrents, (None, 1, 3), strict=True):
        item["uploaded"] = None if amount is None else amount * 1024**3
        item["downloaded"] = None if amount is None else 1024**3
    shell = shell_with(client)

    lasts = []
    for _ in range(2):
        heading = screen(shell).splitlines()[4]
        shell.press(heading.index(title), 4)
        shell.release(heading.index(title), 4)
        rows = [
            line.lstrip("▎ ").split()[0]
            for line in screen(shell).splitlines()
            if ".example" in line.lstrip("▎ ")[:20]
        ]
        lasts.append(rows[2])

    assert lasts == ["alpha.example", "alpha.example"]


# -- while another tab is open -----------------------------------------------


def test_a_hidden_tab_works_nothing_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = shell_with(client_of())
    screen(shell)
    shell.press_key("1")
    worked: list[str] = []
    module = "qbit_ops.tui.canvas.pages.trackers"
    for name in ("trackers_of", "arranged", "Sums.record"):
        monkeypatch.setattr(
            f"{module}.{name}",
            lambda *given, name=name, **more: worked.append(name),
        )

    read_again(shell)
    read_trackers(shell)

    assert worked == []


def test_a_tab_opened_again_shows_what_was_read_meanwhile() -> None:
    client = client_of()
    shell = shell_with(client)
    screen(shell)
    shell.press_key("1")
    client.trackers_by_hash[_hash(0)] = [
        {"url": "https://delta.example/announce", **_WORKING}
    ]
    read_again(shell)
    read_trackers(shell)

    shell.press_key("3")

    assert "delta.example" in screen(shell)


def test_a_wave_starts_over_after_readings_it_did_not_take() -> None:
    client = client_of(((ALPHA, _WORKING),))
    client.torrents[0]["upspeed"] = 5 * 1024**2
    shell = shell_with(client)
    assert "Peak" in screen(shell)
    shell.press_key("1")
    client.torrents[0]["upspeed"] = 0
    read_again(shell)

    shell.press_key("3")

    assert "Peak" not in screen(shell)


# -- the names ----------------------------------------------------------------

_LONG_HOSTS = ("tracker.linuxiso.example", "audio.commons.example")
_SHORT_HOSTS = ("linux.example", "audio.example")


def _named(first: str, second: str) -> Shell:
    """Two trackers under these names, the second refusing two torrents."""
    library = (
        (f"https://{first}/announce", _WORKING),
        (f"https://{second}/announce", _REFUSED),
        (f"https://{second}/announce", _REFUSED),
    )
    return shell_with(client_of(library))


@pytest.mark.parametrize(("width", "height"), [(80, 24), *SIZES])
def test_a_long_tracker_name_takes_the_room_the_state_leaves(
    width: int, height: int
) -> None:
    long, short = _named(*_LONG_HOSTS), _named(*_SHORT_HOSTS)
    title = screen(long, width, height).splitlines()[4]
    before = screen(short, width, height).splitlines()[4]
    start = before.index("Torrents")
    # The counts end where their title does, and are at most three cells.
    counts = start + len("Torrents") - 3

    assert title[start:] == before[start:]
    for name, other in zip(_LONG_HOSTS, _SHORT_HOSTS, strict=True):
        row = _row(long, name, width, height)
        assert row[counts:] == _row(short, other, width, height)[counts:]
    assert re.search(r"Working  +1 ", _row(long, _LONG_HOSTS[0], width, height))
    row = _row(long, _LONG_HOSTS[1], width, height)
    assert re.search(r"2 unregistered  +2 ", row)


@pytest.mark.parametrize(
    ("width", "height", "state"),
    [(80, 24, 28), (120, 36, 25), (160, 45, 37), (260, 80, 67)],
)
def test_short_tracker_names_leave_the_state_where_it_was(
    width: int, height: int, state: int
) -> None:
    lines = screen(_named(*_SHORT_HOSTS), width, height).splitlines()

    assert lines[4].index("State") == state


_TOO_LONG = f"https://{'very-long-tracker-name-' * 3}.example/announce"


@pytest.mark.parametrize(
    ("width", "height", "answer", "torrents", "said"),
    [
        (width, height, answer, torrents, said)
        for width, height in [(80, 24), (120, 36), (160, 45)]
        for answer, torrents, said in [
            (_WORKING, 1, "Working"),
            (_REFUSED, 2, "2 unregistered"),
            (_REFUSED, 500, "500 unregistered"),
        ]
        # The small State column cuts the longest words whatever the name.
        if width > 80 or torrents < 500
    ],
)
def test_a_name_longer_than_the_room_leaves_state_and_counts_whole(
    width: int,
    height: int,
    answer: dict[str, Any],
    torrents: int,
    said: str,
) -> None:
    shell = shell_with(client_of(((_TOO_LONG, answer),) * torrents))

    lines = screen(shell, width, height).splitlines()

    assert re.search(r"Name +State ↓ +Torrents", lines[4])
    row = next(line for line in lines if "very-long" in line)
    assert re.search(f"…  .*{said}  +{torrents} ", row)
    # One cell under the Torrents title at most.
    assert row.index(said) + len(said) <= lines[4].index("Torrents") + 1


@pytest.mark.parametrize(("width", "height"), [(80, 24), (120, 36), (160, 45)])
def test_the_arrow_of_a_sort_by_torrents_counts_as_its_title(
    width: int, height: int
) -> None:
    shell = shell_with(client_of(((_TOO_LONG, _REFUSED),) * 2))
    screen(shell, width, height)
    shell.press_key("right")

    lines = screen(shell, width, height).splitlines()

    title = re.search(r"↓ Torrents|Torrents ↓", lines[4])
    assert title is not None
    row = next(line for line in lines if "very-long" in line)
    said = "2 unregistered"
    assert re.search(f"…  .*{said}  +2 ", row)
    assert row.index(said) + len(said) <= title.start() + 1


def test_ten_thousand_torrents_keep_two_cells_after_the_state() -> None:
    # A count of six cells, on a server that lists trackers with torrents.
    library = ((_TOO_LONG, _REFUSED),) * 2 + ((_TOO_LONG, _WORKING),) * 9_998
    client = client_of(
        library, include_trackers_supported=True, api_version="2.11.4"
    )

    lines = screen(shell_with(client), 120, 36).splitlines()

    row = next(line for line in lines if "very-long" in line)
    assert re.search(r"2 unregistered  +10\s000 ", row)

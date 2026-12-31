from __future__ import annotations

import json
import re
import string
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from qbit_core.features.history import (
    Bucket,
    HistoryEvent,
    LibraryReading,
    RecordedHistory,
    RecorderState,
    Silence,
    advance,
    library_reading,
)
from qbit_core.features.torrent_import import (
    apply_torrent_import,
    plan_torrent_import,
)
from qbit_core.features.torrents import (
    PartialDeleteError,
    TorrentBulkAction,
    apply_bulk_torrent_action,
    plan_bulk_torrent_action,
)
from qbit_core.features.trackers import (
    apply_tracker_removal,
    plan_tracker_removal,
)
from qbit_core.features.undo import (
    ChangeRecord,
    LeftUnchanged,
    RecordedTorrent,
    UndoPlan,
    ValueChange,
    is_recordable_text,
)
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.inspection import select_and_inspect
from qbit_core.shared.selection import SelectionRequest, TorrentFilter
from qbit_core.shared.torrent_states import build_torrent_snapshot
from qbit_ops import changes_store
from qbit_ops.changes_store import (
    JournalEntry,
    instance_keys,
    mark_undone,
    record_and_apply,
)
from qbit_ops.history_store import Visit, history_path, load_history
from qbit_ops.tui import state as tui_state
from qbit_ops.tui.canvas.frame import width_of, wrapped
from qbit_ops.tui.canvas.pages import history_data
from qbit_ops.tui.canvas.pages.history import HistoryPage
from qbit_ops.tui.canvas.pages.history_data import (
    Fact,
    Kind,
    Said,
    amount,
    facts_of,
    fitted,
    left_behind,
    preview_of,
    report_of,
    shown_facts,
    sums_of,
    totals_of,
)
from qbit_ops.tui.canvas.pages.torrents import TorrentsPage
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.windows.help import keys_of
from qbit_ops.tui.data import Reading, read_changes
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import FreshUndoPlan, TuiController
from tests.canvas_library import (
    HOST,
    library_client,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.integration._bencode import bencode
from tests.support import FakeQbitClient
from tests.test_tui_canvas_add import Later
from tests.test_undo import (
    KEYED_TRACKER,
    OTHER_TRACKER,
    PUBLIC_TRACKER,
    LiveClient,
    tracked,
)

_GIB = 1024**3
_TODAY = date.today()
_HASH = f"{1:040x}"


def _ago(days: int) -> date:
    return _TODAY - timedelta(days=days)


def _at(days: int, hour: int = 12, minute: int = 0) -> int:
    """A moment of the day `days` ago, on the machine's clock."""
    day = _ago(days)
    moment = datetime(day.year, day.month, day.day, hour, minute)
    return int(moment.timestamp())


def _recorded(**sent: int) -> RecordedHistory:
    """A history with `d<days ago>=<GiB sent>`."""
    return RecordedHistory(
        days={
            _ago(int(name[1:])): Bucket(sent=size * _GIB, received=_GIB)
            for name, size in sent.items()
        }
    )


def _arrived(days: int, name: str, hour: int = 12) -> HistoryEvent:
    return HistoryEvent(at=_at(days, hour), kind="arrived", subject=name)


def _silent(days: int, host: str, torrents: int = 0) -> HistoryEvent:
    return HistoryEvent(
        at=_at(days, 10),
        kind="tracker_silent",
        subject=host,
        torrents=torrents,
    )


def _moved(days: int, name: str = "example-1.iso") -> JournalEntry:
    """A change of category, as the journal keeps it."""
    change = ValueChange("category", "isos", "linux")
    return JournalEntry(
        id=f"change-{days}",
        at=datetime.fromtimestamp(_at(days, 9)).astimezone().isoformat(),
        path=Path("unused"),
        state="applied",
        record=ChangeRecord(
            action=MutationOperation.TORRENTS_CATEGORY_SET.value,
            torrents=(RecordedTorrent(_HASH, name, (change,)),),
            count=1,
        ),
    )


def _events() -> RecordedHistory:
    """A tracker silent 3 days ago, one arrival of the library yesterday."""
    history = _recorded(d0=4, d1=2, d5=1)
    history.events = [
        _silent(3, "tracker.example", torrents=12),
        HistoryEvent(
            at=_at(3, 11),
            kind="tracker_back",
            subject="tracker.example",
            seconds=3600,
        ),
        _arrived(1, "example-1.iso"),
    ]
    return history


def _shell(history: RecordedHistory, *changes: JournalEntry) -> Shell:
    added = torrent(1, added_on=_at(1), size=3 * _GIB)
    shell = shell_on(library_client(torrents=[torrent(2), added]))
    state = shell.stage.controller.state
    state.history = Reading(history)
    state.changes = Reading(changes)
    state.history_recording = True
    shell.press_key("5")
    return shell


def _page(shell: Shell) -> HistoryPage:
    assert isinstance(shell.page, HistoryPage)
    return shell.page


def _current(shell: Shell) -> Fact:
    screen(shell)
    fact = _page(shell)._current
    assert fact is not None
    return fact


def _facts(history: RecordedHistory, *changes: JournalEntry) -> list[Fact]:
    report = report_of(history, _TODAY)
    return list(facts_of(report, history.state, changes, (), time.time()))


# -- the days ----------------------------------------------------------------


@pytest.mark.parametrize("size", [(120, 36), (160, 45), (240, 70)])
def test_a_day_nothing_read_is_not_a_day_at_zero(
    size: tuple[int, int],
) -> None:
    shell = _shell(_recorded(d1=0, d2=5))

    image = screen(shell, *size)
    rows = image.split("\n")[5:12]
    signs = "".join(row[5:] for row in rows)

    wide = max(2, min(4, (size[0] - 8) // 53)) - 1
    assert signs.count("○") == wide
    assert signs.count("·") == 362 * wide
    assert "· unknown  ○ nothing" in image


def test_the_day_chosen_says_what_it_moved() -> None:
    shell = _shell(_recorded(d0=8, d1=0))

    today = screen(shell)
    shell.press_key("left")
    yesterday = screen(shell)
    shell.press_key("left")
    before = screen(shell)

    assert "Today" in today and "Buffer gained" in today
    assert "Yesterday" in yesterday and "Buffer spent" in yesterday
    assert "Unknown: qbit-ops was not recording." in before


def test_only_the_figure_of_the_sum_is_bold() -> None:
    shell = _shell(_recorded(d0=8, d1=0))

    frame = shell.draw(160, 45)

    bold = {
        label: next(
            "".join(cell.glyph for cell in row if cell.bold)
            for row, line in zip(
                frame.rows, frame.text().split("\n"), strict=True
            )
            if label in line
        )
        for label in ("Sent ", "Buffer gained")
    }
    assert not any(glyph.isdigit() for glyph in bold["Sent "])
    assert any(glyph.isdigit() for glyph in bold["Buffer gained"])


def test_the_arrows_stop_at_the_ends_of_the_year() -> None:
    shell = _shell(_recorded(d0=8))
    page = _page(shell)

    shell.press_key("right")
    assert page._chosen == _TODAY
    for _ in range(366):
        shell.press_key("left")
    assert page._chosen == _ago(364)
    shell.press_key("escape")
    assert page._chosen == _TODAY


def test_a_day_can_be_clicked() -> None:
    shell = _shell(_recorded(d3=8))
    wanted = _ago(3)
    row = screen(shell).split("\n")[5 + wanted.weekday()]
    column = next(x for x in range(5, 120) if row[x] not in " ·○•")

    shell.press(column, 5 + wanted.weekday())

    assert _page(shell)._chosen == wanted


def test_a_history_of_nothing_says_nothing_is_known() -> None:
    shell = _shell(RecordedHistory())

    image = screen(shell)

    assert "Sent unknown" in image
    assert "Days Known 0 of 365" in image
    assert "Best Day" not in image


def test_a_partial_day_says_so() -> None:
    history = _recorded(d0=2)
    history.away[(_ago(1), _ago(0))] = Bucket(sent=_GIB, received=0)

    image = screen(_shell(history))

    assert "Only part of this day was read." in image


def test_a_day_read_for_a_minute_says_so() -> None:
    history = _recorded(d0=2, d1=2)
    history.first = _ago(1)
    shell = _shell(history)

    today = screen(shell)
    shell.press_key("left")
    yesterday = screen(shell)

    assert "Only part of this day was read." not in today
    assert "Only part of this day was read." in yesterday


@pytest.mark.parametrize(("today", "best"), [(1, "≥ 2.0 GiB"), (3, "3.0 GiB")])
def test_a_best_day_read_in_part_is_a_least(today: int, best: str) -> None:
    history = _recorded(d0=today, d1=2)
    history.first = _ago(1)

    said = screen(_shell(history), 160, 45)

    assert f"Best Day {best}," in said


@pytest.mark.parametrize(
    ("recording", "failure", "said"),
    [
        (False, None, "Keep History is off"),
        (True, "the file is damaged", "the file is damaged"),
    ],
)
def test_what_stops_the_days_is_said(
    recording: bool, failure: str | None, said: str
) -> None:
    shell = _shell(_recorded(d0=8))
    state = shell.stage.controller.state
    state.history_recording = recording
    state.history = Reading(state.history.value, failure)

    assert said in screen(shell)


def test_the_changes_stay_when_the_history_cannot_be_read() -> None:
    shell = _shell(RecordedHistory(), _moved(0))
    shell.stage.controller.state.history = Reading(None, "\x1b[2Jdamaged")

    image = screen(shell)

    assert "The history can't be read" in image
    assert "\x1b" not in image
    assert "Moved example-1.iso to linux" in image


def test_a_change_journal_that_cannot_be_read_is_said() -> None:
    shell = _shell(RecordedHistory())
    shell.stage.controller.state.changes = Reading((), "permission denied")

    assert "The changes can't be read: permission denied" in screen(shell)


def test_nothing_is_drawn_before_the_history_is_read() -> None:
    shell = _shell(RecordedHistory())
    shell.stage.controller.state.history = Reading(None)

    assert "Days Known" not in screen(shell)
    assert not _page(shell).press_key("left")


# -- the facts ---------------------------------------------------------------


def test_a_silence_that_ended_is_one_fact_told_where_it_began() -> None:
    [fact, *_] = [
        fact for fact in _facts(_events()) if fact.kind is Kind.PROBLEM
    ]

    assert fact.text == "tracker.example did not answer for 1 hour"
    assert (fact.day, fact.clock) == (_ago(3), "10:00")
    assert (fact.target, fact.line) == ("Trackers", "tracker.example")
    assert dict(fact.figures) == {"Lasted": "1 hour", "Back At": "11:00"}
    assert len(_facts(_events())) == 2


def _still_silent(heard: int | None) -> RecordedHistory:
    """A tracker silent since 10:00 today, last heard answering at `heard`."""
    history = RecordedHistory(events=[_silent(0, "tracker.example")])
    silence = Silence(since=_at(0, 10), last=_at(0, 11))
    history.state = RecorderState(
        seen_at=_at(0, 11),
        silent_trackers={"tracker.example": silence},
        answered={} if heard is None else {"tracker.example": heard},
    )
    return history


def test_a_silence_still_going_says_so() -> None:
    [fact] = _facts(_still_silent(_at(0, 9, 58)))

    assert fact.text == "tracker.example stopped answering"
    assert fact.phrase == "It still does not answer."
    assert "Lasting" in dict(fact.figures)


@pytest.mark.parametrize(
    "heard", [None, _at(0, 8)], ids=["never heard", "heard before a gap"]
)
def test_a_silence_whose_start_was_not_seen_has_no_length(
    heard: int | None,
) -> None:
    shell = _shell(_still_silent(heard))

    frame = shell.draw(120, 36)

    fact = _page(shell)._current
    assert fact is not None
    assert "Lasting" not in dict(fact.figures)
    unseen = "It still does not answer. qbit-ops did not see it stop."
    assert fact.phrase == unseen
    # Still a problem of now, and coloured as one.
    ((row, column),) = [
        (row, line.index(fact.phrase[:12]))
        for row, line in zip(frame.rows, frame.text().split("\n"), strict=True)
        if fact.phrase[:12] in line
    ]
    assert row[column].ink == frame.palette.warning


@pytest.mark.parametrize(
    ("answered", "seen"),
    [(_at(0, 9, 58), True), (_at(0, 8), False)],
    ids=["seen stopping", "found silent after a gap"],
)
def test_a_silence_of_qbittorrent_has_a_length_when_seen_from_its_start(
    answered: int, seen: bool
) -> None:
    history = RecordedHistory()
    for at, torrents in (
        (answered, ()),
        (_at(0, 10), None),
        (_at(0, 11), None),
    ):
        moment = datetime.fromtimestamp(at).astimezone()
        step = advance(history.state, LibraryReading(moment, torrents))
        history.state = step.state
        history.events += step.events

    [fact] = _facts(history)

    assert ("Lasting" in dict(fact.figures)) is seen
    unseen = "It still does not answer. qbit-ops did not see it stop."
    assert (fact.phrase == unseen) is not seen


def test_arrivals_of_a_day_take_one_line_in_the_first_view_only() -> None:
    history = RecordedHistory(
        events=[_arrived(2, "one", 8), _arrived(2, "two", 9)]
    )
    facts = _facts(history)

    [together] = shown_facts(facts, 0)
    alone = shown_facts(facts, 1)

    assert together.text == "2 torrents arrived"
    assert [fact.text for fact in alone] == ["two", "one"]


@pytest.mark.parametrize(
    ("size", "said"), [(2 * _GIB, "3.0 GiB"), (0, ""), (-1, "")]
)
def test_arrivals_with_one_of_unknown_size_say_no_size(
    size: int, said: str
) -> None:
    library = [
        build_torrent_snapshot(torrent(number, size=one, added_on=_at(2)))
        for number, one in ((1, _GIB), (2, size))
    ]
    history = RecordedHistory(events=[_arrived(2, t.name) for t in library])

    found = facts_of(report_of(history, _TODAY), None, (), library, time.time())
    [together] = shown_facts(list(found), 0)

    assert together.value == said
    assert dict(together.figures).get("Size", "") == said
    assert together.target == "Torrents"


def test_an_event_of_a_kind_the_page_does_not_know_is_left_out() -> None:
    history = RecordedHistory(
        events=[
            HistoryEvent(at=_at(0, 9), kind="brand_new", subject="gone.iso"),
            HistoryEvent(
                at=_at(0, 10),
                kind="brand_new_back",
                subject="gone.iso",
                seconds=60,
            ),
            _arrived(0, "example-1.iso"),
        ]
    )

    image = screen(_shell(history))

    assert [fact.text for fact in _facts(history)] == ["example-1.iso"]
    assert "example-1.iso" in image
    assert "gone.iso" not in image


def test_a_change_of_the_journal_says_what_it_did() -> None:
    [fact] = _facts(RecordedHistory(), _moved(2))

    assert fact.text == "Moved example-1.iso to linux"
    assert fact.day == _ago(2)
    assert ("Category", "isos → linux") in fact.figures


def test_up_and_down_go_from_fact_to_fact_over_the_empty_days() -> None:
    shell = _shell(_events(), _moved(5))
    page = _page(shell)

    assert not _current(shell).clock
    shell.press_key("down")
    assert page._chosen == _ago(1)
    shell.press_key("down")
    assert page._chosen == _ago(3)
    assert "did not answer" in _current(shell).text
    shell.press_key("down")
    assert page._chosen == _ago(5)
    shell.press_key("up")
    assert page._chosen == _ago(3)


def test_a_chosen_day_with_nothing_keeps_a_line() -> None:
    shell = _shell(_events())

    shell.press_key("left")
    shell.press_key("left")
    image = screen(shell)

    assert _current(shell).day == _ago(2)
    assert "Nothing recorded that day" in image
    assert "qbit-ops was not recording, or nothing happened." in image


def test_another_view_keeps_the_day_chosen_by_hand() -> None:
    shell = _shell(_events(), _moved(5))
    page = _page(shell)
    for _ in range(4):
        shell.press_key("left")

    shell.press_key("tab")  # arrivals: none that old, so the oldest one
    assert page._chosen == _ago(1)
    shell.press_key("tab")  # changes
    assert page._chosen == _ago(5)
    shell.press_key("tab")  # problems
    assert page._chosen == _ago(3)
    shell.press_key("tab")
    assert page._chosen == _ago(4)


def test_a_click_on_a_view_and_on_a_fact_choose_them() -> None:
    shell = _shell(_events())
    rows = screen(shell).split("\n")
    y = next(n for n, row in enumerate(rows) if "did not answer" in row)

    shell.press(30, y)
    assert _page(shell)._chosen == _ago(3)

    shell.press(rows[2].index("Problems"), 2)
    assert "example-1.iso" not in screen(shell)


def test_an_arrival_still_there_shows_its_size_and_its_ratio() -> None:
    shell = _shell(_events())
    shell.press_key("down")

    image = screen(shell, 160, 45).split("\n")

    [line] = [row for row in image[17:-9] if "example-1.iso" in row]
    assert line.rstrip().endswith("3.0 GiB")
    [titles] = [n for n, row in enumerate(image) if "Ratio" in row]
    assert "Size" in image[titles] and "Category" in image[titles]
    assert "3.0 GiB" in image[titles + 1]


def test_the_figures_of_the_frame_set_their_unit_back() -> None:
    history = _events()
    added = torrent(1, added_on=_at(1), size=3 * _GIB, category="2024 films")
    shell = shell_on(library_client(torrents=[added]))
    shell.stage.controller.state.history = Reading(history)
    shell.press_key("5")
    shell.press_key("down")

    frame = shell.draw(160, 45)

    palette = shell.stage.palette
    lines = frame.text().split("\n")
    [titles] = [n for n, line in enumerate(lines) if "Ratio" in line]
    row, line = frame.rows[titles + 1], lines[titles + 1]
    number, unit = row[line.index("3.0 GiB")], row[line.index("GiB")]
    assert (number.ink, number.bold) == (palette.text, True)
    assert (unit.ink, unit.bold) == (palette.faint, False)
    # A name is not a measure, whatever it starts with.
    assert row[line.index("films")].ink == palette.text


def test_enter_opens_the_torrent_of_an_arrival() -> None:
    shell = _shell(_events())
    shell.press_key("down")
    assert "enter Torrents" in screen(shell)

    shell.press_key("enter")

    assert isinstance(shell.page, TorrentsPage)
    assert shell.page._listing.current == _HASH


def test_enter_opens_the_trackers_of_a_silence() -> None:
    shell = _shell(_events())
    shell.press_key("down")
    shell.press_key("down")
    assert "enter Trackers" in screen(shell)

    shell.press_key("enter")

    assert shell.page.title == "Trackers"


@pytest.mark.parametrize(
    "key",
    [
        *("up", "down", "pageup", "pagedown", "home", "end"),
        *("left", "right", "tab", "shift+tab", "escape", "enter"),
    ],
)
def test_every_key_of_the_page_acts(key: str) -> None:
    shell = _shell(_events(), _moved(5))
    for opened in ("down", "down"):
        shell.press_key(opened)
    before = screen(shell)
    if key in ("end", "pagedown"):
        shell.press_key("home")
        before = screen(shell)

    shell.press_key(key)

    assert screen(shell) != before


def test_the_help_lists_the_keys_of_the_history_in_their_order() -> None:
    shell = _shell(_events())
    shell.press_key("?")

    rows = screen(shell).split("\n")

    [top] = [n for n, row in enumerate(rows) if "On This Tab" in row]
    left, right = map(rows[top].index, ("On This Tab", "Everywhere"))
    said = [row[left:right].strip() for row in rows[top + 2 : top + 12]]
    wanted = [
        *("Move +↑ ↓ pgup pgdn home end", "Day Before, After +← →"),
        *("Next View +tab", "Previous View +shift tab"),
        *("Show in Torrents +enter", "Today +esc"),
        *("", "Undo This Change +u", "", ""),
    ]
    for line, pattern in zip(said, wanted, strict=True):
        assert re.fullmatch(pattern, line), (line, pattern)


_MOVES = ("up", "down", "pageup", "pagedown", "home", "end")
_SPELLED = {
    "↑ ↓ pgup pgdn home end": _MOVES,
    "← →": ("left", "right"),
    "shift tab": ("shift+tab",),
    "esc": ("escape",),
}


def test_a_key_is_listed_when_it_acts() -> None:
    listed = {
        key
        for entry in keys_of(_page(_shell(_events())))
        if entry
        for key in _SPELLED.get(entry[1], (entry[1],))
    }
    named = (*_MOVES, "left", "right", "tab", "shift+tab", "enter")
    others = ("escape", "space", "backspace", "delete", "ctrl+r", "ctrl+a")
    acting: set[str] = set()
    shell: Shell | None = None
    for key in (*string.printable.strip(), *named, *others):
        if shell is None:
            shell = _shell(_events(), _moved(5))
            for opened in ("down", "down", "down"):  # to the change
                shell.press_key(opened)
        if _page(shell).press_key(key):
            acting.add(key)
            shell = None

    assert acting == listed


def test_the_footer_announces_enter_and_escape_only_when_they_act() -> None:
    shell = _shell(_events())

    footer = screen(shell).split("\n")[-1]

    assert "↑↓ Move" in footer and "View" in footer
    assert "enter" not in footer and "esc" not in footer


@pytest.mark.parametrize("view", range(4))
def test_names_from_elsewhere_are_shown_without_controls(view: int) -> None:
    hostile = "\x1b[2J\x07bad‮name"
    history = RecordedHistory(
        events=[
            _arrived(0, hostile),
            _arrived(0, f"{hostile} too"),
            _silent(0, hostile, torrents=1),
            HistoryEvent(at=_at(0), kind="unregistered", subject=hostile),
            HistoryEvent(
                at=_at(0),
                kind="unregistered",
                subject=hostile,
                host=hostile,
                size=1,
            ),
        ]
    )
    shell = _shell(history, _moved(0, hostile))
    for _ in range(view):
        shell.press_key("tab")

    images = []
    for _ in range(5):
        images.append(screen(shell))
        shell.press_key("down")

    assert not {"\x1b", "\x07", "‮"} & set("".join(images))


def _refused(number: int, host: str, size: int | None) -> HistoryEvent:
    return HistoryEvent(
        at=_at(1),
        kind="unregistered",
        subject=f"example-{number}.iso",
        torrents=1,
        host=host,
        size=size,
    )


def test_each_tracker_says_how_many_it_no_longer_knows_and_their_size() -> None:
    facts = _facts(
        RecordedHistory(
            events=[
                _refused(1, "one.example", _GIB),
                _refused(2, "two.example", 5 * _GIB),
                _refused(3, "one.example", 2 * _GIB),
            ]
        )
    )

    said = {fact.text: fact for fact in facts}
    assert sorted(said) == [
        "one.example no longer knows 2 torrents",
        "two.example no longer knows 1 torrent",
    ]
    one = said["one.example no longer knows 2 torrents"]
    assert one.value == "3.0 GiB"
    assert one.figures == (("Torrents", "2"), ("Size", "3.0 GiB"))
    assert "example-1.iso" not in one.phrase
    assert said["two.example no longer knows 1 torrent"].phrase == (
        "example-2.iso"
    )


@pytest.mark.parametrize("host", ["one.example", ""])
def test_a_size_that_is_not_all_known_is_not_said(host: str) -> None:
    (fact,) = _facts(
        RecordedHistory(
            events=[_refused(1, host, _GIB), _refused(2, host, None)]
        )
    )

    assert fact.value == ""
    assert fact.figures == (("Torrents", "2"),)


def test_refused_torrents_without_a_host_are_named() -> None:
    (fact,) = _facts(
        RecordedHistory(events=[_refused(1, "", _GIB), _refused(2, "", _GIB)])
    )

    assert fact.text == "2 torrents are no longer registered"
    assert fact.phrase == "example-1.iso, example-2.iso"


def _new_lines(shell: Shell) -> list[str]:
    lines = screen(shell).splitlines()
    return [line for line in lines if re.search(r" new\b", line)]


def _two_arrivals() -> RecordedHistory:
    return RecordedHistory(
        events=[_arrived(3, "example-old.iso"), _arrived(1, "example-new.iso")]
    )


def test_a_first_visit_says_nothing_is_new() -> None:
    shell = _shell(_two_arrivals(), _moved(2))

    assert shell.stage.state.history_seen is None
    assert _new_lines(shell) == []


def _visited(at: int) -> Visit:
    return Visit(at, at, at)


def test_what_came_after_the_last_visit_is_new_in_the_first_view_only() -> None:
    shell = _shell(_two_arrivals(), _moved(2))
    shell.stage.state.history_seen = _visited(_at(2, 10))

    (line,) = _new_lines(shell)
    assert "example-new.iso" in line

    shell.press_key("5")
    assert len(_new_lines(shell)) == 1, "the same tab again leaves nothing"
    shell.press_key("tab")
    assert _new_lines(shell) == []


def test_new_leaves_room_for_itself_on_a_long_line() -> None:
    name = "example-" + "x" * 200
    shell = _shell(RecordedHistory(events=[_arrived(1, name)]))
    shell.stage.state.history_seen = _visited(_at(2))

    (line,) = _new_lines(shell)

    assert "… " in line


def _and_now(history: RecordedHistory, name: str, later: int) -> None:
    """`name` arrives `later` seconds from now, on a history read again."""
    at = int(time.time()) + later
    event = HistoryEvent(at=at, kind="arrived", subject=name)
    history.events = [*history.events, event]


def test_a_fact_read_while_watched_is_not_new_next_time() -> None:
    history = _two_arrivals()
    shell = _shell(history)
    screen(shell)
    _and_now(history, "example-watched.iso", 0)
    shell.stage.state.history = Reading(history)
    screen(shell)

    shell.press_key("1")
    shell.press_key("5")

    assert _new_lines(shell) == []


def test_a_fact_that_came_unread_is_new_next_time() -> None:
    history = _two_arrivals()
    shell = _shell(history)
    screen(shell)

    shell.press_key("1")
    _and_now(history, "example-unread.iso", 5)
    shell.stage.state.history = Reading(history)
    shell.press_key("5")

    (line,) = _new_lines(shell)
    assert "example-unread.iso" in line


def _read_to(counted: int, seen: int, *events: HistoryEvent) -> RecordedHistory:
    """A history whose last readings were at `counted` and `seen`."""
    state = RecorderState(seen_at=seen, counted_at=counted)
    return RecordedHistory(events=list(events), state=state)


def _arrival_at(at: int, name: str) -> HistoryEvent:
    return HistoryEvent(at=at, kind="arrived", subject=name)


@pytest.mark.parametrize(
    "unanswered", [0, 50], ids=["answering", "library-unanswered-since"]
)
def test_an_arrival_recorded_after_leaving_and_dated_before_is_new(
    unanswered: int,
) -> None:
    read = int(time.time()) - 60
    old = _arrived(1, "example-old.iso")
    shell = _shell(_read_to(read, read + unanswered, old))
    screen(shell)

    shell.press_key("1")
    # Found by the next reading, dated by its addition: before we left.
    late = _arrival_at(read + 30, "example-late.iso")
    now = int(time.time())
    shell.stage.state.history = Reading(_read_to(now, now, old, late))
    shell.press_key("5")

    (line,) = _new_lines(shell)
    assert "example-late.iso" in line


def _journal_read_before(
    monkeypatch: pytest.MonkeyPatch,
    client: LiveClient,
    seconds: int,
    history: RecordedHistory | None = None,
) -> Shell:
    """The History tab, its journal read `seconds` ago."""
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() - seconds)
    shell = shell_on(client)
    controller = shell.stage.controller
    controller.state.history = Reading(history or RecordedHistory())
    controller.apply_changes(controller.collect_changes())
    monkeypatch.setattr(time, "time", real)
    shell.press_key("5")
    return shell


@pytest.mark.usefixtures("journal")
def test_a_change_made_before_the_journal_is_read_again_is_new(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _live()
    shell = _journal_read_before(monkeypatch, client, 10)
    controller = shell.stage.controller

    _changed(client)
    # A refresh reads the facts again, the journal not yet.
    controller.state.history = Reading(RecordedHistory())
    screen(shell)
    shell.press_key("1")
    controller.apply_changes(controller.collect_changes())
    shell.press_key("5")

    assert len(_new_lines(shell)) == 1


@pytest.mark.usefixtures("journal")
def test_what_the_history_showed_is_not_new_again_for_an_older_journal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = int(time.time())
    history = _read_to(
        now - 20,
        now - 10,
        _arrival_at(now - 20, "example-shown.iso"),
        HistoryEvent(at=now - 10, kind="instance_silent", subject=""),
    )
    shell = _journal_read_before(monkeypatch, _live(), 100, history)
    screen(shell)

    shell.press_key("1")
    shell.press_key("5")

    assert "example-shown.iso" in screen(shell)
    assert _new_lines(shell) == []


@pytest.mark.usefixtures("journal")
def test_a_change_newer_than_the_history_is_not_new_again() -> None:
    client = _live()
    _changed(client)
    read = int(time.time()) - 100
    shell = shell_on(client)
    controller = shell.stage.controller
    controller.state.history = Reading(_read_to(read, read))
    controller.apply_changes(controller.collect_changes())
    shell.press_key("5")
    screen(shell)

    shell.press_key("1")
    shell.press_key("5")

    assert _new_lines(shell) == []


def test_an_emptied_library_still_tells_what_happened() -> None:
    shell = shell_on(library_client(torrents=[]))
    state = shell.stage.controller.state
    state.history = Reading(_events())
    state.history_recording = True
    shell.press_key("5")

    image = screen(shell)

    assert "did not answer for 1 hour" in image
    assert "example-1.iso" in image


def test_the_facts_are_read_for_the_tab_shown_and_not_again_for_a_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads: list[int] = []

    def counting(*args: Any) -> tuple[Fact, ...]:
        reads.append(1)
        return facts_of(*args)

    monkeypatch.setattr(history_data, "facts_of", counting)
    shell = shell_on(library_client(torrents=[torrent(1)]))
    state = shell.stage.controller.state
    state.history = Reading(_events())

    def shown(*keys: str) -> int:
        for key in keys:
            shell.press_key(key)
        wait(shell, 0.2)
        screen(shell)
        return len(reads)

    assert shown() == 0
    assert shown("5") == 1
    assert shown("tab") == shown("shift+tab") == 1
    assert shown("tab", "escape") == 1
    assert shown("1") == 1
    state.history = Reading(_events())
    assert shown("5") == 1
    assert shown("1") == 1
    later = _events()
    later.events.append(_arrived(0, "example-2.iso"))
    state.history = Reading(later)
    assert shown() == 1
    assert shown("5") == 2


@pytest.mark.parametrize("events", [300, 1200])
@pytest.mark.parametrize("page", ["5", "2"], ids=["history", "torrents"])
def test_a_refresh_with_nothing_new_reads_no_event(
    page: str, events: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[HistoryEvent] = []

    def counting(event: HistoryEvent, name: str) -> Any:
        if name == "at":
            read.append(event)
        return object.__getattribute__(event, name)

    monkeypatch.setattr(HistoryEvent, "__getattribute__", counting)
    history = _still_silent(_at(0, 9, 58))
    history.events += [
        _arrived(1 + n % 300, f"example-{n}.iso") for n in range(events)
    ]
    shell = _shell(history)
    screen(shell)
    assert len(read) >= events
    shell.press_key(page)
    read.clear()

    shell.stage.controller.refresh()
    wait(shell, 0.1)
    screen(shell)
    # The recorder gives a copy after each reading.
    recorded = replace(history, events=list(history.events))
    shell.stage.controller.state.history = Reading(recorded)
    wait(shell, 0.1)
    screen(shell)

    assert read == []


def test_a_silence_gets_longer_with_nothing_new(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell = _shell(_still_silent(_at(0, 9, 58)))

    def lasting(hours: int) -> str:
        monkeypatch.setattr(time, "time", lambda: _at(0, 10) + hours * 3600.0)
        shell.stage.controller.refresh()
        return dict(_current(shell).figures)["Lasting"]

    assert [lasting(hours) for hours in (2, 3)] == ["2 hours", "3 hours"]

    # Another reading of the same event may say that it is over.
    history = replace(_still_silent(None), state=None)
    shell.stage.controller.state.history = Reading(history)
    assert not _current(shell).ongoing


def _told() -> RecordedHistory:
    """An instance and a tracker silent since 10:00, after two arrivals."""
    since = _at(0, 10)
    history = _recorded(d0=1)
    history.events = [
        _silent(0, "tracker.example"),
        HistoryEvent(at=since, kind="instance_silent"),
        _arrived(1, "example-1.iso"),
        _arrived(1, "example-2.iso"),
    ]
    history.state = RecorderState(
        seen_at=since + 60,
        silent_trackers={"tracker.example": Silence(since, since)},
        silence=Silence(since, since),
        answered={"tracker.example": since - 60},
    )
    return history


def _state(**fields: Any) -> Callable[[RecordedHistory], RecordedHistory]:
    def changed(history: RecordedHistory) -> RecordedHistory:
        assert history.state is not None
        return replace(history, state=replace(history.state, **fields))

    return changed


def _other_arrival(history: RecordedHistory) -> RecordedHistory:
    events = [*history.events]
    events[2] = replace(events[2], subject="other.iso")
    return replace(history, events=events)


_LATER = Silence(_at(0, 10) + 60, _at(0, 10) + 60)


@pytest.mark.parametrize(
    "change",
    [
        _state(silence=None),
        _state(silent_trackers={"tracker.example": _LATER}),
        _state(answered={}),
        _other_arrival,
        {"hash": f"{9:040x}"},
        {"added_on": _at(0)},
        {"size": 7 * _GIB},
    ],
    ids=[
        "the instance answers",
        "the tracker is silent again",
        "its start was not seen",
        "another event",
        "another torrent of that name",
        "added again",
        "another size",
    ],
)
def test_a_page_already_read_shows_what_a_new_one_would(
    change: Callable[[RecordedHistory], RecordedHistory] | dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(time, "time", lambda: float(_at(0, 12)))
    there = [torrent(n, added_on=_at(1), size=n * _GIB) for n in (1, 2)]
    shell = shell_on(library_client(torrents=there))
    state = shell.stage.controller.state
    state.history, state.history_recording = Reading(_told()), True
    state.changes = Reading((_moved(2),))
    shell.press_key("5")

    def every() -> list[str]:
        shell.press_key("escape")
        images = [screen(shell)]
        for _ in range(3):
            shell.press_key("down")
            images.append(screen(shell))
        return images

    before = every()
    if isinstance(change, dict):
        there[0].update(change)
    else:
        state.history = Reading(change(_told()))
    shell.stage.controller.refresh()
    kept = every()
    shell.pages = tuple(
        HistoryPage(shell.stage) if isinstance(page, HistoryPage) else page
        for page in shell.pages
    )

    assert kept != before
    assert kept == every()


def test_an_arrival_shows_its_torrent_as_it_is_now() -> None:
    there = torrent(1, added_on=_at(1), size=3 * _GIB, ratio=1.0)
    shell = shell_on(library_client(torrents=[there]))
    history = RecordedHistory(events=[_arrived(1, "example-1.iso")])
    shell.stage.controller.state.history = Reading(history)
    shell.press_key("5")
    shell.press_key("down")
    figures = [dict(_current(shell).figures)]

    keyed = {"category": "passkey=" + "0a1b2c3d" * 4}
    for changed in (
        {"ratio": 2.5},
        {"size": 5 * _GIB},
        keyed,
        {"name": "other.iso"},
    ):
        there.update(changed)
        shell.stage.controller.refresh()
        figures.append(dict(_current(shell).figures))

    assert figures == [
        {"Size": "3.0 GiB", "Ratio": "1.00", "Category": "none"},
        {"Size": "3.0 GiB", "Ratio": "2.50", "Category": "none"},
        {"Size": "5.0 GiB", "Ratio": "2.50", "Category": "none"},
        {"Size": "5.0 GiB", "Ratio": "2.50", "Category": "<redacted>"},
        {},  # no longer found by the name it arrived under
    ]


# -- undoing -----------------------------------------------------------------


@pytest.fixture
def journal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _live() -> LiveClient:
    client = LiveClient(
        [torrent(1, category="isos"), torrent(2)],
        categories={"isos": {"name": "isos"}, "linux": {"name": "linux"}},
    )
    client.host = HOST  # type: ignore[attr-defined]
    return client


def _changed(client: LiveClient, *, every: bool = False) -> None:
    """A change of category, really applied and so in the journal."""
    plan = plan_bulk_torrent_action(
        client,
        "category_set",
        torrent_hash=None if every else _HASH,
        select_all=every,
        category="linux",
    )
    record_and_apply(
        client,
        MutationOperation.TORRENTS_CATEGORY_SET,
        plan,
        partial(apply_bulk_torrent_action, client, plan),
        warn=pytest.fail,
    )
    client.set_categories.clear()


def _on_the_history(client: LiveClient, **fields: Any) -> Shell:
    """The History tab of `client`, with what its journal holds."""
    shell = shell_on(client, **fields)
    controller = shell.stage.controller
    controller.state.history = Reading(RecordedHistory())
    controller.apply_changes(controller.collect_changes())
    shell.press_key("5")
    return shell


def _with_a_change(**fields: Any) -> tuple[LiveClient, Shell]:
    client = _live()
    _changed(client)
    return client, _on_the_history(client, **fields)


def _read(shell: Shell) -> None:
    """Leave the screen up long enough for a confirmation to light."""
    screen(shell)
    # The delay counts from the next image.
    wait(shell, 0.05)
    screen(shell)
    wait(shell, 0.8)


def _press(shell: Shell, key: str) -> str:
    if key == "enter":
        _read(shell)
    shell.press_key(key)
    wait(shell, 0.2)
    return screen(shell)


@pytest.mark.usefixtures("journal")
def test_u_shows_what_would_be_put_back_and_sends_nothing() -> None:
    client, shell = _with_a_change()
    assert "u Undo" in screen(shell).split("\n")[-1]

    image = _press(shell, "u")

    assert "Category isos: 1 torrent" in image
    assert "example-1.iso" in image
    assert "may move files" in image
    _read(shell)
    assert "enter Undo" in screen(shell).split("\n")[-1]
    _press(shell, "q")
    assert shell.stage.window is not None
    _press(shell, "escape")
    assert shell.stage.window is None
    assert client.set_categories == []


def inside_the_undo_window(said: str) -> list[str]:
    """The lines of the undo window between its sides, from its title."""
    lines = said.split("\n")
    for top, line in enumerate(lines):
        if found := re.search(r"│ +Undo +│", line):
            left, right = found.start(), found.end() - 1
            return [
                one[left + 1 : right]
                for one in lines[top:]
                if one[left : left + 1] == "│"
            ]
    raise AssertionError("no undo window on screen")


@pytest.mark.parametrize("size", [(80, 24), (144, 44)])
@pytest.mark.usefixtures("journal")
def test_the_undo_window_keeps_its_margins_and_one_line_under_its_title(
    size: tuple[int, int],
) -> None:
    _, shell = _with_a_change()
    screen(shell, *size)
    _press(shell, "u")

    title, under, heading, *rest = inside_the_undo_window(screen(shell, *size))

    assert title.strip() == "Undo" and not under.strip()
    # The preview follows its heading, up to the line above the buttons.
    said = rest[: next(k for k, line in enumerate(rest) if not line.strip())]
    assert said
    for line in (heading, *said):
        assert line.startswith("  ") and line.endswith("  ")
    assert not heading.startswith("   ") and not said[0].startswith("   ")


@pytest.mark.usefixtures("journal")
def test_enter_puts_the_change_back_and_the_journal_says_so() -> None:
    client, shell = _with_a_change()

    _press(shell, "u")
    image = _press(shell, "enter")

    assert client.torrents[0]["category"] == "isos"
    assert len(client.set_categories) == 1
    assert shell.stage.window is None
    changes = read_changes(instance_keys(client))
    assert [entry.undone_at is not None for entry in changes] == [False, True]
    assert "Undone since." in image or "Undid a change" in image
    assert "Undone: moved example-1.iso to linux" in image
    assert "u Undo" not in image.split("\n")[-1]
    _press(shell, "u")
    assert shell.stage.window is None


@pytest.mark.usefixtures("journal")
def test_a_partial_undo_counts_what_was_put_back_and_left() -> None:
    client = LiveClient(
        [torrent(number, category="isos") for number in (1, 2, 3)],
        categories={"isos": {"name": "isos"}, "linux": {"name": "linux"}},
    )
    client.host = HOST  # type: ignore[attr-defined]
    _changed(client, every=True)
    client.torrents[1]["category"] = "other"
    del client.torrents[2]
    shell = _on_the_history(client)

    _press(shell, "u")
    image = _press(shell, "enter")

    said = "Partly undone: 1 torrent put back, 1 left as is, 1 no longer there"
    assert said in image
    assert "Undone:" not in image


@pytest.mark.parametrize(
    ("changed", "left", "said"),
    [
        ("a", "a", "1 torrent put back in part"),
        ("ab", "a", "1 torrent put back, 1 put back in part"),
        ("a", "aa", "1 torrent put back in part"),
        ("a", "ab", "1 torrent put back in part, 1 left as is"),
        ("", "a", "0 torrents put back, 1 left as is"),
    ],
)
def test_an_undo_counts_each_torrent_once(
    changed: str, left: str, said: str
) -> None:
    value = ValueChange("category", "isos", "linux")
    plan = UndoPlan(
        changes=tuple(RecordedTorrent(one, one, (value,)) for one in changed),
        left=tuple(LeftUnchanged(one, one, "changed since") for one in left),
        gone=(),
        already=0,
        scanned=2,
    )
    record = _moved(0).record
    assert record is not None

    assert left_behind(record, plan) == f"Partly undone: {said}"


@pytest.mark.usefixtures("journal")
def test_a_journal_warning_keeps_the_count_of_what_was_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = LiveClient(
        [torrent(number, category="isos") for number in (1, 2)],
        categories={"isos": {"name": "isos"}, "linux": {"name": "linux"}},
    )
    client.host = HOST  # type: ignore[attr-defined]
    _changed(client, every=True)
    client.torrents[1]["category"] = "other"
    shell = _on_the_history(client)

    def fails(**_: object) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(changes_store, "_prune", fails)
    _press(shell, "u")
    image = _press(shell, "enter")

    said = "Partly undone: 1 torrent put back, 1 left as is. The change journal"
    assert said in image


@pytest.mark.usefixtures("journal")
def test_a_value_changed_since_it_was_read_is_not_overwritten() -> None:
    client, shell = _with_a_change()
    _press(shell, "u")
    client.torrents[0]["category"] = "other"

    refused = _press(shell, "enter")

    assert "It changed since it was read, nothing was sent" in refused
    again = _press(shell, "enter")
    assert "Left as is" in again
    assert "Nothing to put back." in again
    assert "enter Undo" not in again.split("\n")[-1]
    _press(shell, "enter")
    assert client.set_categories == []


@pytest.mark.usefixtures("journal")
def test_a_refused_undo_is_said_and_read_again_before_a_second_try() -> None:
    client, shell = _with_a_change()
    client.set_category_error = RuntimeError("no room")
    _press(shell, "u")

    failed = _press(shell, "enter")

    assert "Failed to undo" in failed
    assert "enter Try Again" in failed.split("\n")[-1]
    client.set_category_error = None
    assert "Category isos: 1 torrent" in _press(shell, "enter")
    assert client.torrents[0]["category"] == "linux"
    _press(shell, "enter")
    assert client.torrents[0]["category"] == "isos"


@pytest.mark.usefixtures("journal")
@pytest.mark.parametrize(
    ("leaves", "when"),
    [
        ("esc", "before the call"),
        ("esc", "during the reading"),
        ("quit", "during the reading"),
    ],
)
def test_an_undo_given_up_before_it_is_sent_stays_unsent(
    leaves: str, when: str
) -> None:
    later, quitting = Later(), list[str]()
    client, shell = _with_a_change(run=later, leaving=lambda: bool(quitting))
    shell.press_key("u")
    wait(shell, 0.2)
    later.end()
    _read(shell)
    shell.press_key("enter")

    def leave() -> None:
        if leaves == "quit":
            quitting.append(leaves)
        else:
            shell.press_key("escape")

    if when == "before the call":
        leave()
    else:
        read = client.torrents_info

        def leave_and_read(**kwargs: Any) -> Any:
            leave()
            return read(**kwargs)

        client.torrents_info = leave_and_read  # type: ignore[method-assign]
    later.end()

    assert client.set_categories == []
    assert client.torrents[0]["category"] == "linux"


def _changed_by(action: TorrentBulkAction, **asked: Any) -> LiveClient:
    """A client one of whose torrents was really changed by `action`."""
    client = _live()
    client.torrents[0]["tags"] = ""
    plan = plan_bulk_torrent_action(client, action, torrent_hash=_HASH, **asked)
    record_and_apply(
        client,
        MutationOperation(f"torrents_{action}"),
        plan,
        partial(apply_bulk_torrent_action, client, plan),
        warn=pytest.fail,
    )
    return client


def _removed_a_tracker() -> LiveClient:
    client = tracked((PUBLIC_TRACKER, 0), (OTHER_TRACKER, 0))
    client.host = HOST  # type: ignore[attr-defined]
    plan = plan_tracker_removal(
        select_and_inspect(client, SelectionRequest()), PUBLIC_TRACKER
    )
    record_and_apply(
        client,
        MutationOperation.TRACKERS_REMOVE,
        plan,
        partial(apply_tracker_removal, client, plan),
        warn=pytest.fail,
    )
    return client


@pytest.mark.usefixtures("journal")
@pytest.mark.parametrize(
    ("changed", "trackers_too"),
    [
        (partial(_changed_by, "category_set", category="linux"), False),
        (partial(_changed_by, "tag_add", tags=("new",)), False),
        (partial(_changed_by, "throttle", download_limit=1024), False),
        (partial(_changed_by, "throttle", upload_limit=1024), False),
        (partial(_changed_by, "pause"), True),
        (_removed_a_tracker, True),
    ],
    ids=["category", "tag", "download limit", "upload limit", "run", "tracker"],
)
def test_what_an_undo_wrote_is_read_again(
    changed: Callable[[], LiveClient], trackers_too: bool
) -> None:
    client = changed()
    shell = _on_the_history(client)
    controller = shell.stage.controller
    controller.refresh()
    _press(shell, "u")
    _press(shell, "enter")
    assert len(read_changes(instance_keys(client))) == 2
    reads = client.torrents_info_calls

    controller.refresh()

    assert client.torrents_info_calls == reads + 1
    # The list of trackers does not wait its turn when the undo touched it.
    assert controller.trackers_owed is trackers_too


@pytest.mark.usefixtures("journal")
def test_what_a_failed_undo_may_have_written_is_read_again() -> None:
    client = _changed_by("pause")
    shell = _on_the_history(client)
    controller = shell.stage.controller
    controller.refresh()

    def fail_halfway(torrent_hashes: Any) -> None:
        raise RuntimeError("no answer")

    client.torrents_start = fail_halfway  # type: ignore[method-assign]
    _press(shell, "u")
    assert "Failed to undo" in _press(shell, "enter")
    reads = client.torrents_info_calls

    controller.refresh()

    assert client.torrents_info_calls == reads + 1
    assert controller.trackers_owed


@pytest.mark.usefixtures("journal")
def test_a_change_written_while_the_journal_is_read_is_new(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, real = _live(), time.time
    shell = shell_on(client)
    controller = shell.stage.controller
    controller.state.history = Reading(RecordedHistory())
    # The read begins ten seconds before the change and ends after it.
    monkeypatch.setattr(time, "time", lambda: real() - 10)

    def read_then_change(keys: tuple[str, ...]) -> tuple[JournalEntry, ...]:
        entries = read_changes(keys)
        monkeypatch.setattr(time, "time", real)
        _changed(client)
        return entries

    monkeypatch.setattr(tui_state, "read_changes", read_then_change)
    controller.apply_changes(controller.collect_changes())
    monkeypatch.setattr(tui_state, "read_changes", read_changes)
    shell.press_key("5")
    screen(shell)

    shell.press_key("1")
    controller.apply_changes(controller.collect_changes())
    shell.press_key("5")

    assert len(_new_lines(shell)) == 1


@pytest.mark.usefixtures("journal")
def test_an_undo_is_never_sent_to_another_client() -> None:
    first, second = _live(), _live()
    _changed(first)
    # The same values as the first: only the identity tells them apart.
    second.torrents[0]["category"] = "linux"
    clients = iter([first, second])
    controller = TuiController(client_factory=lambda: next(clients), host=HOST)
    controller.refresh()
    [entry] = read_changes(instance_keys(first))
    fresh = controller.collect_undo_plan(entry)
    assert not isinstance(fresh, str)
    controller.reset_connection(HOST)
    controller.collect_instance_lists()

    outcome = controller.apply_undo_plan(fresh, still_wanted=lambda: True)

    assert outcome is None
    assert first.set_categories == second.set_categories == []


@pytest.mark.usefixtures("journal")
def test_an_undo_waits_for_the_listing_of_the_client_it_was_read_from() -> None:
    first, second = _live(), _live()
    _changed(first)
    second.torrents[0]["category"] = "linux"
    clients = iter([first, second])
    controller = TuiController(client_factory=lambda: next(clients), host=HOST)
    controller.refresh()
    [entry] = read_changes(instance_keys(first))
    controller.reset_connection(HOST)
    # Read from the new client, while the screen still lists the old one.
    fresh = controller.collect_undo_plan(entry)
    assert not isinstance(fresh, str)

    outcome = controller.apply_undo_plan(fresh)

    assert outcome is None
    assert first.set_categories == second.set_categories == []


@pytest.mark.usefixtures("journal")
def test_an_undo_that_left_part_of_it_keeps_saying_so() -> None:
    client = _live()
    _changed(client, every=True)
    client.torrents[1]["category"] = "other"
    shell = _on_the_history(client)

    _press(shell, "u")
    image = _press(shell, "enter")

    # The words of the last message differ by their capital.
    assert "partly undone" in image


@pytest.mark.usefixtures("journal")
@pytest.mark.parametrize("meanwhile", ["undone", "rewritten"])
def test_an_entry_that_changed_after_the_preview_sends_nothing(
    meanwhile: str,
) -> None:
    client, shell = _with_a_change()
    _press(shell, "u")
    [entry] = read_changes(instance_keys(client))
    assert entry.record is not None
    if meanwhile == "undone":
        mark_undone(entry, pytest.fail)
    else:
        record = replace(entry.record, kept=("One more note.",))
        changes_store._write(replace(entry, record=record))

    refused = _press(shell, "enter")

    assert "It changed since it was read, nothing was sent" in refused
    assert client.set_categories == []


@pytest.mark.usefixtures("journal")
@pytest.mark.parametrize("why", ["another instance", "already"])
def test_the_entry_is_read_again_when_u_is_pressed(why: str) -> None:
    client, shell = _with_a_change()
    if why == "already":
        [entry] = read_changes(instance_keys(client))
        mark_undone(entry, pytest.fail)
    else:
        client.host = "https://other.example"  # type: ignore[attr-defined]

    image = _press(shell, "u")

    assert why in image.lower()
    assert "enter Undo" not in image.split("\n")[-1]
    _press(shell, "enter")
    assert client.set_categories == []


@pytest.mark.usefixtures("journal")
def test_the_frame_says_a_long_phrase_whole_at_the_smallest_width() -> None:
    client = _removed_a_keyed_tracker()
    [entry] = read_changes(instance_keys(client))
    assert entry.record is not None
    note = " ".join(entry.record.kept)
    shell = _on_the_history(client)

    rows = screen(shell).split("\n")[-7:-3]

    # The columns left of the day under the cursor.
    assert note in " ".join(" ".join(row[2:78] for row in rows).split())
    assert "Torrents" in rows[2]


def test_a_first_row_shorter_than_the_others_gives_up_a_word() -> None:
    assert wrapped("abcdef gh", 8, first=3) == ["", "abcdef", "gh"]
    assert wrapped("ab cdef gh", 8, first=3) == ["ab", "cdef gh"]
    assert wrapped("abcdefghijk", 8, first=3) == ["abc", "defghijk"]


def _in_window(image: str) -> str:
    """What a window says, its rows joined."""
    rows = (row.split("│") for row in image.split("\n"))
    return " ".join(part[1].strip() for part in rows if len(part) > 2)


@pytest.mark.usefixtures("journal")
@pytest.mark.parametrize(
    "error",
    ["Torrent queueing must be enabled for this", "語" * 60],
    ids=["long", "wide"],
)
def test_the_window_says_a_long_error_whole(error: str) -> None:
    client, shell = _with_a_change()
    client.set_category_error = RuntimeError(error)
    _press(shell, "u")

    said = _in_window(_press(shell, "enter"))

    whole = (
        f"Failed to undo: {error}. Run the same undo again to restore the "
        "rest."
    )
    assert whole.replace(" ", "") in said.replace(" ", "")


@pytest.mark.usefixtures("journal")
def test_the_window_says_whole_what_will_not_come_back() -> None:
    client = _added_a_tag("https://x.example/?passkey=UNMISTAKABLE-TAG", "seen")
    shell = _on_the_history(client)

    said = _in_window(_press(shell, "u"))

    assert (
        "1 value(s) that look like an address or a secret are not "
        "recorded: undo will not restore them." in said
    )


def test_every_warning_keeps_its_rows_when_they_do_not_all_fit() -> None:
    wide = "語" * 10
    lines = (
        Said(f"ab {wide} cd", True),
        *(Said(f"name {number}") for number in range(10)),
        Said("last words", True),
    )

    shown = fitted(lines, 8, 9)

    texts = [line.text for line in shown]
    assert len(shown) == 9 and texts[-1] == "…"
    assert max(map(width_of, texts)) <= 8
    warned = "".join(line.text for line in shown[:-1] if line.warns)
    assert warned.replace(" ", "") == f"ab{wide}cdlastwords"


def _as(action: MutationOperation, **fields: object) -> JournalEntry:
    entry = _moved(0)
    assert entry.record is not None
    record = replace(entry.record, action=action.value)
    return replace(entry, record=record, **fields)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("entry", "said"),
    [
        (_as(MutationOperation.TORRENTS_DELETE), "A deletion can't be undone."),
        (_as(MutationOperation.UNDO), "An undo can't be undone."),
        (
            _as(MutationOperation.TORRENTS_CATEGORY_SET, undone_at="2026"),
            "Undone since.",
        ),
        (replace(_moved(0), record=None), "This entry cannot be read."),
    ],
    ids=["deletion", "undo", "undone", "unreadable"],
)
def test_what_cannot_be_undone_does_not_offer_u_and_says_why(
    entry: JournalEntry, said: str
) -> None:
    shell = _shell(RecordedHistory(), entry)

    image = screen(shell)

    assert said in image
    assert "u Undo" not in image.split("\n")[-1]
    assert not _page(shell).press_key("u")
    assert shell.stage.window is None


def test_an_unreadable_change_does_not_wear_the_sign_of_a_success() -> None:
    shell = _shell(RecordedHistory(), replace(_moved(0), record=None))

    rows = screen(shell).split("\n")

    [row] = [row for row in rows if "09:00  " in row]
    assert "! A change that can't be read" in row
    [fact] = _facts(RecordedHistory(), replace(_moved(0), record=None))
    assert fact.kind is Kind.CHANGE


def _removed_a_keyed_tracker() -> LiveClient:
    client = tracked((KEYED_TRACKER, 0))
    client.host = HOST  # type: ignore[attr-defined]
    plan = plan_tracker_removal(
        select_and_inspect(client, SelectionRequest()), "keyed.example.com"
    )
    record_and_apply(
        client,
        MutationOperation.TRACKERS_REMOVE,
        plan,
        partial(apply_tracker_removal, client, plan),
        warn=pytest.fail,
    )
    return client


def _added_a_tag(*tags: str) -> LiveClient:
    client = LiveClient([torrent(1, tags="keep")])
    client.host = HOST  # type: ignore[attr-defined]
    plan = plan_bulk_torrent_action(
        client, "tag_add", torrent_hash=_HASH, tags=tags
    )
    record_and_apply(
        client,
        MutationOperation.TORRENTS_TAG_ADD,
        plan,
        partial(apply_bulk_torrent_action, client, plan),
        warn=pytest.fail,
    )
    return client


@pytest.mark.usefixtures("journal")
@pytest.mark.parametrize(
    ("why", "said"),
    [
        ("keyed tracker", "A tracker URL that may hold a passkey"),
        ("too large", changes_store.TOO_LARGE),
        ("secret tag", "look like an address or a secret are not recorded"),
        ("nothing changed", "Nothing to put back."),
    ],
)
def test_a_change_that_recorded_no_value_does_not_offer_u(
    why: str, said: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if why == "too large":
        monkeypatch.setattr(changes_store, "MAX_ENTRY_BYTES", 200)
        client = _live()
        plan = plan_bulk_torrent_action(
            client, "category_set", torrent_hash=_HASH, category="linux"
        )
        record_and_apply(
            client,
            MutationOperation.TORRENTS_CATEGORY_SET,
            plan,
            partial(apply_bulk_torrent_action, client, plan),
            warn=lambda _: None,
        )
    elif why == "keyed tracker":
        client = _removed_a_keyed_tracker()
    elif why == "secret tag":
        client = _added_a_tag("https://x.example/?passkey=UNMISTAKABLE-TAG")
    else:
        client = _added_a_tag("keep")
    [entry] = read_changes(instance_keys(client))
    shell = _shell(RecordedHistory(), entry)

    image = screen(shell, 240, 70)

    assert said in image
    assert "u Undo" not in image.split("\n")[-1]
    assert not _page(shell).press_key("u")
    assert shell.stage.window is None


_OLD = "https://old.example/announce?passkey=UNMISTAKABLE-OLD"
_NEW = "https://UNMISTAKABLE-USER:x@library.example/UNMISTAKABLE-NEW"


def _replaced(*urls: tuple[str, str], count: int = 0) -> JournalEntry:
    """A replacement of trackers: one torrent for each `(old, new)` pair."""
    torrents = tuple(
        RecordedTorrent(
            f"{number}",
            f"example-{number}.iso",
            (
                (ValueChange("tracker", True, False, key=old, into=new),)
                if old
                else ()
            ),
        )
        for number, (old, new) in enumerate(urls)
    )
    record = ChangeRecord(
        action=MutationOperation.TRACKERS_REPLACE.value,
        torrents=torrents,
        count=count or len(torrents),
    )
    return replace(_moved(0), record=record)


def test_a_replaced_tracker_is_named_by_its_hosts_never_by_its_url() -> None:
    # The second torrent had the new tracker already: nothing was put in.
    shell = _shell(RecordedHistory(), _replaced((_OLD, _NEW), (_OLD, "")))

    image = screen(shell, 160, 45).split("\n")

    assert "UNMISTAKABLE" not in "\n".join(image)
    said = "Replaced old.example with library.example"
    [line] = [row for row in image[17:-9] if said in row]
    assert line.rstrip().endswith("2 torrents")
    assert any(said in row for row in image[-9:])


@pytest.mark.parametrize(
    "entry",
    [
        _replaced((_OLD, ""), (_OLD, "")),
        _replaced((_OLD, _NEW), ("", "")),
        _replaced((_OLD, _NEW), ("https://other.example", _NEW)),
        _replaced((_OLD, _NEW), (_OLD, "https://other.example")),
        _replaced((_OLD, _OLD), (_OLD, _OLD)),
        _replaced(("** [DHT] **", _NEW), ("** [DHT] **", _NEW)),
        _replaced((_OLD, _NEW), (_OLD, _NEW), count=3),
    ],
    ids=[
        "new unknown",
        "one torrent unrecorded",
        "two old hosts",
        "two new hosts",
        "same host",
        "not a host",
        "list cut short",
    ],
)
def test_a_replacement_without_both_hosts_keeps_its_count(
    entry: JournalEntry,
) -> None:
    assert entry.record is not None
    [fact] = _facts(RecordedHistory(), entry)

    assert fact.text == f"Replaced a tracker on {entry.record.count} torrents"
    assert fact.value == ""


@pytest.mark.parametrize(
    ("kept", "word"), [((), "undone"), (("Some left.",), "partly undone")]
)
def test_an_undone_change_says_so_at_the_end_of_its_line(
    kept: tuple[str, ...], word: str
) -> None:
    entry = replace(_moved(0), undone_at="2026")
    assert entry.record is not None
    entry = replace(entry, record=replace(entry.record, kept=kept))
    shell = _shell(RecordedHistory(), entry)

    image = screen(shell, 160, 45).split("\n")

    [line] = [row for row in image[17:-9] if "Moved" in row]
    assert line.rstrip().endswith(word)
    assert ("partly" in line) == bool(kept)


def test_a_change_that_did_not_finish_says_so_and_offers_u() -> None:
    shell = _shell(RecordedHistory(), replace(_moved(0), state="applying"))

    image = screen(shell)

    assert "Did not finish. Press u to put it back as it was." in image
    assert "u Undo" in image.split("\n")[-1]
    assert _signs(image) == ["!"]


def test_a_change_that_finished_keeps_its_sign() -> None:
    assert _signs(screen(_shell(RecordedHistory(), _moved(0)))) == ["✓"]


def _signs(image: str) -> list[str]:
    """The signs of the lines of the feed."""
    rows = image.split("\n")[17:-9]
    return [row[23] for row in rows if len(row) > 23 and row[23] != " "]


@pytest.mark.parametrize(
    ("action", "state", "why"),
    [
        (
            MutationOperation.TORRENTS_DELETE,
            "unconfirmed",
            "A deletion can't be undone.",
        ),
        (
            MutationOperation.TORRENTS_IMPORT,
            "partial",
            "An import can't be undone.",
        ),
        (MutationOperation.UNDO, "applying", "An undo can't be undone."),
    ],
    ids=["deletion", "import", "undo"],
)
def test_a_final_change_that_did_not_finish_says_so(
    action: MutationOperation, state: str, why: str
) -> None:
    shell = _shell(RecordedHistory(), _as(action, state=state))

    image = screen(shell, 160, 45)

    assert f"Did not finish. {why}" in image
    assert "u Undo" not in image.split("\n")[-1]
    assert _signs(image) == ["!"]


def test_the_preview_bounds_its_names_and_never_shows_a_tracker() -> None:
    keyed = "https://tracker.example/announce?passkey=UNMISTAKABLE-KEY"
    tracker = ValueChange("tracker", keyed, keyed)
    moved = ValueChange("category", "linux", "isos")
    changes = [RecordedTorrent("a", "\x1b[2Jbad", (tracker,))]
    changes += [RecordedTorrent(f"{n}", f"n{n}", (moved,)) for n in range(5)]
    plan = UndoPlan(
        changes=tuple(changes),
        left=(LeftUnchanged("b", "b.iso", "changed since"),),
        gone=(RecordedTorrent("c", "c.iso", ()),),
        already=2,
        scanned=9,
    )

    lines = [line.text for line in preview_of(_moved(0), plan)]
    said = "\n".join(lines)

    assert "n0, n1, n2 and 2 more" in said
    assert "Left as is, changed since: 1 torrent" in said
    assert "1 no longer there." in said and "2 already as before." in said
    assert "UNMISTAKABLE" not in said and "\x1b" not in said


# -- the figures -------------------------------------------------------------


@pytest.fixture
def paris(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("TZ", "Europe/Paris")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="needs tzset")
@pytest.mark.parametrize(
    "day", [date(2026, 3, 29), date(2026, 10, 25)], ids=["23h", "25h"]
)
def test_a_day_is_a_local_day_when_the_clocks_change(
    paris: None, day: date
) -> None:
    moments = [
        datetime(day.year, day.month, day.day, hour, 30) for hour in (0, 23)
    ]
    history = RecordedHistory(
        events=[
            HistoryEvent(at=int(m.timestamp()), kind="arrived", subject="x")
            for m in moments
        ]
    )
    report = report_of(history, day)

    facts = facts_of(report, None, (), (), time.time())

    assert [(fact.day, fact.clock) for fact in facts] == [
        (day, "23:30"),
        (day, "00:30"),
    ]
    assert len(report.days) == 365


@pytest.mark.parametrize(
    "today",
    [date(2028, 2, 29), date(2028, 3, 1), date(2026, 12, 28)],
)
def test_a_year_is_365_days_leap_or_not(today: date) -> None:
    report = report_of(RecordedHistory(), today)

    assert len(report.days) == 365
    assert report.days[-1].day == today


def test_more_than_a_year_keeps_the_last_one() -> None:
    today = date(2026, 6, 1)
    history = RecordedHistory(
        days={
            today - timedelta(days=back): Bucket(sent=_GIB)
            for back in range(800)
        }
    )

    totals = totals_of(report_of(history, today))
    said = {total.name: total.value for total in totals}

    assert said["Days Known"] == "365 of 365"
    assert said["Sent"] == "365 GiB"


def test_a_single_day() -> None:
    today = date(2026, 6, 1)
    history = RecordedHistory(days={today: Bucket(sent=_GIB, received=0)})

    report = report_of(history, today)

    assert [total.value for total in totals_of(report)][2:] == [
        "1.0 GiB, Jun 1",
        "1 of 365",
    ]
    assert sums_of(report.days[-1]).lines[-1] == ("Buffer gained", "1.0 GiB")
    assert sums_of(report.days[-2]).lines == ()


# -- what a removal did with the files ---------------------------------------


class _Removing(LiveClient):
    """Lists no longer what it removed, and may fail to remove the data."""

    def __init__(
        self, torrents: list[dict[str, Any]], *, fails: bool = False
    ) -> None:
        super().__init__(torrents)
        self.host = HOST
        self.fails = fails

    def torrents_delete(self, delete_files: bool, torrent_hashes: Any) -> None:
        if delete_files and self.fails:
            raise RuntimeError("no answer")
        gone = set(torrent_hashes)
        self.torrents = [t for t in self.torrents if t["hash"] not in gone]


def _on_disk(number: int, path: str, size: int = 3 * _GIB) -> dict[str, Any]:
    return torrent(
        number,
        save_path="/data",
        content_path=path,
        completed=size,
        size=size,
    )


def _removal_plan(
    client: _Removing, *numbers: int, delete_files: bool = True
) -> Any:
    for one in client.torrents:
        chosen = int(one["hash"], 16) in numbers
        one["category"] = "go" if chosen else ""
    return plan_bulk_torrent_action(
        client,
        "delete",
        filters=TorrentFilter(categories=("go",)),
        delete_files=delete_files,
    )


def _sent(client: _Removing, plan: Any) -> tuple[Fact, JournalEntry]:
    """Remove as the program does, and read what it left."""
    try:
        record_and_apply(
            client,
            MutationOperation.TORRENTS_DELETE,
            plan,
            partial(apply_bulk_torrent_action, client, plan),
            warn=pytest.fail,
        )
    except PartialDeleteError:
        assert client.fails
    [entry] = changes_store.read_journal()
    [fact] = _facts(RecordedHistory(), entry)
    return fact, entry


@pytest.mark.usefixtures("journal")
def test_a_removal_says_the_files_went_and_what_it_freed() -> None:
    client = _Removing(
        [
            _on_disk(1, "/data/a"),
            _on_disk(2, "/data/c", 2 * _GIB),
            _on_disk(3, "/data/c", 2 * _GIB),
        ]
    )

    fact, _ = _sent(client, _removal_plan(client, 1, 2))

    assert fact.text == "Deleted 2 torrents and their files"
    assert fact.value == f"{amount(3 * _GIB)} freed"
    assert fact.figures == (
        ("Torrents", "2"),
        ("Freed", amount(3 * _GIB)),
        ("Shared Files", "1 kept"),
    )


@pytest.mark.usefixtures("journal")
@pytest.mark.parametrize("why", ["asked", "all shared"])
def test_a_removal_that_keeps_the_files_says_so(why: str) -> None:
    client = _Removing([_on_disk(1, "/data/c"), _on_disk(2, "/data/c")])
    plan = _removal_plan(client, 1, delete_files=why != "asked")

    fact, entry = _sent(client, plan)

    assert fact.text == "Deleted example-1.iso, files kept"
    assert fact.value == ""
    assert entry.record is not None
    assert entry.record.freed_bytes is None


@pytest.mark.usefixtures("journal")
def test_what_a_removal_frees_is_not_said_when_it_is_a_minimum() -> None:
    client = _Removing([_on_disk(1, "/data/a")])
    plan = _removal_plan(client, 1)
    plan = replace(plan, files=replace(plan.files, freed_is_minimum=True))

    record_and_apply(
        client,
        MutationOperation.TORRENTS_DELETE,
        plan,
        lambda: plan,
        warn=pytest.fail,
    )

    [fact] = _facts(RecordedHistory(), *changes_store.read_journal())
    assert fact.text == "Deleted example-1.iso and its files"
    assert fact.value == ""


@pytest.mark.usefixtures("journal")
def test_a_removal_records_what_it_judged_as_it_applied() -> None:
    client = _Removing([_on_disk(1, "/data/a"), _on_disk(2, "/data/b")])
    plan = _removal_plan(client, 1, 2)
    # Added since the preview, on the files of the second one.
    client.torrents.append(_on_disk(3, "/data/b"))

    fact, _ = _sent(client, plan)

    assert fact.value == f"{amount(3 * _GIB)} freed"
    assert ("Shared Files", "1 kept") in fact.figures


@pytest.mark.usefixtures("journal")
def test_a_removal_cut_short_says_nothing_of_the_files() -> None:
    client = _Removing(
        [
            _on_disk(1, "/data/a"),
            _on_disk(2, "/data/c"),
            _on_disk(3, "/data/c"),
        ],
        fails=True,
    )

    fact, entry = _sent(client, _removal_plan(client, 1, 2))

    assert entry.state == "partial"
    assert entry.record is not None
    assert (entry.record.files, entry.record.freed_bytes) == ("", None)
    assert fact.text == "Deleted example-2.iso"
    assert fact.value == ""


@pytest.mark.usefixtures("journal")
@pytest.mark.parametrize("state", ["applying", "unconfirmed"])
def test_a_removal_not_seen_through_says_nothing_of_the_files(
    state: str,
) -> None:
    client = _Removing([_on_disk(1, "/data/a")])
    _, entry = _sent(client, _removal_plan(client, 1))

    [fact] = _facts(RecordedHistory(), replace(entry, state=state))

    assert fact.text == "Deleted example-1.iso"
    assert fact.value == ""
    assert fact.figures == (("Torrents", "1"),)


@pytest.mark.usefixtures("journal")
def test_a_removal_the_history_also_saw_is_told_once() -> None:
    client = _Removing([_on_disk(1, "/data/a"), _on_disk(2, "/data/b")])
    before = library_reading(client.torrents, at=datetime.now().astimezone())
    seen = advance(None, before)

    _, entry = _sent(client, _removal_plan(client, 1))
    after = library_reading(
        client.torrents,
        at=datetime.now().astimezone() + timedelta(seconds=1),
    )
    step = advance(seen.state, after)
    assert [event.kind for event in step.events] == ["removed"]
    history = RecordedHistory(events=list(step.events))

    removals = [
        fact for fact in _facts(history, entry) if fact.kind is Kind.REMOVED
    ]
    assert [fact.text for fact in removals] == [
        "Deleted example-1.iso and its files"
    ]


def _deletion(minute: int, *names: str) -> JournalEntry:
    """A removal of `names` at 12:`minute` yesterday, as the journal keeps
    it."""
    gone = ValueChange("present", True, False)
    return JournalEntry(
        id=f"delete-{minute}",
        at=datetime.fromtimestamp(_at(1, 12, minute)).astimezone().isoformat(),
        path=Path("unused"),
        state="applied",
        record=ChangeRecord(
            action=MutationOperation.TORRENTS_DELETE.value,
            torrents=tuple(
                RecordedTorrent(f"{number:040x}", name, (gone,))
                for number, name in enumerate(names, 1)
            ),
            count=len(names),
        ),
    )


def _seen(kind: str, minute: int, name: str) -> HistoryEvent:
    return HistoryEvent(
        at=_at(1, 12, minute), kind=kind, subject=name, torrents=1
    )


def _departures(
    events: list[HistoryEvent], *entries: JournalEntry
) -> list[str]:
    """What the removals say that the journal did not."""
    return [
        fact.text
        for fact in _facts(RecordedHistory(events=events), *entries)
        if fact.kind is Kind.REMOVED and fact.entry is None
    ]


@pytest.mark.parametrize(
    ("events", "entries", "said"),
    [
        ([("removed", 9, "a.iso")], [], ["a.iso removed"]),
        ([("removed", 9, "a.iso")], [(5, "a.iso")], []),
        # Gone before qbit-ops removed a torrent of that name.
        ([("removed", 3, "a.iso")], [(5, "a.iso")], ["a.iso removed"]),
        # One deletion tells one departure.
        (
            [("removed", 9, "a.iso"), ("removed", 20, "a.iso")],
            [(5, "a.iso")],
            ["a.iso removed"],
        ),
        (
            [("removed", 9, "a.iso"), ("removed", 20, "a.iso")],
            [(15, "a.iso"), (5, "a.iso")],
            [],
        ),
        # It came back after the deletion: this departure is another one.
        (
            [("arrived", 8, "a.iso"), ("removed", 9, "a.iso")],
            [(5, "a.iso")],
            ["a.iso removed"],
        ),
        # Its first arrival says nothing against the deletion.
        (
            [("arrived", 2, "a.iso"), ("removed", 9, "a.iso")],
            [(5, "a.iso")],
            [],
        ),
        # Each file hides a link its own way.
        ([("removed", 9, "(link)")], [(5, "<redacted>")], []),
        # A torrent without a name is its hash in the history.
        ([("removed", 9, f"{1:040x}")], [(5, "")], []),
        (
            [("removed", 9, "a.iso"), ("removed", 9, "b.iso")],
            [(5, "a.iso")],
            ["b.iso removed"],
        ),
    ],
)
def test_a_departure_no_deletion_tells_is_said(
    events: list[tuple[str, int, str]],
    entries: list[tuple[int, str]],
    said: list[str],
) -> None:
    found = [_seen(*event) for event in events]

    assert _departures(found, *(_deletion(*entry) for entry in entries)) == said


def test_a_name_already_masked_is_not_masked_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    masked: list[str] = []

    def counting(name: str) -> bool:
        masked.append(name)
        return is_recordable_text(name)

    monkeypatch.setattr(history_data, "is_recordable_text", counting)
    events = [
        _seen("arrived", 2, "example-masked-once-in.iso"),
        _seen("removed", 9, "example-masked-once-out.iso"),
    ]
    deletion = _deletion(5, "example-masked-once-deleted.iso")
    first = _departures(events, deletion)
    assert len(masked) == 3
    masked.clear()

    assert _departures(events, deletion) == first
    assert masked == []


def test_the_torrents_one_reading_missed_take_one_line() -> None:
    hostile = "bad\x1b[2J\nname"
    names = [hostile, "b.iso", "c.iso"]
    history = RecordedHistory(
        events=[_seen("removed", 9, name) for name in names]
    )

    [fact] = _facts(history)

    assert fact.text == "3 torrents removed"
    assert fact.phrase == f"{visible(hostile)}, b.iso, c.iso"
    assert fact.figures == (("Torrents", "3"),)
    assert fact.clock == "12:09"
    assert [f.text for f in shown_facts([fact], 2)] == [fact.text]
    shell = _shell(history)
    assert "3 torrents removed" in screen(shell)


def test_no_row_shows_an_announce_key() -> None:
    key = "0a1b2c3d" * 4
    history = _recorded(d0=4, d1=2)
    history.events = [
        _silent(2, f"{key}.tracker.example", torrents=2),
        _arrived(1, f"One apikey={key}"),
        _seen("removed", 9, f"Two https://tracker.example/{key}/announce"),
        replace(
            _refused(3, f"{key}.gone.example", _GIB),
            subject=f"Three passkey={key}",
        ),
    ]
    moved = _replaced(
        (
            f"https://{key}.old.example/announce",
            f"https://{key}.new.example/announce",
        )
    )
    shell = _shell(history, moved)

    drawn = [screen(shell, 160, 45)]
    for _ in range(6):
        shell.press_key("down")
        drawn.append(screen(shell, 160, 45))

    assert key[:8] not in "".join(drawn)
    for host in ("tracker", "gone", "old", "new"):
        assert f"<key>.{host}.example" in "".join(drawn)
    assert "<redacted>" in "".join(drawn)


# Written by the release before the journal and the history said more: a
# change of category, a removal with its files, then two readings.
_OLD_ENTRY = {
    "version": 1,
    "instance": "749ccf23e04d7999",
    "state": "applied",
    "undone_at": None,
    "count": 1,
}
_OLD_CHANGES = {
    "1798475066301279860-cb8b8024.json": {
        **_OLD_ENTRY,
        "id": "cb8b8024",
        "at": "2026-12-28T16:24:26Z",
        "action": "torrents_category_set",
        "kept": [],
        "torrents": [
            {
                "hash": _HASH,
                "name": "example-1.iso",
                "changes": [
                    {
                        "kind": "category",
                        "before": "isos",
                        "after": "linux",
                        "key": "",
                        "tier": 0,
                        "into": "",
                    }
                ],
            }
        ],
    },
    "1798475066302922565-026c3b01.json": {
        **_OLD_ENTRY,
        "id": "026c3b01",
        "at": "2026-12-28T16:24:26Z",
        "action": "torrents_delete",
        "kept": ["A deletion can't be undone."],
        "torrents": [
            {
                "hash": f"{2:040x}",
                "name": "example-2.iso",
                "changes": [
                    {
                        "kind": "present",
                        "before": True,
                        "after": False,
                        "key": "",
                        "tier": 0,
                        "into": "",
                    }
                ],
            }
        ],
    },
}
_OLD_HISTORY = {
    "version": 1,
    "days": {},
    "away": [],
    "months": {},
    "labels": [],
    "names": {},
    "events": [],
    "state": {
        "seen_at": 1798480800,
        "counted_at": 1798480800,
        "counters": {
            _HASH: [None, None, 1790000000, []],
            f"{2:040x}": [None, None, 1790000000, []],
        },
        "silent_trackers": {},
        "unregistered": [],
        "silence": None,
        "newest_added": 1790000000,
        "titles": {_HASH: "example-1.iso", f"{2:040x}": "example-2.iso"},
    },
    "journal": "33406370aae84762",
}
_OLD_HISTORY_LINE = {
    "of": "33406370aae84762",
    "state": {
        "seen_at": 1798481100,
        "counted_at": 1798481100,
        "counters": {
            _HASH: [None, None, 1790000000, ["one.example"]],
            f"{4:040x}": [0, 0, 1798481070, []],
        },
        "silent_trackers": {},
        "unregistered": [_HASH],
        "silence": None,
        "newest_added": 1798481070,
        "titles": {_HASH: "example-1.iso", f"{4:040x}": "example-4.iso"},
    },
    "gone": [f"{2:040x}"],
    "measured": ["2026-12-28", "2026-12-28", "2026-12-28"],
    "transfers": [],
    "events": [
        [1798481070, "arrived", "example-4.iso", 1, None, True],
        [1798481100, "removed", "example-2.iso", 1, None, True],
        [1798481100, "unregistered", "example-1.iso", 1, None, True],
    ],
}


def _compact(found: object) -> str:
    return json.dumps(found, separators=(",", ":")) + "\n"


@pytest.mark.usefixtures("journal")
def test_files_written_before_these_words_read_and_undo_as_before() -> None:
    directory = changes_store.changes_directory()
    directory.mkdir(parents=True)
    for name, entry in _OLD_CHANGES.items():
        (directory / name).write_text(_compact(entry))
    path = history_path(HOST)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_compact(_OLD_HISTORY))
    path.with_suffix(".journal").write_text(_compact(_OLD_HISTORY_LINE))
    client = LiveClient(
        [torrent(1, category="linux")],
        categories={"isos": {"name": "isos"}, "linux": {"name": "linux"}},
    )
    client.host = HOST  # type: ignore[attr-defined]

    history = load_history(path)
    entries = read_changes(instance_keys(client))
    report = report_of(history, date(2026, 12, 29))
    facts = facts_of(report, history.state, entries, (), 1798484400.0)

    said = {(fact.text, fact.value, fact.figures) for fact in facts}
    assert said == {
        (
            "example-1.iso is no longer registered on its tracker",
            "",
            (("Torrents", "1"),),
        ),
        ("example-4.iso", "", ()),
        ("Deleted example-2.iso", "", (("Torrents", "1"),)),
        (
            "Moved example-1.iso to linux",
            "",
            (("Torrents", "1"), ("Category", "isos → linux")),
        ),
    }

    controller = shell_on(client).stage.controller
    [change] = [e for e in entries if e.id == "cb8b8024"]
    fresh = controller.collect_undo_plan(change)
    assert isinstance(fresh, FreshUndoPlan)
    outcome = controller.apply_undo_plan(fresh, still_wanted=lambda: True)

    assert outcome is not None and not outcome.warnings
    assert client.torrents[0]["category"] == "isos"
    [undone] = [
        e for e in read_changes(instance_keys(client)) if e.id == "cb8b8024"
    ]
    assert undone.undone_at is not None


def _import(
    source: Path, client: Any, *, paused: bool = True, **options: Any
) -> Fact:
    """Import `source` as the program does, and read what it left."""
    plan = plan_torrent_import(client, source)
    record_and_apply(
        client,
        MutationOperation.TORRENTS_IMPORT,
        plan,
        partial(apply_torrent_import, client, plan, paused=paused),
        warn=pytest.fail,
        **options,
    )
    [fact] = _facts(RecordedHistory(), *changes_store.read_journal())
    return fact


def _torrent_files(folder: Path, *infos: dict[str, Any]) -> Path:
    folder.mkdir()
    for number, info in enumerate(infos):
        content = bencode({"info": {"name": f"example-{number}.iso", **info}})
        (folder / f"{number}.torrent").write_bytes(content)
    return folder


def _taking() -> FakeQbitClient:
    client = FakeQbitClient(torrents=[])
    client.host = HOST  # type: ignore[attr-defined]
    return client


@pytest.mark.usefixtures("journal")
@pytest.mark.parametrize("paused", [True, False])
def test_an_import_says_its_size_and_that_it_waits(
    tmp_path: Path, paused: bool
) -> None:
    source = _torrent_files(
        tmp_path / "in",
        {"length": 2 * _GIB},
        {"files": [{"length": _GIB, "path": ["a"]}]},
    )

    fact = _import(source, _taking(), paused=paused)

    stopped = ", stopped" if paused else ""
    assert fact.text == f"Imported 2 torrents{stopped}"
    assert fact.value == amount(3 * _GIB)
    assert fact.figures == (("Torrents", "2"), ("Size", amount(3 * _GIB)))


@pytest.mark.usefixtures("journal")
def test_an_import_with_an_unknown_size_says_none(tmp_path: Path) -> None:
    source = _torrent_files(tmp_path / "in", {"length": _GIB}, {})

    fact = _import(source, _taking())

    assert fact.text == "Imported 2 torrents, stopped"
    assert fact.value == ""
    assert fact.figures == (("Torrents", "2"),)


@pytest.mark.usefixtures("journal")
def test_an_import_partly_refused_says_neither(tmp_path: Path) -> None:
    source = _torrent_files(tmp_path / "in", {"length": _GIB})

    fact = _import(source, _taking(), incomplete=lambda: True)

    assert fact.text == "Imported example-0.iso"
    assert fact.value == ""


@pytest.mark.usefixtures("journal")
@pytest.mark.parametrize(
    "key,value",
    [
        ("size_bytes", -1),
        ("size_bytes", "3 GiB"),
        ("stopped", "yes"),
        ("stopped", 1),
        ("files", "shredded"),
        ("files", ["deleted"]),
        ("freed_bytes", -1),
        ("freed_bytes", "12 GiB"),
        ("freed_bytes", True),
        ("freed_bytes", 2**63),
        ("shared", -1),
        ("shared", 1.5),
    ],
)
def test_a_journal_entry_with_a_bad_value_is_not_believed(
    key: str, value: object
) -> None:
    client = _Removing([_on_disk(1, "/data/a")])
    _, entry = _sent(client, _removal_plan(client, 1))
    found = json.loads(entry.path.read_text(encoding="utf-8"))
    entry.path.write_text(json.dumps(found | {key: value}), encoding="utf-8")

    [read] = changes_store.read_journal()

    assert read.record is None

"""The fifth tab: a year of sharing one sign a day, and what happened under
it, newest first."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Sequence
from datetime import date, timedelta
from math import sqrt
from operator import is_

from qbit_core.features.history import (
    HistoryDay,
    HistoryReport,
    RecordedHistory,
)
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.history_store import Visit
from qbit_ops.tui.canvas import narrow, together
from qbit_ops.tui.canvas.chrome import BOTH_TABS, Hint, Zone
from qbit_ops.tui.canvas.colours import Colour, along, mix
from qbit_ops.tui.canvas.frame import (
    Frame,
    clipped,
    spelled,
    width_of,
    wrapped,
)
from qbit_ops.tui.canvas.listing import (
    Listing,
    View,
    draw_cursor,
    draw_views,
    fade_end,
)
from qbit_ops.tui.canvas.pages.history_data import (
    NOTHING_THAT_DAY,
    VIEWS,
    Fact,
    InstanceHistory,
    Kind,
    cannot_undo,
    day_name,
    days_together,
    detailed,
    facts_together,
    is_new,
    local_today,
    nothing_on,
    read_up_to,
    report_of,
    shown_facts,
    sums_of,
    told_by,
    totals_of,
    why_nothing,
)
from qbit_ops.tui.canvas.stage import Page, Stage
from qbit_ops.tui.canvas.strokes import bar, dots, figure
from qbit_ops.tui.canvas.windows.undo import UndoWindow, undo_together
from qbit_ops.tui.state import TuiController

#: How high a day stands, from a little to the most.
_LEVELS = (4 | 32, 2 | 4 | 16 | 32, 63)
_FULL = dots(63)
_UNKNOWN, _NOTHING = "·", "○"
_MOVES = ("up", "down", "pageup", "pagedown", "home", "end")
#: The most columns an instance's name takes of a fact's line.
_NAMED = 16


class HistoryPage(Page):
    title = "History"
    keys = (
        ("Move", "↑ ↓"),
        ("Day Before, After", "← →"),
        ("Next View", "tab"),
        ("Previous View", "shift tab"),
        ("Show in Torrents", "enter"),
        ("Today", "esc"),
        None,
        ("Undo This Change", "u"),
    )

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        self._listing = Listing()
        self._view = 0
        #: The day chosen, `None` for today, which moves at midnight.
        self._day: date | None = None
        #: The fact chosen in that day, `None` for its first one.
        self._fact: str | None = None
        #: The day last chosen by hand: another view goes back to it.
        self._wanted: date | None = None
        #: What the days and the facts below were read from, of whom and on
        #: which day.
        self._seen: tuple[object, ...] = ()
        self._of: tuple[str, ...] = ()
        self._today: date | None = None
        self._report: HistoryReport | None = None
        #: What the facts were made of: they stay while it is the same.
        self._told: tuple[object, ...] = ()
        self._facts: tuple[Fact, ...] = ()
        #: The torrents there now, by the line an arrival opens.
        self._torrents: dict[str, TorrentSnapshot] = {}
        self._short = False
        self._peak = 0
        #: How many facts each view has, and on which days this one does.
        self._counts: list[int] = []
        self._marks: Counter[date] = Counter()
        self._shown: tuple[Fact, ...] = ()
        self._lines: tuple[Fact, ...] = ()
        #: What each instance was read up to, for what is new next time.
        self._read_to: list[tuple[TuiController, Visit]] = []

    def gone(self) -> None:
        """What was not read is new next time: a fact that came while the
        page was open, and is not shown yet, stays so."""
        for controller, visit in self._read_to:
            controller.note_history_visit(visit)

    # -- what is shown -------------------------------------------------------

    def _read(self) -> None:
        """Read the days again after each reading, and the facts once what
        they are made of has changed. Only drawing and keys ask: a hidden tab
        computes nothing."""
        members, today = together.members(self.stage), local_today()
        of = tuple(member.name for member in members)
        seen = tuple(
            part
            for member in members
            for part in (
                member.state.history,
                member.state.changes,
                member.state.status,
            )
        )
        if (today, of) == (self._today, self._of) and all(
            map(is_, seen, self._seen)
        ):
            return
        self._seen, self._of, self._today = seen, of, today
        now = time.time()
        self._read_to, readings = [], []
        for member in members:
            state = member.state
            history = state.history.value
            if history is None and state.history.failure is None:
                continue
            visit = read_up_to(history, state.changes_read_at, now)
            self._read_to.append((member.controller, visit))
            readings.append(
                InstanceHistory(
                    member.name,
                    RecordedHistory() if history is None else history,
                    state.changes.value or (),
                    member.controller.library,
                )
            )
        if not readings:
            self._report, self._told, self._shown = None, (), ()
            return
        told = (today, *map(told_by, readings))
        same, self._told = told == self._told, told
        self._torrents = {
            together.key(one.instance, torrent.hash): torrent
            for one in readings
            for torrent in one.torrents
        }
        reports = [
            report_of(one.history, today, events=not same) for one in readings
        ]
        unread = len(members) - len(readings)
        self._report, self._short = days_together(reports, unread)
        if same:
            return
        self._facts = facts_together(readings, reports, now)
        kinds = [fact.kind for fact in self._facts]
        self._counts = [sum(map(kinds.count, view.kinds)) for view in VIEWS]
        self._filter()

    def _detailed(self, fact: Fact) -> Fact:
        return detailed(fact, self._torrents, time.time())

    def _filter(self) -> None:
        """What the chosen view shows of the facts read."""
        if self._report is None:
            return
        self._shown = shown_facts(self._facts, self._view)
        if self._view:
            self._marks = Counter(fact.day for fact in self._shown)

    @property
    def _chosen(self) -> date:
        today = self._report.until if self._report else local_today()
        if self._day is None or self._report is None:
            return today
        return min(today, max(self._report.since, self._day))

    def _sync(self) -> None:
        """One line a fact, one more for a chosen day without any, and the
        cursor on the line of the fact chosen."""
        if self._report is None:
            return
        day, lines = self._chosen, self._shown
        first = next(
            (n for n, fact in enumerate(lines) if fact.day <= day), len(lines)
        )
        if first == len(lines) or lines[first].day != day:
            lines = (*lines[:first], nothing_on(day), *lines[first:])
        cursor = next(
            (
                n
                for n, fact in enumerate(lines)
                if fact.key == self._fact and fact.day == day
            ),
            first,
        )
        self._lines = lines
        self._listing.show([fact.key for fact in lines])
        self._listing.go_to(cursor)

    @property
    def _current(self) -> Fact | None:
        if self._report is None or not self._lines:
            return None
        return self._lines[self._listing.cursor]

    @property
    def _undoable(self) -> Fact | None:
        """The fact under the cursor, when its change can be put back."""
        fact = self._current
        if fact is None or fact.entry is None or cannot_undo(fact.entry):
            return None
        return fact

    @property
    def _moved(self) -> bool:
        return bool(self._view or self._day or self._listing.cursor)

    def _choose(self, day: date, fact: str | None = None) -> None:
        today = self._report.until if self._report else local_today()
        self._day = None if day >= today else day
        self._fact, self._wanted = fact, self._day

    def _step(self, days: int) -> None:
        """One day over, as far as the ends of the year."""
        if self._report is not None:
            day = self._chosen + timedelta(days=days)
            self._choose(max(self._report.since, day))

    def _show_view(self, number: int) -> None:
        """Another view keeps the day chosen by hand, or takes the nearest
        one before it that has something to show."""
        self._view, self._fact = number, None
        self._read()
        self._filter()
        today = local_today()
        day = self._wanted or today
        if number and self._shown:
            day = next(
                (fact.day for fact in self._shown if fact.day <= day),
                self._shown[-1].day,
            )
        self._day = None if day >= today else day
        self._listing.reset()

    # -- keys ----------------------------------------------------------------

    def reset(self) -> None:
        self._wanted = None
        self._show_view(0)

    def press_key(self, key: str) -> bool:
        self._read()
        if self._report is None:
            return False
        self._sync()
        fact = self._current
        if key in ("left", "right"):
            self._step(-1 if key == "left" else 1)
        elif key in _MOVES:
            self._listing.press_key(key)
            line = self._lines[self._listing.cursor]
            self._choose(line.day, line.key)
        elif key in ("tab", "shift+tab"):
            step = 1 if key == "tab" else -1
            self._show_view((self._view + step) % len(VIEWS))
        elif key == "escape" and self._moved:
            self.reset()
        elif key == "enter" and fact is not None and fact.target:
            self.stage.go_to(fact.target, fact.line)
        elif key == "u" and (undone := self._undoable) and undone.entry:
            if together.shown(self.stage):
                undo_together(self.stage, undone.entry.path.name)
            else:
                window = UndoWindow(self.stage, undone.entry, undone.text)
                self.stage.show(window)
        else:
            return False
        self._sync()
        return True

    def hints(self) -> Sequence[Hint | None]:
        self._read()
        if self._report is None:
            return (Hint("?", "Help"),)
        self._sync()
        hints = [
            Hint("↑↓", "Move"),
            Hint("←→", "Day"),
            Hint(BOTH_TABS, "View"),
        ]
        fact = self._current
        if fact is not None and fact.target:
            hints.append(Hint("enter", fact.target))
        if self._moved:
            hints.append(Hint("esc", "Back"))
        undo = (Hint("u", "Undo"),) if self._undoable else ()
        return (*hints, None, *undo, None, Hint("?", "Help"))

    # -- the image -----------------------------------------------------------

    def draw(self, frame: Frame) -> list[Zone]:
        self._read()
        report = self._report
        if report is None:
            return []
        trouble = self._trouble()
        rows = narrow.history_rows(frame.height, trouble=bool(trouble))
        self._listing.fit(rows.lower_rule - rows.feed)
        self._sync()
        chosen = self._chosen
        day = report.days[(chosen - report.since).days]
        views = [
            View(view.title, count, Kind.PROBLEM in view.kinds and number > 0)
            for number, (view, count) in enumerate(
                zip(VIEWS, self._counts, strict=True)
            )
        ]
        zones = draw_views(frame, 2, views, self._view, self._show_view)
        self._draw_legend(frame, zones[-1].right)
        zones += self._draw_calendar(frame, report, chosen, rows.months)
        if rows.totals is not None:
            self._draw_totals(frame, report, rows.totals)
        if trouble:
            said = clipped(f"! {trouble}", frame.width - 4)
            frame.write(2, rows.trouble, said, frame.palette.warning)
        _rule(frame, rows.upper_rule)
        zones += self._draw_feed(frame, report, chosen, rows.feed)
        _rule(frame, rows.lower_rule)
        if narrow.short(frame.height):
            self._draw_short_foot(frame, report, day, rows.foot)
        else:
            self._draw_fact(frame, report, day, rows.foot)
            self._draw_day(frame, report, day, rows.foot)
        return zones

    def _ink(self, frame: Frame, part: float) -> Colour:
        palette = frame.palette
        ramp = palette.download if self._view else palette.upload
        colour = along(ramp, 0.22 + 0.34 * part)
        return mix(palette.background, colour, 0.4 + 0.6 * part)

    def _draw_calendar(
        self, frame: Frame, report: HistoryReport, chosen: date, months: int
    ) -> list[Zone]:
        """A sign a day, the latest weeks where the year does not fit, moved
        back as far as shows the day chosen."""
        palette, zones = frame.palette, []
        step = max(2, min(4, (frame.width - 8) // 53))
        weeks = min(53, (frame.width - 9) // step)
        left = frame.width - 1 - weeks * step
        monday = report.until - timedelta(days=report.until.weekday())
        week_chosen = 52 - (monday - chosen).days // 7
        first = min(53 - weeks, max(0, week_chosen - 2))
        for row, name in ((0, "Mon"), (2, "Wed"), (4, "Fri")):
            x = 2 if left > 6 else 1
            frame.write(x, months + 1 + row, name, palette.faint)
        month, free = 0, 0
        sent = (day.sent or 0 for day in report.days)
        self._peak = max(
            self._marks.values() if self._view else sent, default=0
        )
        for day in report.days:
            weekday = day.day.weekday()
            week = day.day - timedelta(days=weekday)
            column = 52 - (monday - week).days // 7 - first
            if not 0 <= column < weeks:
                continue
            x = left + step * column
            y = months + 1 + weekday
            if day.day.month != month and day.day.day <= 7:
                month = day.day.month
                if x >= free and x + 3 < frame.width:
                    here = (day.day.year, month) == (chosen.year, chosen.month)
                    ink = palette.text if here else palette.faint
                    free = frame.write(x, months, f"{day.day:%b}", ink) + 2
            sign, ink = self._cell(frame, day, day.day == chosen)
            frame.write(x, y, sign * (step - 1), ink)
            zones.append(
                Zone(
                    x,
                    y,
                    x + step,
                    y + 1,
                    lambda when=day.day: self._choose(when),
                )
            )
        return zones

    def _cell(
        self, frame: Frame, day: HistoryDay, chosen: bool
    ) -> tuple[str, Colour]:
        """The sign of a day: what it sent, or in another view how many
        facts of that view it has."""
        palette = frame.palette
        value = self._marks[day.day] if self._view else day.sent
        if not value:
            sign = _NOTHING if value == 0 and not self._view else _UNKNOWN
            if chosen:
                return "•", palette.text
            return sign, mix(palette.background, palette.faint, 0.75)
        if chosen:
            return _FULL, palette.text
        kinds = VIEWS[self._view].kinds
        if self._view and Kind.ARRIVED not in kinds:
            ink = palette.warning if Kind.PROBLEM in kinds else palette.soft
            return _FULL, ink
        part = sqrt(value / self._peak)
        level = _LEVELS[min(2, int(3 * part))]
        return dots(level), self._ink(frame, part)

    def _draw_legend(self, frame: Frame, free: int) -> None:
        """What the calendar counts, where the views leave room for it."""
        palette = frame.palette
        faint, kinds = palette.faint, VIEWS[self._view].kinds
        counts = VIEWS[self._view].counts
        levels = [
            (dots(level), self._ink(frame, (number + 1) / 3))
            for number, level in enumerate(_LEVELS)
        ]
        ending = f"{_UNKNOWN} unknown  {_NOTHING} nothing"
        if self._view:
            ending = f"{_UNKNOWN} none recorded"
        if self._view and Kind.ARRIVED not in kinds:
            ink = palette.warning if Kind.PROBLEM in kinds else palette.soft
            said = [(f"{counts} ", faint), (_FULL, ink), ("  ", faint)]
        else:
            said = [(f"{counts}, less ", faint), *levels, (" more  ", faint)]
        said.append((ending, faint))
        ways = [said]
        if narrow.tight(frame.width):
            # Without the sign of nothing, then without what is counted.
            shorter = [*said[:-1], (ending.split("  ")[0], faint)]
            ramp = shorter[0][0].endswith(", less ")
            bare = [("less ", faint), *shorter[1:]] if ramp else shorter[-1:]
            ways += [shorter, bare]
        for way in ways:
            x = frame.width - 2 - sum(width_of(text) for text, _ in way)
            if x >= free + 2:
                for text, ink in way:
                    x = frame.write(x, 2, text, ink)
                return

    def _draw_totals(
        self, frame: Frame, report: HistoryReport, row: int
    ) -> None:
        palette, x = frame.palette, 2
        inks = {
            "Sent": palette.upload[1],
            "Received": palette.download[1],
            "Best Day": palette.upload[1],
            "Days Known": mix(palette.background, palette.faint, 0.8),
        }
        for total in totals_of(report, short=self._short):
            x = frame.write(x, row, total.sign, inks[total.name], bold=True)
            x = frame.write(x + 1, row, total.name, palette.faint)
            x = frame.write(x + 1, row, total.value, palette.soft) + 4

    def _trouble(self) -> str:
        """Why the days or the facts shown may not be all of them."""
        for member in together.members(self.stage):
            state = member.state
            of = f" of {spelled(member.name)}" if member.name else ""
            if state.history.failure is not None:
                why = spelled(state.history.failure)
                return f"The history{of} can't be read: {why}"
            if state.changes.failure is not None:
                why = spelled(state.changes.failure)
                return f"The changes{of} can't be read: {why}"
        if self.stage.state.history_recording is False:
            return "Keep History is off: days are not recorded."
        return ""

    def _draw_feed(
        self, frame: Frame, report: HistoryReport, chosen: date, top: int
    ) -> list[Zone]:
        """The facts, the day written once before the first of its own."""
        palette, listing = frame.palette, self._listing
        large, zones = min(frame.width, 140), []
        # "new" is said in the first view only, by the last visit of each
        # instance.
        seen = {
            member.name: member.state.history_seen
            for member in ([] if self._view else together.members(self.stage))
        }
        for row, number in enumerate(listing.shown):
            fact, y = self._lines[number], top + row
            current = number == listing.cursor
            if current:
                draw_cursor(frame, y, large)
            if not row or self._lines[number - 1].day != fact.day:
                name = day_name(fact.day, report.until, short=True)
                here = fact.day == chosen
                ink = palette.text if here else palette.soft
                frame.write(2, y, name, ink, bold=here)
            visit = seen.get(fact.instance)
            new = visit is not None and is_new(fact, visit)
            _draw_line(frame, y, self._detailed(fact), current, large, new)
            zones.append(
                Zone(
                    0,
                    y,
                    large,
                    y + 1,
                    lambda line=fact: self._choose(line.day, line.key),
                )
            )
        fade_end(frame, listing, top, large)
        return zones

    def _draw_short_foot(
        self, frame: Frame, report: HistoryReport, day: HistoryDay, y: int
    ) -> None:
        """Two lines: the fact and its day's sums, then when and what."""
        palette = frame.palette
        sums = _draw_short_sums(frame, report, day, y)
        fact = self._current
        if fact is None:
            return
        room = frame.width - 4
        if not fact.clock:
            said = clipped(NOTHING_THAT_DAY, sums - 4)
            frame.write(2, y, said, palette.text, bold=True)
            said = clipped(why_nothing(day, self._view), room)
            frame.write(2, y + 1, said, palette.soft)
            return
        said = clipped(fact.text, sums - 4)
        frame.write(2, y, said, palette.text, bold=True)
        fact = self._detailed(fact)
        when = f"{day_name(fact.day, report.until)} at {fact.clock}."
        x = frame.write(2, y + 1, when, palette.soft) + 1
        ink = palette.warning if fact.ongoing else palette.soft
        frame.write(x, y + 1, clipped(fact.phrase, frame.width - 2 - x), ink)

    def _draw_fact(
        self, frame: Frame, report: HistoryReport, day: HistoryDay, y: int
    ) -> None:
        """What the line under the cursor is about, left of its day."""
        palette = frame.palette
        large = frame.width - 8 - narrow.side_width(frame.width)
        fact = self._current
        if fact is None:
            return
        if not fact.clock:
            said = clipped(NOTHING_THAT_DAY, large)
            frame.write(2, y, said, palette.text, bold=True)
            said = clipped(why_nothing(day, self._view), large)
            frame.write(2, y + 1, said, palette.soft)
            return
        frame.write(2, y, clipped(fact.text, large), palette.text, bold=True)
        fact = self._detailed(fact)
        when = f"{day_name(fact.day, report.until)} at {fact.clock}."
        x = frame.write(2, y + 1, when, palette.soft)
        ink = palette.warning if fact.ongoing else palette.soft
        rows = wrapped(fact.phrase, large, large - width_of(when) - 1)
        if len(rows) > 4:
            rows[3:] = [clipped(" ".join(rows[3:]), large)]
        for row, said in enumerate(rows):
            frame.write(2 if row else x + 1, y + 1 + row, said, ink)
        if len(rows) > 2:  # the words take the room of the figures
            return
        x = 2
        for title, value in fact.figures:
            width, room = max(width_of(title), width_of(value)), 2 + large - x
            if width > room and x > 2:
                return
            frame.write(x, y + 3, title, palette.faint)
            value = clipped(value, room)
            before, arrow, after = value.partition(" → ")
            if arrow:
                end = frame.write(x, y + 4, before + arrow, palette.faint)
                frame.write(end, y + 4, after, palette.text)
            else:
                # The number stands out, its unit steps back. A name that
                # starts with a digit stays whole.
                number, _, unit = value.partition(" ")
                if title in ("Category", "Tags") or not number[:1].isdigit():
                    number, unit = value, ""
                end = frame.write(x, y + 4, number, palette.text, bold=x == 2)
                if unit:
                    frame.write(end + 1, y + 4, unit, palette.faint)
            x += width + 4

    def _draw_day(
        self, frame: Frame, report: HistoryReport, day: HistoryDay, y: int
    ) -> None:
        """The day under the cursor: sent, less received, is what the
        buffer gained. The stroke compares it with the best day."""
        palette = frame.palette
        width = narrow.side_width(frame.width)
        x = frame.width - 2 - width
        name = day_name(day.day, report.until, short=True)
        after = frame.write(x, y, name, palette.faint) + 2
        sums = sums_of(day)
        room = frame.width - 2 - after
        if not sums.lines:
            frame.write(after, y, "─" * room, palette.rule)
            frame.write(x, y + 2, sums.note, palette.faint)
            return
        best = max((other.sent or 0 for other in report.days), default=0)
        part = (day.sent or 0) / best if best else 0.0
        bar(frame, after, y, room, part, palette.upload)
        inks = (palette.upload[1], palette.download[1], palette.text)
        for line, ((label, value), ink) in enumerate(
            zip(sums.lines, inks, strict=True)
        ):
            total = line == 2
            frame.write(
                x,
                y + 2 + line,
                label,
                palette.text if total else palette.faint,
                bold=total,
            )
            start = figure(
                frame,
                frame.width - 2,
                y + 2 + line,
                value,
                ink,
                bold=total,
            )
            if line == 1:  # received, taken off what was sent
                frame.write_right(start - 1, y + 3, "−", palette.faint)
        if sums.note:
            said = clipped(f"! {sums.note}", width)
            frame.write(x, y + 5, said, palette.warning)


def _draw_short_sums(
    frame: Frame, report: HistoryReport, day: HistoryDay, y: int
) -> int:
    """The day, what was sent and received, on the right. Returns the column
    where it starts."""
    palette = frame.palette
    name = day_name(day.day, report.until, short=True)
    parts: list[tuple[str, Colour, bool]] = [
        (f"{name}  ", palette.faint, False)
    ]
    lines = sums_of(day).lines
    if not lines:
        parts.append(("unknown", palette.faint, False))
    # A day partly read says the least that moved.
    least = "≥ " if day.partial else ""
    for sign, (_, value), ink in zip(
        "↑↓", lines, (palette.upload[1], palette.download[1]), strict=False
    ):
        number, _, unit = value.partition(" ")
        gap = "  " if sign == "↓" else ""
        parts += [
            (f"{gap}{sign} ", ink, False),
            (f"{least}{number}", ink, False),
            (f" {unit}", palette.faint, False),
        ]
    x = start = frame.width - 2 - sum(width_of(text) for text, _, _ in parts)
    for text, ink, bold in parts:
        x = frame.write(x, y, text, ink, bold=bold)
    return start


def _draw_line(
    frame: Frame, y: int, fact: Fact, current: bool, large: int, new: bool
) -> None:
    """One fact: its time, its sign, its words, "new" and its figure."""
    palette = frame.palette
    if not fact.clock:
        frame.write(16, y, fact.text, palette.faint)
        return
    frame.write(16, y, fact.clock, palette.soft if current else palette.faint)
    # A change not known to have succeeded never wears the sign of one.
    kind = Kind.PROBLEM if fact.unfinished else fact.kind
    sign_ink = {
        Kind.ARRIVED: palette.download[1],
        Kind.PROBLEM: palette.warning,
    }.get(kind, palette.soft)
    frame.write(23, y, kind.value, sign_ink, bold=True)
    loud = current or fact.kind is Kind.PROBLEM
    room = large - 29 - width_of(fact.value)
    named = clipped(spelled(fact.instance), _NAMED)
    taken = width_of(named) + 2 if named else 0
    said = clipped(fact.text, room - (5 if new else 0) - taken)
    ink = palette.text if loud else palette.soft
    end = frame.write(25, y, said, ink, bold=current)
    if named:
        end = frame.write(end + 2, y, named, palette.faint)
    if new:
        frame.write(end + 2, y, "new", palette.faint)
    ink = palette.soft if current else palette.faint
    frame.write_right(large - 2, y, fact.value, ink)


def _rule(frame: Frame, y: int) -> None:
    for x in range(frame.width):
        frame.put(x, y, "─", frame.palette.rule)

"""The fifth tab: a year of sharing, one sign a day."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from math import sqrt

from qbit_core.features.history import HistoryDay, HistoryReport
from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.colours import Colour, along, mix
from qbit_ops.tui.canvas.frame import Frame, clipped, width_of
from qbit_ops.tui.canvas.pages.history_data import (
    day_name,
    report_of,
    sums_of,
    totals_of,
)
from qbit_ops.tui.canvas.stage import Page, Stage
from qbit_ops.tui.canvas.strokes import bar, dots, figure
from qbit_ops.tui.formatting import visible

#: The row of the month names, and those of the totals and the rule under.
_MONTHS, _TOTALS, _UPPER_RULE = 4, 13, 15
#: How high a day stands, from a little to the most.
_LEVELS = (4 | 32, 2 | 4 | 16 | 32, 63)
_FULL = dots(63)
_UNKNOWN, _NOTHING = "·", "○"


def _today() -> date:
    return datetime.now().astimezone().date()


class HistoryPage(Page):
    title = "History"
    keys = (
        ("Day Before, Day After", "← →"),
        ("Back to Today", "esc"),
    )

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        #: The day chosen, `None` for today, which moves at midnight.
        self._day: date | None = None
        self._seen: tuple[object, date] | None = None
        self._report: HistoryReport | None = None
        self._peak = 0

    # -- what is shown -------------------------------------------------------

    def advance(self, dt: float) -> None:
        reading, today = self.stage.state.history, _today()
        seen = self._seen
        if seen is not None and seen[0] is reading and seen[1] == today:
            return
        self._seen = (reading, today)
        history = reading.value
        self._report = None if history is None else report_of(history, today)
        days = self._report.days if self._report else ()
        self._peak = max((day.sent or 0 for day in days), default=0)

    @property
    def _chosen(self) -> date:
        today = self._report.until if self._report else _today()
        if self._day is None or self._report is None:
            return today
        return min(today, max(self._report.since, self._day))

    def _go_to(self, day: date) -> None:
        today = self._report.until if self._report else _today()
        self._day = None if day >= today else day

    def _step(self, days: int) -> None:
        """One day over. Past one end of the year comes the other."""
        if self._report is None:
            return
        since, count = self._report.since, len(self._report.days)
        offset = ((self._chosen - since).days + days) % count
        self._go_to(since + timedelta(days=offset))

    # -- keys ----------------------------------------------------------------

    def press_key(self, key: str) -> bool:
        self.advance(0)
        if key in ("left", "right"):
            self._step(-1 if key == "left" else 1)
        elif key == "escape" and self._day is not None:
            self._day = None
        else:
            return False
        return True

    def hints(self) -> Sequence[Hint | None]:
        if self._report is None:
            return (Hint("?", "Help"),)
        back = (Hint("esc", "Back"),) if self._day is not None else ()
        return (Hint("←→", "Day"), *back, None, Hint("?", "Help"))

    # -- the image -----------------------------------------------------------

    def draw(self, frame: Frame) -> list[Zone]:
        self.advance(0)
        report = self._report
        if report is None:
            self._draw_unread(frame)
            return []
        chosen = self._chosen
        day = report.days[(chosen - report.since).days]
        zones = self._draw_calendar(frame, report, chosen)
        self._draw_legend(frame)
        self._draw_totals(frame, report)
        _rule(frame, _UPPER_RULE)
        _rule(frame, frame.height - 9)
        self._draw_day(frame, report, day)
        return zones

    def _draw_unread(self, frame: Frame) -> None:
        failure = self.stage.state.history.failure
        if failure is None:
            return
        said = f"! The history can't be read: {visible(failure)}"
        frame.write(
            2, _MONTHS, clipped(said, frame.width - 4), frame.palette.warning
        )

    def _ink(self, frame: Frame, part: float) -> Colour:
        ramp = frame.palette.upload
        colour = along(ramp, 0.22 + 0.34 * part)
        return mix(frame.palette.background, colour, 0.4 + 0.6 * part)

    def _draw_calendar(
        self, frame: Frame, report: HistoryReport, chosen: date
    ) -> list[Zone]:
        palette, zones = frame.palette, []
        step = max(2, min(4, (frame.width - 8) // 53))
        left = frame.width - 1 - 53 * step
        monday = report.until - timedelta(days=report.until.weekday())
        for row, name in ((0, "Mon"), (2, "Wed"), (4, "Fri")):
            frame.write(2, _MONTHS + 1 + row, name, palette.faint)
        month, free = 0, 0
        for day in report.days:
            weekday = day.day.weekday()
            week = day.day - timedelta(days=weekday)
            x = left + step * (52 - (monday - week).days // 7)
            y = _MONTHS + 1 + weekday
            if day.day.month != month and day.day.day <= 7:
                month = day.day.month
                if x >= free and x + 3 < frame.width:
                    here = (day.day.year, month) == (chosen.year, chosen.month)
                    ink = palette.text if here else palette.faint
                    free = frame.write(x, _MONTHS, f"{day.day:%b}", ink) + 2
            sign, ink = self._cell(frame, day, day.day == chosen)
            frame.write(x, y, sign * (step - 1), ink)
            zones.append(
                Zone(
                    x,
                    y,
                    x + step,
                    y + 1,
                    lambda when=day.day: self._go_to(when),
                )
            )
        return zones

    def _cell(
        self, frame: Frame, day: HistoryDay, chosen: bool
    ) -> tuple[str, Colour]:
        palette = frame.palette
        if not day.sent:
            sign = _UNKNOWN if day.sent is None else _NOTHING
            if chosen:
                return "•", palette.text
            return sign, mix(palette.background, palette.faint, 0.75)
        part = sqrt(day.sent / self._peak)
        if chosen:
            return _FULL, palette.text
        level = _LEVELS[min(2, int(3 * part))]
        return dots(level), self._ink(frame, part)

    def _draw_legend(self, frame: Frame) -> None:
        palette = frame.palette
        title, ending = "Sent per day, less", f"{_UNKNOWN} unknown"
        ending += f"  {_NOTHING} nothing"
        x = frame.width - 2 - width_of(title) - width_of(ending) - 11
        x = frame.write(x, 2, title, palette.faint) + 1
        for number, level in enumerate(_LEVELS):
            ink = self._ink(frame, (number + 1) / 3)
            x = frame.write(x, 2, dots(level), ink)
        x = frame.write(x + 1, 2, "more", palette.faint)
        frame.write(x + 2, 2, ending, palette.faint)

    def _draw_totals(self, frame: Frame, report: HistoryReport) -> None:
        palette, x = frame.palette, 2
        inks = {
            "Sent": palette.upload[1],
            "Received": palette.download[1],
            "Best Day": palette.upload[1],
            "Days Known": mix(palette.background, palette.faint, 0.8),
        }
        for total in totals_of(report):
            x = frame.write(x, _TOTALS, total.sign, inks[total.name], bold=True)
            x = frame.write(x + 1, _TOTALS, total.name, palette.faint)
            x = frame.write(x + 1, _TOTALS, total.value, palette.soft) + 4
        said = self._trouble()
        if said:
            said = clipped(f"! {said}", frame.width - 4)
            frame.write(2, _TOTALS + 1, said, palette.warning)

    def _trouble(self) -> str:
        """Why the days shown may stop short of today."""
        state = self.stage.state
        if state.history.failure is not None:
            return (
                f"The history can't be read: {visible(state.history.failure)}"
            )
        if state.history_recording is False:
            return "Keep History is off: days are not recorded."
        return ""

    def _draw_day(
        self, frame: Frame, report: HistoryReport, day: HistoryDay
    ) -> None:
        """The day under the cursor: sent, less received, is what the
        buffer gained. The stroke compares it with the best day."""
        palette, y = frame.palette, frame.height - 8
        width = 36 + min(24, max(0, frame.width - 120) // 3)
        x = frame.width - 2 - width
        name = day_name(day.day, report.until, short=True)
        after = frame.write(x, y, name, palette.faint) + 2
        sums = sums_of(day)
        room = frame.width - 2 - after
        if not sums.lines:
            frame.write(after, y, "─" * room, palette.rule)
            frame.write(x, y + 2, sums.note, palette.faint)
            return
        part = (day.sent or 0) / self._peak if self._peak else 0.0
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
            figure(frame, frame.width - 2, y + 2 + line, value, ink)
        if sums.note:
            said = clipped(f"! {sums.note}", width)
            frame.write(x, y + 5, said, palette.warning)


def _rule(frame: Frame, y: int) -> None:
    for x in range(frame.width):
        frame.put(x, y, "─", frame.palette.rule)

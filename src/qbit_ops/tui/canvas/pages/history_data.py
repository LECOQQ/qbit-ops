"""What the History page says of its days and its totals.

The days are those `qbit-ops report` gives: nothing is summed again here.
A day without a reading is unknown, never zero.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import NamedTuple

from qbit_core.features.history import (
    HistoryDay,
    HistoryReport,
    RecordedHistory,
    report_history,
)
from qbit_core.shared.parsers import format_bytes
from qbit_ops.tui.canvas.figures import rounded

#: A year, today included.
DAYS = 365


def report_of(history: RecordedHistory, today: date) -> HistoryReport:
    """What `history` says of the year that ends `today`."""
    since = today - timedelta(days=DAYS - 1)
    return report_history(history, since=since, until=today)


def amount(size: int) -> str:
    return rounded(format_bytes(size))


def day_name(day: date, today: date, *, short: bool = False) -> str:
    back = (today - day).days
    if back == 0:
        return "Today"
    if back == 1:
        return "Yesterday"
    if short:
        return f"{day:%a} {day.day} {day:%b}"
    return f"{day:%A} {day.day} {day:%B}"


class Total(NamedTuple):
    sign: str
    name: str
    value: str


def totals_of(report: HistoryReport) -> tuple[Total, ...]:
    """The year in four figures."""
    known = [day for day in report.days if day.sent is not None]
    best = max(known, key=lambda day: day.sent or 0, default=None)
    sent = "unknown" if report.sent is None else amount(report.sent)
    received = "unknown" if report.received is None else amount(report.received)
    totals = [Total("↑", "Sent", sent), Total("↓", "Received", received)]
    if best is not None and best.sent:
        said = f"{amount(best.sent)}, {best.day:%b} {best.day.day}"
        totals.append(Total("●", "Best Day", said))
    said = f"{report.days_known} of {len(report.days)}"
    totals.append(Total("●", "Days Known", said))
    return tuple(totals)


class DaySums(NamedTuple):
    """The amounts of one day, in words. `lines` is empty when unknown."""

    lines: tuple[tuple[str, str], ...]
    note: str = ""


def sums_of(day: HistoryDay) -> DaySums:
    if day.sent is None or day.received is None:
        return DaySums((), "Unknown: qbit-ops was not recording.")
    net = day.sent - day.received
    gain = "Buffer gained" if net >= 0 else "Buffer spent"
    note = ""
    if day.partial:
        note = "More moved while nothing was read."
    return DaySums(
        (
            ("Sent", amount(day.sent)),
            ("Received", amount(day.received)),
            (gain, amount(abs(net))),
        ),
        note,
    )

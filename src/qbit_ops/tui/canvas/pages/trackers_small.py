"""The Trackers page in a window smaller than 120 x 36: its titles, one line
per tracker, and what is said of the one under the cursor.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial

from qbit_core.shared.parsers import format_byte_rate
from qbit_ops.tui.canvas import narrow
from qbit_ops.tui.canvas.chrome import Zone
from qbit_ops.tui.canvas.colours import Colour, mix
from qbit_ops.tui.canvas.figures import counted, ratio, rounded
from qbit_ops.tui.canvas.flow import strength
from qbit_ops.tui.canvas.frame import Frame, clipped, width_of
from qbit_ops.tui.canvas.pages.trackers_data import (
    ORDERS,
    Condition,
    Order,
    Tracker,
    Verdict,
    seeding_time,
    signed_size,
    size,
)
from qbit_ops.tui.canvas.strokes import figure, wave
from qbit_ops.tui.canvas.window import capped

_TITLES = (
    ("name", "Name"),
    ("state", "State"),
    ("torrents", "Torrents"),
    ("flow", "Flow"),
    ("sent", "Sent"),
    ("received", "Received"),
    ("buffer", "Buffer"),
    ("ratio", "Ratio"),
)


def _without_column(columns: narrow.TrackerColumns, order: Order) -> bool:
    """Whether the list is sorted by a figure that has no column here: the
    flow then gives it its place."""
    field = order.field
    return field in ("ratio", "sent", "received") and field not in columns.spans


def draw_titles(
    frame: Frame,
    columns: narrow.TrackerColumns,
    order: Order,
    *,
    reverse: bool,
    press: Callable[[Order], object],
) -> list[Zone]:
    palette, zones = frame.palette, []
    orders = {one.field: one for one in ORDERS}
    for column, title in _TITLES:
        if column != "name" and column not in columns.spans:
            continue
        field = "" if column == "flow" else column
        if column == "flow" and _without_column(columns, order):
            title, field = order.field.title(), order.field
        sorts = field == order.field
        said = f"{title} {'↑' if reverse else '↓'}" if sorts else title
        x = 3
        if column == "state":
            x = columns.spans[column][0]
        elif column != "name":
            x = columns.spans[column][1] - width_of(said)
        ink = palette.soft if sorts else palette.faint
        end = frame.write(x, 4, said, ink)
        if field:
            zones.append(Zone(x, 4, end, 5, partial(press, orders[field])))
    return zones


def draw_row(
    frame: Frame,
    columns: narrow.TrackerColumns,
    order: Order,
    y: int,
    tracker: Tracker,
    now: tuple[float, float],
    *,
    here: bool,
) -> None:
    """`now` is what the tracker's torrents send and receive."""
    palette, figures, spans = frame.palette, tracker.figures, columns.spans
    faint = palette.soft if here else palette.faint
    off = tracker.condition is Condition.OFF
    quiet = faint if off else palette.soft
    clear = palette.text if here else quiet
    ink = palette.text if here or not off else palette.faint
    name = clipped(tracker.name, columns.name)
    frame.write(3, y, name, ink, bold=here)
    x, end = spans["state"]
    if tracker.condition.sign:
        ink = palette.warning
        if tracker.condition is Condition.SILENT:
            ink = palette.error
        x = frame.write(x, y, tracker.condition.sign, ink, bold=True) + 1
    frame.write(x, y, clipped(tracker.said, end - x), quiet)
    count = counted(figures.torrent_count)
    frame.write_right(spans["torrents"][1], y, count, clear)
    _draw_flow(frame, columns, order, y, tracker, now, (clear, faint))
    for column, ramp, value in (
        ("sent", palette.upload, figures.uploaded_bytes),
        ("received", palette.download, figures.downloaded_bytes),
    ):
        if column in spans:
            tint = mix(faint, ramp[1], 0.5)
            end = spans[column][1]
            figure(frame, end, y, size(value), tint, unit_ink=faint)
    buffer = signed_size(figures.buffer_bytes)
    end = spans["buffer"][1]
    figure(frame, end, y, buffer, clear, unit_ink=faint)
    if "ratio" in spans:
        start, end = spans["ratio"]
        said = _ratio(figures.aggregate_ratio, end - start)
        frame.write_right(end, y, said, clear)


def _ratio(value: float | None, cells: int) -> str:
    """A ratio for a column of `cells`: "none" when nothing was received,
    without its decimals when they do not fit."""
    if value is None:
        return "none"
    said = ratio(value)
    return said if width_of(said) <= cells else f"{value:.0f}"


def _draw_flow(
    frame: Frame,
    columns: narrow.TrackerColumns,
    order: Order,
    y: int,
    tracker: Tracker,
    now: tuple[float, float],
    inks: tuple[Colour, Colour],
) -> None:
    """The way most moves and how fast, without the wave."""
    start, end = columns.spans["flow"]
    clear, faint = inks
    if _without_column(columns, order):
        figures = tracker.figures
        value = _ratio(figures.aggregate_ratio, end - start)
        if order.field == "sent":
            value = size(figures.uploaded_bytes)
        elif order.field == "received":
            value = size(figures.downloaded_bytes)
        figure(frame, end, y, value, clear, unit_ink=faint)
        return
    sent, received = now
    rate = max(sent, received)
    if rate <= 0:
        return
    receives = received > sent
    ramp = frame.palette.download if receives else frame.palette.upload
    frame.write(start, y, "↓" if receives else "↑", mix(faint, ramp[1], 0.7))
    glow = min(1.0, 0.45 + 0.8 * strength(rate, 9 * 1024**2))
    said = rounded(format_byte_rate(int(rate)).replace("iB/s", ""))
    figure(frame, end, y, said, mix(faint, ramp[1], glow), unit_ink=faint)


def draw_detail(
    frame: Frame,
    tracker: Tracker,
    told: Verdict,
    y: int,
    *,
    remedy: tuple[str, str, Callable[[], object]] | None,
    trail: Sequence[tuple[float, float]],
    now: tuple[float, float],
    floor: float,
) -> list[Zone]:
    """What happens and what to do, the figures side by side, then the flow
    when the window has lines left for it."""
    palette, figures, zones = frame.palette, tracker.figures, []
    right = frame.width - 2
    if remedy is not None:
        said, _, press = remedy
        start = right - width_of(said) - 4
        for column in range(start, right):
            frame.paint(column, y, 1, palette.panel)
        x = frame.write(start + 1, y, "r", palette.text, bold=True) + 1
        frame.write(x, y, said, palette.soft)
        zones.append(Zone(start, y, right, y + 1, press))
        right = start - 2
    frame.write(2, y, clipped(tracker.name, right - 2), palette.text, bold=True)
    x = 2
    if told.sign:
        ink = palette.warning
        if tracker.condition is Condition.SILENT:
            ink = palette.error
        x = frame.write(x, y + 1, told.sign, ink, bold=True) + 1
    room = frame.width - 2 - x
    ink = palette.text if told.sign else palette.soft
    frame.write(x, y + 1, clipped(told.phrase, room), ink)
    # The answer takes a second line when the figures keep theirs.
    advice = [clipped(told.advice, room)] if told.advice else []
    most = max(1, min(2, frame.height - 7 - y - len(advice)))
    said = capped(told.answer, room, most) + advice
    for line, text in enumerate(said, start=y + 2):
        frame.write(x, line, text, palette.faint)
    y += 3 + max(len(said), frame.height > narrow.MIN_HEIGHT)
    x = 2
    for title, value, ink in (
        ("Size", size(figures.total_size_bytes), palette.text),
        ("Sent", size(figures.uploaded_bytes), palette.upload[1]),
        ("Received", size(figures.downloaded_bytes), palette.download[1]),
        ("Only Here", counted(figures.exclusive_torrent_count), palette.text),
        (
            "Seeding Time",
            seeding_time(figures.seeding_time_total_seconds),
            palette.text,
        ),
    ):
        cells = max(width_of(title), width_of(value))
        if x + cells <= frame.width - 2:
            number, _, unit = value.partition(" ")
            frame.write(x, y, title, palette.faint)
            end = frame.write(x, y + 1, number, ink)
            frame.write(end + 1, y + 1, unit, palette.faint)
        x += cells + 4
    _draw_wave(frame, y + 3, trail, now, floor)
    return zones


def _draw_wave(
    frame: Frame,
    y: int,
    trail: Sequence[tuple[float, float]],
    now: tuple[float, float],
    floor: float,
) -> None:
    palette = frame.palette
    height = min(12, frame.height - 4 - y)
    if height < 3:
        return
    x = frame.write(2, y, "Flow", palette.faint) + 3
    width = frame.width - 4
    trail = trail[-2 * width :]
    sent = max((up for up, _ in trail), default=0.0)
    received = max((down for _, down in trail), default=0.0)
    if max(sent, received) < 1:
        frame.write(x, y, "Nothing is moving", palette.soft)
        return
    for arrow, ramp, rate, peak in (
        ("↑", palette.upload, now[0], sent),
        ("↓", palette.download, now[1], received),
    ):
        if peak >= 1:
            number, _, unit = format_byte_rate(int(rate)).partition(" ")
            x = frame.write(x, y, arrow, ramp[1]) + 1
            x = frame.write(x, y, number, ramp[1], bold=True) + 1
            x = frame.write(x, y, unit, palette.faint) + 3
    below = 0
    if received >= 1:
        below = height if sent < 1 else max(1, height // 3)
    above = height - below
    wave(frame, 2, y + 1, width, trail, above=above, below=below, floor=floor)

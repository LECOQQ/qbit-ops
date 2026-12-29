"""The Overview of a small window: what matters in a column at the left,
under the name, and the globe in the room beside it."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from qbit_core.shared.parsers import format_byte_rate, format_bytes
from qbit_ops.tui.canvas import narrow
from qbit_ops.tui.canvas.colours import Colour, mix
from qbit_ops.tui.canvas.figures import (
    counted,
    plural,
    ratio,
    short_rate,
    time_left,
)
from qbit_ops.tui.canvas.flow import CountryFlow, strength
from qbit_ops.tui.canvas.frame import Frame, clipped, width_of
from qbit_ops.tui.canvas.pages.overview_data import (
    Attention,
    Disk,
    OverviewData,
    Severity,
    rate_words,
    short_paths,
)
from qbit_ops.tui.canvas.strokes import bar, figure, wave

#: The column a section ends at, where its figures stand.
_END = narrow.OVERVIEW_COLUMN
#: The row of the chosen country, which takes the place of the sections.
_COUNTRY = 11


def draw_rates(
    frame: Frame,
    rates: Sequence[tuple[float, float] | None],
    now: tuple[float, float] | None,
    limited: bool,
    floor: float,
) -> None:
    """The two rates on one line, their curve under it."""
    palette, x = frame.palette, 2
    for sign, way, ramp in (
        ("↑", 0, palette.upload),
        ("↓", 1, palette.download),
    ):
        x = frame.write(x, 7, sign, ramp[1]) + 1
        if now is None:
            x = frame.write(x, 7, "unknown", palette.faint) + 3
            continue
        number, _, unit = format_byte_rate(int(now[way])).partition(" ")
        x = frame.write(x, 7, f"{number:>4}", ramp[1], bold=True) + 1
        x = frame.write(x, 7, unit, palette.faint) + 3
    if limited:
        frame.write(2, 10, "Alternative limits are on", palette.warning)
    wave(frame, 2, 8, _END - 2, rates, above=1, below=1, floor=floor)


def draw_counts(frame: Frame, countries: int, peers: int) -> None:
    """With no room for their list, how many countries and peers, in the
    corners the globe leaves empty."""
    palette, y = frame.palette, frame.height - 4
    count = counted(countries)
    after = frame.write(frame.width - 12 - len(count), y, count)
    word = "country" if countries == 1 else "countries"
    frame.write(after + 1, y, word, palette.faint)
    after = frame.write(_END + 6, y, counted(peers))
    frame.write(after + 1, y, "peer" if peers == 1 else "peers", palette.faint)


def draw_said(
    frame: Frame, place: narrow.Countries | None, said: str, ink: Colour
) -> None:
    """Why no country stands where they would."""
    x, y = (place.x, place.y) if place else (_END + 6, frame.height - 4)
    frame.write(x, y, said, ink)


def draw_countries(
    frame: Frame,
    place: narrow.Countries,
    flows: Sequence[CountryFlow],
    chosen: str | None,
    name_of: Callable[[str], str],
    floor: float,
) -> None:
    palette = frame.palette
    x, y, width, count = place
    end = x + width
    after = frame.write(x, y, counted(len(flows)))
    word = "country" if len(flows) == 1 else "countries"
    frame.write(after + 1, y, word, palette.faint)
    peers = plural(sum(flow.peers for flow in flows), "peer")
    figure(frame, end, y, peers, palette.text)
    codes = [flow.code for flow in flows]
    first = 0
    if chosen in codes:
        first = max(0, codes.index(chosen) - count + 1)
    peak = max(floor, max(flow.total for flow in flows))
    for row, flow in enumerate(flows[first : first + count], start=y + 2):
        mine = flow.code == chosen
        if mine:
            frame.write(x - 2, row, "▎")
        ink = palette.text if mine else palette.soft
        name = clipped(name_of(flow.code), width - 12)
        frame.write(x, row, name, ink, bold=mine)
        for column, rate, ramp in (
            (end - 6, flow.sent, palette.upload),
            (end, flow.received, palette.download),
        ):
            glow = 0.35 + 0.65 * strength(rate, peak)
            shade = ramp[1] if mine else mix(palette.faint, ramp[1], glow)
            frame.write_right(column, row, short_rate(rate), shade, bold=mine)
        frame.appear(x, row, width, 1, flow.reveal)


def draw_section(
    frame: Frame,
    data: OverviewData,
    section: tuple[str, int, int],
    here: int | None,
    suffix: Callable[[Attention], str],
    in_all: bool,
) -> None:
    """One section of the column: its title, then a line per thing. `here`
    is the row under the cursor; `in_all` says a disk is an instance."""
    name, top, lines = section
    palette = frame.palette
    whole = here == top
    ink = palette.text if whole else palette.faint
    after = frame.write(2, top, name, ink, bold=whole)
    if name == "Disks" and not lines:
        _disks_beside(frame, data.disks, after + 3, top, in_all)
        return
    if not lines:
        frame.write(2, top + 1, "nothing", palette.soft)
        return
    if name == "Needs you":
        for y, one in enumerate(data.attention, start=top + 1):
            _attention(frame, y, one, suffix(one), y == here)
    elif name == "Arriving":
        for y, arrival in enumerate(data.arrivals, start=top + 1):
            mine = y == here
            left = time_left(arrival.seconds_left)
            if arrival.limited:
                left = "limited"
            frame.write(
                2,
                y,
                clipped(arrival.name, _END - 17),
                palette.text if mine else palette.soft,
                bold=mine,
            )
            bar(frame, _END - 14, y, 6, arrival.progress, palette.download)
            figure(frame, _END, y, left, palette.text)
    elif name == "Library":
        _library(frame, data, top + 1)
    else:
        _disks(frame, data.disks, top + 1)


def _attention(
    frame: Frame, y: int, one: Attention, suffix: str, mine: bool
) -> None:
    palette = frame.palette
    ink = palette.warning
    if one.severity is Severity.ERROR:
        ink = palette.error
    frame.write(2, y, one.severity.value, ink, bold=True)
    title = clipped(one.title, _END - 6 - width_of(suffix))
    frame.write(4, y, title, bold=mine)
    frame.write_right(_END, y, suffix, palette.faint)


def _library(frame: Frame, data: OverviewData, top: int) -> None:
    palette = frame.palette
    frame.write(2, top, "Seeding", palette.soft)
    said = f"{counted(data.seeding)} of {counted(data.torrents)}"
    frame.write_right(_END, top, said)
    for y, label, amount, ink in (
        (top + 1, "Sent", data.sent_bytes, palette.upload[1]),
        (top + 2, "Received", data.received_bytes, palette.download[1]),
    ):
        frame.write(2, y, label, palette.soft)
        if amount is None:
            frame.write_right(_END, y, "–", palette.faint)
        else:
            start = figure(frame, _END, y, format_bytes(amount), ink)
            if data.partial:
                frame.write_right(start - 1, y, "≥", ink)
    frame.write(2, top + 3, "Ratio", palette.soft)
    frame.write_right(_END, top + 3, ratio(data.ratio))


def _free(disk: Disk) -> str:
    if disk.free_bytes is None:
        return "unknown"
    return format_bytes(disk.free_bytes)


def _disks(frame: Frame, disks: Sequence[Disk], top: int) -> None:
    palette = frame.palette
    said = [
        "unknown" if one.free_bytes is None else f"{_free(one)} free"
        for one in disks
    ]
    room = _END - 4 - max(map(len, said), default=0)
    labels = short_paths(tuple(one.label for one in disks), room)
    for number, disk in enumerate(disks):
        y = top + number
        frame.write(2, y, labels[number], palette.soft)
        if disk.free_bytes is None:
            frame.write_right(_END, y, said[number], palette.faint)
        else:
            figure(frame, _END, y, said[number], palette.text)


def _without_decimal(said: str, least: float) -> str:
    """A size as a whole number, when it is `least` or more."""
    number, space, unit = said.partition(" ")
    if "." in number and float(number) >= least:
        number = f"{float(number):.0f}"
    return f"{number}{space}{unit}"


def _taken(labels: Sequence[str], said: Sequence[str]) -> int:
    """The cells every disk side by side takes."""
    cells = sum(map(width_of, labels)) + sum(map(len, said))
    return cells + 3 * len(said) - 2


def _disks_beside(
    frame: Frame, disks: Sequence[Disk], x: int, y: int, in_all: bool
) -> None:
    """The disks side by side, when they have no line each."""
    palette = frame.palette
    labels = short_paths(tuple(one.label for one in disks), 16)
    figures = [_free(one) for one in disks]
    # With no room for them all, the decimals go before a disk does,
    # first those that say the least.
    for least in (10, 0):
        if x + _taken(labels, figures) > _END:
            figures = [_without_decimal(_free(one), least) for one in disks]
    known = [one.free_bytes for one in disks if one.free_bytes is not None]
    # Instances that still do not fit: what they have in all, over one of
    # them alone. A figure not read leaves no sum to give.
    if (
        in_all
        and len(known) == len(disks)
        and x + _taken(labels, figures) > _END
    ):
        total = format_bytes(sum(known))
        figure(frame, x + len(total), y, total, palette.text)
        frame.write(x + len(total) + 1, y, "free in all", palette.faint)
        return
    for number, (label, said) in enumerate(zip(labels, figures, strict=True)):
        more = f"+{len(disks) - number} more"
        kept = 0 if number == len(disks) - 1 else len(more) + 2
        if x + width_of(label) + 1 + len(said) + kept > _END:
            frame.write(x, y, more, palette.faint)
            return
        x = frame.write(x, y, label, palette.soft) + 1
        figure(frame, x + len(said), y, said, palette.text)
        x += len(said) + 2


def draw_country(
    frame: Frame,
    name: str,
    flow: CountryFlow,
    torrents: int,
    moving: Sequence[tuple[str, int, bool]],
) -> None:
    """The chosen country, in place of the sections: `moving` is its
    torrents at work, each with its rate and whether it sends."""
    palette = frame.palette
    said = f"{plural(flow.peers, 'peer')}, {plural(torrents, 'torrent')}"
    frame.write_right(_END, _COUNTRY, said, palette.faint)
    frame.write(2, _COUNTRY, clipped(name, _END - 3 - len(said)), bold=True)
    x = 2
    for sign, rate, ramp in (
        ("↑", flow.sent, palette.upload),
        ("↓", flow.received, palette.download),
    ):
        if rate >= 1:
            number, _, unit = format_byte_rate(int(rate)).partition(" ")
            x = frame.write(x, _COUNTRY + 1, sign, ramp[1]) + 1
            x = frame.write(x, _COUNTRY + 1, number, ramp[1], bold=True) + 1
            x = frame.write(x, _COUNTRY + 1, unit, palette.faint) + 3
    if x == 2:
        frame.write(2, _COUNTRY + 1, "Nothing moving", palette.faint)
    frame.write(2, _COUNTRY + 3, "Moving Now", palette.faint)
    top = _COUNTRY + 4
    shown = moving[: max(0, frame.height - 18)]
    if not shown:
        frame.write(2, top, "nothing", palette.soft)
    for y, (torrent, rate, sends) in enumerate(shown, start=top):
        ramp = palette.upload if sends else palette.download
        start = figure(frame, _END, y, rate_words(rate), ramp[1])
        frame.write(2, y, clipped(torrent, start - 3), palette.soft)

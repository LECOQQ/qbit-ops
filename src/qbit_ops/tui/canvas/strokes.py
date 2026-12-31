"""What every page draws with: bars, waves, figures, and the name."""

from __future__ import annotations

import math
from collections.abc import Sequence
from functools import lru_cache

from qbit_ops.tui.canvas.colours import (
    Colour,
    Ramp,
    across,
    along,
    eased,
    mix,
)
from qbit_ops.tui.canvas.frame import Frame

#: A cell holds two dots across and four down, one bit each.
DOT_BITS = {
    (0, 0): 0x01,
    (0, 1): 0x02,
    (0, 2): 0x04,
    (0, 3): 0x40,
    (1, 0): 0x08,
    (1, 1): 0x10,
    (1, 2): 0x20,
    (1, 3): 0x80,
}


def dots(bits: int) -> str:
    return chr(0x2800 + bits)


def bar(
    frame: Frame, x: int, y: int, width: int, part: float, ramp: Ramp
) -> None:
    """A thin bar, exact to half a cell, brighter towards its end."""
    filled = max(0, min(2 * width, round(part * 2 * width)))
    for column in range(width):
        if 2 * column + 1 < filled:
            strength = 0.28 + 0.36 * (2 * column + 2) / filled
            frame.put(x + column, y, "━", along(ramp, strength))
        elif 2 * column + 1 == filled:
            frame.put(x + column, y, "╾", along(ramp, 0.64))
        else:
            frame.put(x + column, y, "─", frame.palette.line)


def figure(
    frame: Frame,
    end: int,
    y: int,
    text: str,
    ink: Colour,
    *,
    bold: bool = False,
    unit_ink: Colour | None = None,
) -> int:
    """A number and its unit, stopping before `end`: the number carries
    the colour, with its "≥" when it has one, the unit steps back. Returns
    where it starts."""
    least = "≥ " if text.startswith("≥ ") else ""
    number, _, unit = text.removeprefix(least).partition(" ")
    if unit:
        quiet = unit_ink or frame.palette.faint
        end = frame.write_right(end, y, unit, quiet) - 1
    return frame.write_right(end, y, least + number, ink, bold=bold)


def wave(
    frame: Frame,
    x: int,
    y: int,
    width: int,
    rates: Sequence[tuple[float, float] | None],
    *,
    above: int,
    below: int,
    floor: float,
) -> None:
    """The latest rates, two per cell: sent on `above` lines over the axis,
    received on `below` lines under it. `floor` is the rate that fills a
    quiet graph.

    A second when nothing moved is a dot of the axis; one that was not
    measured, `None`, is a gap.
    """
    recent = list(rates[-2 * width :])
    recent = [None] * (2 * width - len(recent)) + recent
    top = max([floor, *(max(pair) for pair in recent if pair is not None)])
    ramps = (frame.palette.upload, frame.palette.download)
    for column in range(width):
        age = 0.3 + 0.7 * column / width
        pair = recent[2 * column : 2 * column + 2]
        axis = sum(
            DOT_BITS[side, 3 if above else 0]
            for side, rate in enumerate(pair)
            if rate is not None
        )
        if axis:
            row = y + max(0, above - 1)
            frame.put(x + column, row, dots(axis), frame.palette.line)
        for way, (ramp, rows) in enumerate(
            zip(ramps, (above, below), strict=True)
        ):
            heights = [
                0 if rate is None else _dots_high(rate[way], top, rows)
                for rate in pair
            ]
            for row in range(rows):
                bits = _wave_bits(heights, row, down=bool(way))
                if not bits:
                    break
                strength = 0.42 + 0.3 * row / (rows - 1) if rows > 1 else 0.62
                frame.put(
                    x + column,
                    y + above + row if way else y + above - 1 - row,
                    dots(bits),
                    mix(frame.palette.background, along(ramp, strength), age),
                )


def _dots_high(rate: float, top: float, rows: int) -> int:
    """How many dots a rate stands for. Anything moving shows one, and a
    single line stops short of the one above it."""
    full = 4 * rows if rows > 1 else 3
    return max(1, round(full * rate / top)) if rate >= 1 else 0


def _wave_bits(heights: list[int], row: int, *, down: bool) -> int:
    bits = 0
    for side, height in enumerate(heights):
        for dot in range(4):
            if height > 4 * row + dot:
                bits |= DOT_BITS[side, dot if down else 3 - dot]
    return bits


# -- the name ----------------------------------------------------------

_NAME = """
        ##                               |
        ##       ## ##                   |
        ##       ## ##                   |
        ##          ##                   |
 ###### ######   ## ####          #####  ######   #####|
####### #######  ## ####         ####### ####### ######|
##   ## ##   ##  ## ##           ##   ## ##   ## ##    |
##   ## ##   ##  ## ##   ======  ##   ## ##   ## ##### |
##   ## ##   ##  ## ##   ======  ##   ## ##   ##  #####|
##   ## ##   ##  ## ##           ##   ## ##   ##     ##|
####### #######  ## ####         ####### ####### ######|
 ###### ######   ##  ###          #####  ######  ##### |
     ##                                  ##            |
     ##                                  ##            |
     ##                                  ##            |
     ##                                  ##            |
"""


class _Name:
    """The name as cells: the bits of each, and where its dash stands."""

    def __init__(self) -> None:
        lines = [line.rstrip("|") for line in _NAME.strip("\n").split("\n")]
        self.width = max(map(len, lines)) // 2 + 1
        padded = [line.ljust(2 * self.width) for line in lines]
        self.rows = [
            [
                sum(
                    bit
                    for (i, j), bit in DOT_BITS.items()
                    if padded[top + j][2 * column + i] != " "
                )
                for column in range(self.width)
            ]
            for top in range(0, len(lines), 4)
        ]
        dash = [
            index // 2
            for line in lines
            for index, character in enumerate(line)
            if character == "="
        ]
        self.dash_start, self.dash_end = min(dash), max(dash)


@lru_cache(1)
def _name() -> _Name:
    return _Name()


def draw_name(frame: Frame, x: int, y: int, age: float) -> None:
    """The name, written from left to right in its first second."""
    name, palette = _name(), frame.palette
    first, light, pale, last = palette.brand
    for column in range(name.width):
        strength = round(10 * eased((age - 0.3 - 0.03 * column) / 0.5)) / 10
        if not strength:
            break
        if column < name.dash_start:
            ink = mix(first, light, (column / name.dash_start) ** 1.3)
        elif column > name.dash_end:
            left = name.width - 1 - column
            tail = name.width - 1 - name.dash_end
            ink = mix(last, pale, (left / tail) ** 1.3)
        else:
            ink = palette.text
        ink = mix(palette.background, ink, strength)
        for row, bits in enumerate(name.rows):
            if bits[column]:
                frame.put(x + column, y + row, dots(bits[column]), ink)


# -- the star ----------------------------------------------------------


@lru_cache(4)
def star(width: int) -> tuple[tuple[int, ...], ...]:
    """A five-branched star `width` dots wide, as the bits of its cells."""
    radius = width / 2 / math.cos(math.radians(18))
    corners = []
    for corner in range(10):
        reach = radius if corner % 2 == 0 else 0.46 * radius
        angle = math.pi * corner / 5
        x = width / 2 + reach * math.sin(angle)
        corners.append((x, radius - reach * math.cos(angle)))
    height = math.ceil((radius + radius * math.cos(math.radians(36))) / 4)
    return tuple(
        tuple(
            sum(
                bit
                for (i, j), bit in DOT_BITS.items()
                if _is_inside(corners, 2 * column + i + 0.5, 4 * row + j + 0.5)
            )
            for column in range((width + 1) // 2)
        )
        for row in range(height)
    )


def _is_inside(corners: list[tuple[float, float]], x: float, y: float) -> bool:
    inside = False
    for (x0, y0), (x1, y1) in zip(
        corners, corners[1:] + corners[:1], strict=True
    ):
        if (y0 > y) != (y1 > y) and x < (x1 - x0) * (y - y0) / (y1 - y0) + x0:
            inside = not inside
    return inside


def draw_star(frame: Frame, x: int, y: int, width: int, age: float) -> int:
    """The star, lit from left to right. Returns how many lines it takes."""
    rows = star(width)
    cells = len(rows[0])
    for column in range(cells):
        strength = eased(1.6 * age / 0.7 - 0.6 * column / cells)
        if not strength:
            continue
        ink = mix(
            frame.palette.background,
            across(frame.palette.brand, column / (cells - 1)),
            round(8 * strength) / 8,
        )
        for row, bits in enumerate(rows):
            if bits[column]:
                frame.put(x + column, y + row, dots(bits[column]), ink)
    return len(rows)

"""What surrounds every page: the tabs, the instance, and the footer."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import NamedTuple

from qbit_ops.tui.canvas.colours import Colour, across, mix
from qbit_ops.tui.canvas.frame import Frame, clipped, width_of

BOTH_TABS = "tab/shift tab"

#: What gives way first in a footer too narrow: everyone knows the arrows,
#: and the help keeps every key.
_GIVE_WAY = ("↑↓", "↑↓←→", "q", BOTH_TABS, "+", "←→", "space")


class Hint(NamedTuple):
    """A key and what it does, as a footer shows them."""

    key: str
    label: str


class Zone(NamedTuple):
    """A part of the image that answers a click."""

    left: int
    top: int
    right: int
    bottom: int
    press: Callable[[], object]

    def holds(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


class Corner(NamedTuple):
    """The instance on screen: its name and how it is doing."""

    name: str
    sign: str
    colour: Colour


def draw_tabs(frame: Frame, titles: Sequence[str], current: int) -> list[int]:
    """The tabs and the line under them. Returns where each one starts, and
    where the last one ends."""
    palette = frame.palette
    for column in range(frame.width):
        frame.put(column, 1, "─", palette.rule)
    x, starts = 2, []
    for number, title in enumerate(titles):
        starts.append(x)
        x = frame.write(x, 0, str(number + 1), palette.faint) + 1
        chosen = number == current
        ink = palette.text if chosen else palette.soft
        end = frame.write(x, 0, title, ink, bold=chosen)
        if chosen:
            for column in range(x, end):
                part = (column - x) / (end - x)
                frame.put(column, 1, "━", across(palette.brand, part))
        x = end + (3 if frame.width >= 120 else 2)
    return [*starts, x]


def draw_corner(frame: Frame, corner: Corner, after: int) -> None:
    """The instance, at the far right, its health underlining its name."""
    palette = frame.palette
    name = clipped(corner.name, max(1, frame.width - after - 8))
    end = frame.width - 2
    start = end - width_of(name) - 2
    frame.write(start, 0, corner.sign, corner.colour, bold=True)
    frame.write(start + 2, 0, name, palette.text, bold=True)
    for column in range(start, end):
        part = 0.9 * (column - start + 1) / (end - start)
        frame.put(column, 1, "━", mix(palette.rule, corner.colour, part))


def draw_footer(
    frame: Frame, hints: Sequence[Hint | None], always: Sequence[Hint] = ()
) -> list[tuple[int, int, str]]:
    """The keys of the page, then those of everywhere. `None` is a little
    air between two groups. Returns where each key is, to be clicked."""
    row = frame.height - 1
    for column in range(frame.width):
        frame.put(column, row - 1, "─", frame.palette.rule)
    end = frame.width + 1 - sum(_width(hint) + 3 for hint in always)
    shown = _fitting(hints, end)
    gap = 3 if _footer_width(shown, 3) <= end else 2
    spare = end - _footer_width(shown, gap)
    air = max(0, min(3, spare // max(1, shown.count(None))))
    places, x = [], 2
    for hint in shown:
        if hint is None:
            x += air
            continue
        after = _write_hint(frame, x, row, hint)
        places.append((x, after, hint.key))
        x = after + gap
    x = end
    for hint in always:
        after = _write_hint(frame, x, row, hint)
        places.append((x, after, hint.key))
        x = after + 3
    return places


def _fitting(hints: Sequence[Hint | None], end: int) -> list[Hint | None]:
    shown = list(hints)
    for key in _GIVE_WAY:
        if _footer_width(shown, 2) <= end:
            break
        if key == BOTH_TABS:
            shown = [
                Hint("tab", hint.label) if hint and hint.key == key else hint
                for hint in shown
            ]
        else:
            shown = [hint for hint in shown if hint is None or hint.key != key]
    return shown


def _footer_width(hints: Sequence[Hint | None], gap: int) -> int:
    return 2 + sum(_width(hint) + gap for hint in hints if hint)


def _width(hint: Hint) -> int:
    return width_of(hint.key) + 1 + width_of(hint.label)


def _write_hint(frame: Frame, x: int, row: int, hint: Hint) -> int:
    palette = frame.palette
    x = frame.write(x, row, hint.key, palette.soft, bold=True)
    return frame.write(x + 1, row, hint.label, palette.faint)

"""A list longer than the screen: its views, its cursor, and its end."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import NamedTuple

from qbit_ops.tui.canvas.chrome import Zone
from qbit_ops.tui.canvas.colours import eased, mix
from qbit_ops.tui.canvas.figures import counted
from qbit_ops.tui.canvas.frame import Frame


class View(NamedTuple):
    """One way to look at a list. `alarms`: a count to act on."""

    title: str
    count: int
    alarms: bool = False


class Listing:
    """Which lines are on screen, and the one under the cursor.

    The cursor follows its line when the list is sorted again under it. It
    stays at the top until it is moved: the first line is then what matters.
    """

    def __init__(self) -> None:
        self.keys: Sequence[str] = ()
        self.cursor = self.first = 0
        self.rows = 1
        self.followed: str | None = None

    @property
    def current(self) -> str | None:
        return self.keys[self.cursor] if self.keys else None

    @property
    def shown(self) -> range:
        return range(self.first, min(len(self.keys), self.first + self.rows))

    @property
    def goes_on(self) -> bool:
        """Whether lines follow the last one on screen."""
        return self.first + self.rows < len(self.keys)

    def show(self, keys: Sequence[str]) -> None:
        """The list is now `keys`, one per line."""
        self.keys = keys
        if self.followed in keys:
            self.cursor = keys.index(self.followed)
        self._settle()
        if self.followed is not None:
            self.followed = self.current

    def fit(self, rows: int) -> None:
        """`rows` lines are on screen."""
        self.rows = max(1, rows)
        self._settle()

    def reset(self, follow: str | None = None) -> None:
        """Back to the top, or to the line `follow` of the next list."""
        self.cursor = self.first = 0
        self.followed = follow

    def go_to(self, line: int) -> None:
        self.cursor = line
        self._settle()
        self.followed = self.current

    def press_key(self, key: str) -> bool:
        page, last = self.rows - 1, len(self.keys) - 1
        line = {
            "up": self.cursor - 1,
            "down": self.cursor + 1,
            "pageup": self.cursor - page,
            "pagedown": self.cursor + page,
            "home": 0,
            "end": last,
        }.get(key)
        if line is None:
            return False
        self.go_to(line)
        return True

    def _settle(self) -> None:
        last = max(0, len(self.keys) - 1)
        self.cursor = max(0, min(last, self.cursor))
        self.first = max(self.cursor - self.rows + 1, self.first)
        self.first = max(0, min(self.cursor, last + 1 - self.rows, self.first))


def draw_views(
    frame: Frame,
    y: int,
    views: Sequence[View],
    chosen: int,
    press: Callable[[int], object],
    gap: int = 3,
) -> list[Zone]:
    palette, zones, x = frame.palette, [], 2
    for number, view in enumerate(views):
        here = number == chosen
        ink = palette.text if here else palette.faint
        end = frame.write(x, y, view.title, ink, bold=here)
        ink = palette.soft if here else palette.faint
        if view.alarms and view.count:
            ink = palette.warning
        end = frame.write(end + 1, y, counted(view.count), ink)
        zones.append(
            Zone(x - 1, y, end + 1, y + 1, lambda number=number: press(number))
        )
        x = end + gap
    return zones


def draw_cursor(frame: Frame, y: int, width: int) -> None:
    """The line under the cursor: a glow that dies out to the right."""
    palette = frame.palette
    for x in range(width):
        part = round(12 * eased(x / frame.width)) / 12
        frame.paint(x, y, 1, mix(palette.cursor, palette.background, part))
    frame.put(0, y, "▎", palette.text)


def draw_flash(frame: Frame, y: int, width: int, part: float) -> None:
    """A line which just changed: its paper brightens, by `part`."""
    palette = frame.palette
    bright = mix(palette.background, palette.text, 0.26)
    for x in range(width):
        frame.paint(x, y, 1, mix(frame.rows[y][x].paper, bright, part))


def fade_end(frame: Frame, listing: Listing, y: int, width: int) -> None:
    """The last two lines step back while others follow them."""
    if not listing.goes_on:
        return
    for line, part in ((listing.rows - 2, 0.35), (listing.rows - 1, 0.65)):
        if listing.first + line != listing.cursor:
            frame.recede(0, y + line, width, 1, part)


def draw_position(frame: Frame, listing: Listing, y: int, width: int) -> None:
    """A line across the page, and where the cursor is in the list."""
    for x in range(width):
        frame.put(x, y, "─", frame.palette.rule)
    if listing.keys:
        said = (
            f" {counted(listing.cursor + 1)} of {counted(len(listing.keys))} "
        )
        frame.write_right(width - 2, y, said, frame.palette.faint)

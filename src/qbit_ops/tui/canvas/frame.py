"""One image of the TUI: a grid of cells, and what changed between two."""

from __future__ import annotations

from collections.abc import Collection
from functools import lru_cache
from math import hypot
from typing import NamedTuple

from rich.cells import get_character_cell_size

from qbit_core.features.trackers import shown_name, without_keys
from qbit_ops.tui.canvas.colours import Colour, mix, stepped
from qbit_ops.tui.canvas.palettes import Palette
from qbit_ops.tui.formatting import visible

#: Two changed cells this close are sent together: naming a second region
#: costs the terminal more than repeating the few cells between them.
_GAP = 6
#: More characters than any place on screen shows. A server or a file can
#: send millions, and every image would pay a pass over them.
_MOST_SHOWN = 4000
#: The most of a note's text that is read before it is wrapped: what is not
#: drawn must not use up what is shown.
MOST_READ = 40_000
#: The lines over which the page fades as it nears what opens above it, and
#: the columns which are as far as one line.
_SHADE_LINES = 3
_COLUMNS_A_LINE = 2.4
_SHADE_REACH = _SHADE_LINES * _COLUMNS_A_LINE
_SHADE_COLUMNS = int(_SHADE_REACH)
#: How far a cell goes towards the background, by the lines then the columns
#: between it and the box.
_SHADES = tuple(
    tuple(
        1 - stepped(hypot(across, _COLUMNS_A_LINE * away) / _SHADE_REACH, 16)
        for across in range(_SHADE_COLUMNS + 1)
    )
    for away in range(_SHADE_LINES + 1)
)


class Cell(NamedTuple):
    """`glyph` is empty in the second cell of a wide character."""

    glyph: str
    ink: Colour
    bold: bool
    paper: Colour


class Span(NamedTuple):
    row: int
    start: int
    end: int


def width_of(text: str) -> int:
    return sum(map(get_character_cell_size, text))


def bounded(text: str, *, end: bool = False, most: int = _MOST_SHOWN) -> str:
    """The start of `text`, or its `end`, short enough to be worked on at
    every image. An ellipsis says that it was cut."""
    if len(text) <= most:
        return text
    if end:
        return f"…{text[-most:]}"
    return f"{text[:most]}…"


def spelled(value: object, *, end: bool = False) -> str:
    """`value` cut, then made visible: spelling a control out makes a text
    longer, and every image would pay for all of it."""
    return visible(bounded(str(value), end=end, most=MOST_READ))


#: Kept: an image writes again the names of the one before.
_keyless = lru_cache(maxsize=1 << 14)(shown_name)


def torrent_name(name: str) -> str:
    """The name of a torrent, a category or a tag as every page writes it,
    without an announce key."""
    return spelled(_keyless(bounded(name, most=MOST_READ)))


def tracker_host(host: str) -> str:
    """The host of a tracker as every page writes it, without a key."""
    return without_keys(spelled(host))


def clipped(text: str, width: int) -> str:
    """`text` within `width` cells, an ellipsis saying it was cut."""
    text = bounded(text)
    if width_of(text) <= width:
        return text
    kept, used = "", 1
    for character in text:
        used += get_character_cell_size(character)
        if used > width:
            break
        kept += character
    return f"{kept.rstrip()}…" if width > 0 else ""


def wrapped(text: str, width: int, first: int | None = None) -> list[str]:
    """`text` in rows of `width` cells, cut between words, the `first` row
    being shorter when it is given. A word longer than a row is cut
    across."""
    rows: list[str] = []
    row = ""
    room = width if first is None else first
    for word in bounded(text).split():
        longer = f"{row} {word}" if row else word
        if width_of(longer) <= room:
            row = longer
            continue
        if row or width_of(word) <= width:
            rows.append(row)
            row, room = "", width
        used = 0
        for character in word:
            size = get_character_cell_size(character)
            if row and used + size > room:
                rows.append(row)
                row, room, used = "", width, 0
            row += character
            used += size
    if row:
        rows.append(row)
    return rows


def tail_of(text: str, width: int) -> str:
    """The end of `text` within `width` cells, an ellipsis saying it was
    cut."""
    text = bounded(text, end=True)
    if width_of(text) <= width:
        return text
    kept: list[str] = []
    used = 1
    for character in reversed(text):
        used += get_character_cell_size(character)
        if used > width:
            break
        kept.append(character)
    return f"…{''.join(reversed(kept))}" if width > 0 else ""


class Frame:
    """A grid to draw into. What falls outside of it is dropped."""

    def __init__(self, width: int, height: int, palette: Palette) -> None:
        self.width = width
        self.height = height
        self.palette = palette
        self.blank = Cell(" ", palette.text, False, palette.background)
        self.rows = [[self.blank] * width for _ in range(height)]
        self._wide_rows: set[int] = set()

    def write(
        self,
        x: int,
        y: int,
        text: str,
        ink: Colour | None = None,
        *,
        bold: bool = False,
    ) -> int:
        """Write `text` over the paper already there. Returns the column
        that follows it.

        `text` holds no control character: a page passes what the server
        sent through `formatting.visible` first.
        """
        ink = ink or self.palette.text
        row = self.rows[y] if 0 <= y < self.height else None
        for character in text:
            size = get_character_cell_size(character)
            if row is not None and size and 0 <= x <= self.width - size:
                row[x] = Cell(character, ink, bold, row[x].paper)
                if size == 2:
                    row[x + 1] = Cell("", ink, bold, row[x + 1].paper)
                    self._wide_rows.add(y)
            x += size
        return x

    def write_right(
        self,
        end: int,
        y: int,
        text: str,
        ink: Colour | None = None,
        *,
        bold: bool = False,
    ) -> int:
        """Write `text` so that it stops before column `end`. Returns the
        column where it starts."""
        start = end - width_of(text)
        self.write(start, y, text, ink, bold=bold)
        return start

    def write_centred(
        self,
        x: int,
        y: int,
        width: int,
        text: str,
        ink: Colour | None = None,
        *,
        bold: bool = False,
    ) -> int:
        start = x + (width - width_of(text)) // 2
        self.write(start, y, text, ink, bold=bold)
        return start

    def put(self, x: int, y: int, glyph: str, ink: Colour) -> None:
        """One narrow character, the fast way."""
        if 0 <= y < self.height and 0 <= x < self.width:
            row = self.rows[y]
            row[x] = Cell(glyph, ink, False, row[x].paper)

    def paint(self, x: int, y: int, width: int, paper: Colour) -> None:
        """Change the paper of a run of cells, and keep what they say."""
        if not 0 <= y < self.height:
            return
        row = self.rows[y]
        for column in range(max(0, x), min(self.width, x + width)):
            row[column] = row[column]._replace(paper=paper)

    def clear(self, x: int, y: int, width: int, height: int) -> None:
        for row in self.rows[max(0, y) : y + height]:
            for column in range(max(0, x), min(self.width, x + width)):
                row[column] = self.blank

    def appear(
        self, x: int, y: int, width: int, height: int, part: float
    ) -> None:
        """Let a block come out of the background: hidden at 0, whole at 1."""
        strength = stepped(part)
        if strength < 1:
            self.recede(x, y, width, height, 1 - strength)

    def recede(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        part: float,
        *,
        papers: bool = False,
        lit: Collection[int] = (),
    ) -> None:
        """Push a block back by `part`, its paper left unless `papers`. The
        lines of the frame in `lit` stay as they are."""
        ground = self.palette.background
        columns = range(max(0, x), min(self.width, x + width))
        # Few cells of a page differ: each one is mixed once.
        receded: dict[Cell, Cell] = {}
        for number in range(max(0, y), min(self.height, y + height)):
            if number in lit:
                continue
            row = self.rows[number]
            for column in columns:
                cell = row[column]
                back = receded.get(cell)
                if back is None:
                    back = _pushed_back(cell, ground, part, papers=papers)
                    receded[cell] = back
                row[column] = back

    def shade(self, x: int, y: int, width: int, height: int) -> None:
        """Fade the page as it nears a box about to be drawn there. The box
        covers its own cells and the last two lines are the footer's: none of
        those is touched."""
        right, bottom = x + width - 1, y + height - 1
        start = max(0, x - _SHADE_COLUMNS)
        end = min(self.width, right + _SHADE_COLUMNS + 1)
        beside = (*range(start, x), *range(right + 1, end))
        ground = self.palette.background
        shaded: dict[tuple[Cell, float], Cell] = {}
        first = max(0, y - _SHADE_LINES)
        for number in range(
            first, min(self.height - 2, bottom + _SHADE_LINES + 1)
        ):
            away = max(y - number, number - bottom, 0)
            row = self.rows[number]
            for column in range(start, end) if away else beside:
                part = _SHADES[away][max(x - column, column - right, 0)]
                if not part:
                    continue
                cell = row[column]
                back = shaded.get((cell, part))
                if back is None:
                    back = _pushed_back(cell, ground, part, papers=True)
                    shaded[cell, part] = back
                row[column] = back

    def close(self) -> None:
        """Blank the halves of wide characters that something drawn over
        left alone: a row would no longer be as wide as the others."""
        for number in self._wide_rows:
            row = self.rows[number]
            for column, cell in enumerate(row):
                before = row[column - 1].glyph if column else ""
                after = row[column + 1].glyph if column + 1 < len(row) else " "
                orphan = not cell.glyph and width_of(before) != 2
                cut = width_of(cell.glyph) == 2 and after
                if orphan or cut:
                    row[column] = cell._replace(glyph=" ")

    def text(self) -> str:
        """What the image says, colours aside."""
        return "\n".join(
            "".join(cell.glyph for cell in row).rstrip() for row in self.rows
        )


def _pushed_back(
    cell: Cell, ground: Colour, part: float, *, papers: bool
) -> Cell:
    """`cell`, `part` of the way to `ground`. A blank has no ink to move."""
    glyph, ink, bold, paper = cell
    if glyph != " ":
        ink = mix(ink, ground, part)
    if papers:
        paper = mix(paper, ground, part)
    return Cell(glyph, ink, bold, paper)


def changes(before: Frame | None, after: Frame) -> list[Span]:
    """The runs of cells to send again, `before` being on screen."""
    if before is None or (before.width, before.height) != (
        after.width,
        after.height,
    ):
        return [Span(row, 0, after.width) for row in range(after.height)]
    spans: list[Span] = []
    for number, (old, new) in enumerate(
        zip(before.rows, after.rows, strict=True)
    ):
        if old != new:
            spans.extend(_row_changes(number, old, new))
    return spans


def _row_changes(number: int, old: list[Cell], new: list[Cell]) -> list[Span]:
    spans: list[Span] = []
    for column, (was, now) in enumerate(zip(old, new, strict=True)):
        if was == now:
            continue
        # A wide character is sent whole, the one it replaces included.
        start, end = column, column + 1
        if not (was.glyph and now.glyph):
            start -= 1
        if end < len(new) and not (old[end].glyph and new[end].glyph):
            end += 1
        if spans and start - spans[-1].end <= _GAP:
            spans[-1] = spans[-1]._replace(end=max(end, spans[-1].end))
        else:
            spans.append(Span(number, start, end))
    return spans

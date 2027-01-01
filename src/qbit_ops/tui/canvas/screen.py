"""The one Textual widget of the canvas: it shows a `Frame`, and sends only
what changed of each line."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from functools import lru_cache
from typing import Any

from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from textual import events
from textual.geometry import Region
from textual.strip import Strip
from textual.widget import Widget

from qbit_ops.tui.canvas.colours import Colour
from qbit_ops.tui.canvas.frame import Cell, Frame, changes
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import DRIFTING, MOVING, STILL

#: The timer comes a little before or after its time. What is drawn every
#: turn or two is drawn then: waiting for the turn after would halve its
#: speed. A longer wait is for a change, which must have happened.
_EARLY = MOVING / 4


@lru_cache(8192)
def _style(ink: Colour, bold: bool, paper: Colour) -> Style:
    return Style(
        color=Color.from_rgb(*ink), bgcolor=Color.from_rgb(*paper), bold=bold
    )


class _Line(Strip):
    """A line freed as soon as the next image replaces it.

    Textual cuts each line where widgets meet, and a `Strip` remembers its
    cuts. Cut to its whole width, it remembers itself: only the garbage
    collector frees it, and the drawing waits meanwhile.
    """

    __slots__ = ()

    def divide(
        self, cuts: Iterable[int], *args: Any, **kwargs: Any
    ) -> Sequence[Strip]:
        # What a later Textual may ask for besides is passed on to it.
        cuts = list(cuts)
        if cuts == [self.cell_length]:
            return [self]
        return super().divide(cuts, *args, **kwargs)


def strip_of(row: list[Cell]) -> Strip:
    """One line of a frame. A blank has no ink of its own: it joins its
    neighbours, and fewer styles reach the terminal."""
    segments: list[Segment] = []
    text, style = "", None
    for glyph, ink, bold, paper in row:
        if glyph == " " and style is not None and style[2] == paper:
            text += glyph
            continue
        wanted = (ink, bold, paper)
        if wanted != style:
            if style is not None:
                segments.append(Segment(text, _style(*style)))
            text, style = "", wanted
        text += glyph
    if style is not None:
        segments.append(Segment(text, _style(*style)))
    return Strip(segments, len(row))


class CanvasScreen(Widget, can_focus=True):
    """Draw the shell, and give it the keys and the pointer."""

    DEFAULT_CSS = "CanvasScreen { width: 100%; height: 100%; }"
    #: Dragging turns the globe: Textual would also select its dots, and
    #: `ctrl+c` would put them in the clipboard.
    ALLOW_SELECT = False

    def __init__(self, shell: Shell, clock: Callable[[], float]) -> None:
        super().__init__()
        self.shell = shell
        self._clock = clock
        self._frame: Frame | None = None
        self._strips: dict[int, Strip] = {}
        self._due = 0.0
        #: Whether the terminal has the focus. One that never says keeps it.
        self._focused = True

    def on_mount(self) -> None:
        self.watch(self.app, "app_focus", self._focus_moved, init=False)

    def _focus_moved(self, focused: bool) -> None:
        self._focused = focused
        self.changed()

    def changed(self) -> None:
        """What is shown was read again: without the focus, it waits for the
        next image."""
        if self._focused:
            self.paint()

    def tick(self) -> None:
        """Draw again if something may have moved since the last image."""
        if self._clock() >= self._due:
            self.paint()

    def paint(self) -> None:
        width, height = self.size
        if not width or not height:
            return
        now = self._clock()
        self.shell.advance(now)
        frame = self.shell.draw(width, height)
        spans = changes(self._frame, frame)
        self._frame = frame
        pace = self.shell.pace()
        if not self._focused:
            pace = max(STILL, pace)
        self._due = now + pace - (_EARLY if pace <= DRIFTING else 0)
        # Textual sends a line from its first column for each region of it:
        # the runs of a line go as one.
        lines: dict[int, Region] = {}
        for row, start, end in spans:
            start = lines[row].x if row in lines else start
            lines[row] = Region(start, row, end - start, 1)
            self._strips.pop(row, None)
        if lines:
            self.refresh(*lines.values())
        if self.shell.finished:
            self.app.exit()

    def render_lines(self, crop: Region) -> list[Strip]:
        lines = super().render_lines(crop)
        return [_Line(line, line.cell_length) for line in lines]

    def render_line(self, y: int) -> Strip:
        if self._frame is None or y >= self._frame.height:
            # Textual's `NO_COLOR` filter breaks on a segment with no style.
            return Strip.blank(self.size.width, Style.null())
        strip = self._strips.get(y)
        if strip is None:
            strip = self._strips[y] = strip_of(self._frame.rows[y])
        return strip

    def on_resize(self) -> None:
        self._frame = None
        self._strips.clear()
        self.paint()

    def on_key(self, event: events.Key) -> None:
        if event.key in ("ctrl+q", "ctrl+c"):
            return
        event.stop()
        event.prevent_default()
        character = event.character
        key = event.key
        if character and character.isprintable() and character != " ":
            key = character
        self.shell.advance(self._clock())
        self.shell.press_key(key)
        self.paint()

    def on_paste(self, event: events.Paste) -> None:
        event.stop()
        self.shell.paste(event.text)
        self.paint()

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 1:
            self.capture_mouse()
            self.shell.press(event.x, event.y)
            self.paint()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        if event.button == 1:
            self.shell.advance(self._clock())
            self.shell.drag(event.x, event.y)
            self._due = 0.0

    def on_mouse_up(self, event: events.MouseUp) -> None:
        self.release_mouse()
        self.shell.release(event.x, event.y)
        self.paint()

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        event.stop()
        self.shell.scroll(1)
        self.paint()

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        event.stop()
        self.shell.scroll(-1)
        self.paint()

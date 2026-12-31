"""What opens above a page: a menu, or a sheet.

`enter` always confirms and `escape` always cancels.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from typing import ClassVar, NamedTuple
from unicodedata import category

from qbit_ops.tui.canvas import narrow, together
from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.colours import Colour, along, stepped
from qbit_ops.tui.canvas.frame import (
    MOST_READ,
    Cell,
    Frame,
    clipped,
    spelled,
    wrapped,
)
from qbit_ops.tui.canvas.stage import MOVING, STILL, Stage
from qbit_ops.tui.canvas.strokes import bar, figure
from qbit_ops.tui.state import TuiController

_BUTTON_WIDTH = 18

#: The most one step of the clock counts towards the time to read: a stall
#: is no time spent reading.
_LONGEST_READ_STEP = 0.1


class Arming:
    """A confirmation stays off until what it confirms has been on screen,
    whole and unchanged, for `after` seconds. Every key or click before then
    starts the wait over, so a held key or a double click never gets
    through."""

    def __init__(self, stage: Stage, after: float) -> None:
        self._stage, self._after = stage, after
        #: What is on screen, and the time of the first image of it.
        self._seen: tuple[object, float] | None = None
        #: The seconds it has been read there: None on that first image, as
        #: an image reaches the screen only once drawn.
        self._read: float | None = None
        #: The clock at its last step.
        self._stepped_at = stage.now
        #: Whether all of the window fits on screen.
        self.whole = True

    def step(self) -> None:
        """The clock moved."""
        step = self._stage.now - self._stepped_at
        self._stepped_at = self._stage.now
        if self._read is not None:
            self._read += min(step, _LONGEST_READ_STEP)

    def drawn(self, said: object) -> None:
        """`said` is on screen. None while there is nothing to confirm."""
        now = self._stage.now
        if said is None or not self.whole:
            self.reset()
        elif self._seen is None or self._seen[0] != said:
            self._seen, self._read = (said, now), None
        elif self._read is None and now > self._seen[1]:
            self._read = 0.0

    def heard(self) -> None:
        """A key or a click arrived."""
        if self._read is not None and self.waiting:
            self._read = 0.0

    def reset(self) -> None:
        """What comes next has to be read again."""
        self._seen = self._read = None

    def armed(self, said: object) -> bool:
        seen = self._seen
        return seen is not None and seen[0] == said and not self.waiting

    @property
    def waiting(self) -> bool:
        """Whether the time to read what is on screen is not over."""
        if self._seen is None:
            return False
        return self._read is None or self._read < self._after


class Window:
    """Base of everything that opens above a page."""

    width: int = 54
    #: How far the page behind steps back.
    veil: float = 0.65
    #: Whether the page also fades as it nears the window.
    shades: bool = True
    #: Whether it shows every instance: all are read while it is open.
    watches_instances: ClassVar[bool] = False
    #: Holds back the confirmation of a window which changes something.
    arming: Arming | None = None
    #: Whether its text says which instance it changes.
    names_instance: ClassVar[bool] = False

    def __init__(self, stage: Stage) -> None:
        self.stage = stage
        #: The server each instance it may change was on as it opened.
        self._servers: dict[TuiController, str] = {}
        self.opened_at = stage.now
        self.zones: list[Zone] = []

    @property
    def age(self) -> float:
        return self.stage.now - self.opened_at

    @property
    def typing(self) -> bool:
        """While true, every key is a character for the window."""
        return False

    def advance(self) -> None:
        """Move what moves by itself."""

    def hidden(self) -> None:
        """The terminal is too small for this window to be drawn."""

    def pace(self) -> float:
        """Seconds until the window may look different by itself."""
        waits = self.arming is not None and self.arming.waiting
        return MOVING if waits or self.age < 1.0 else STILL

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        """Draw from line `y` down. Returns the line after the last."""
        raise NotImplementedError

    def hints(self) -> Sequence[Hint | None]:
        return (Hint("enter", "Done"),)

    def cancel(self) -> None:
        """Close, keeping nothing that was only tried."""
        self.stage.close()

    def press_key(self, key: str) -> bool:
        if key in ("enter", "escape"):
            self.stage.close()
            return True
        return False

    def paste(self, text: str) -> None:
        """Text arrived from the clipboard."""

    def place(self, frame: Frame, width: int, height: int) -> tuple[int, int]:
        """Where the content starts, given its size."""
        top = max(2, (frame.height - 2 - height) // 2)
        return (
            (frame.width - width) // 2,
            max(1, min(top, frame.height - 3 - height)),
        )

    def lit(self) -> Collection[int]:
        """The lines of the page which stay as bright as they were."""
        return ()

    def step_back(self, frame: Frame, top: int) -> None:
        """Push the page back, from line `top` down to the footer."""
        part = self.veil * stepped(self.age / 0.3)
        height = frame.height - 2 - top
        frame.recede(
            0, top, frame.width, height, part, papers=True, lit=self.lit()
        )

    def draw(self, frame: Frame, top: int = 0) -> None:
        """Over what `frame` holds, which steps back from line `top` down."""
        width = min(self.width, frame.width - 4)
        blank = Frame(frame.width, frame.height, frame.palette)
        height = self.body(blank, 2, 0, width)
        self.zones.clear()
        self.step_back(frame, top)
        x, y = self.place(frame, width, height)
        if self.arming is not None:
            # The top edge is line `y - 1`, the footer has the last two.
            self.arming.whole = y >= 1 and y + height < frame.height - 2
        if self.shades:
            frame.shade(x, y - 1, width, height + 2)
        draw_box(frame, x, y - 1, width, height, frame.palette.border)
        if self.arming is not None and not self.names_instance:
            self._name_instance(frame, x + width - 2, y - 1, width - 4)
        self.body(frame, x, y, width)

    def changes(self) -> Collection[TuiController]:
        """The connections it may send a change to."""
        if self.arming is None:
            return ()
        return [each.controller for each in together.every(self.stage)]

    def moved(self) -> bool:
        """Whether one of them now leads to another server than as it opened,
        which may hold the same torrents."""
        for controller in self.changes():
            server = controller.listed_server
            if (
                server
                and self._servers.setdefault(controller, server) != server
            ):
                return True
        return False

    def _name_instance(self, frame: Frame, end: int, y: int, room: int) -> None:
        """On its edge, the instance on screen when there are several: the
        name in the corner is pushed back with the page."""
        rows = self.stage.instances()
        shown = next((each.name for each in rows if each.current), "")
        if len(rows) > 1 and shown:
            said = clipped(f"on {spelled(shown)}", room - 2)
            frame.write_right(end, y, f" {said} ", frame.palette.soft)

    # -- the parts of a sheet ----------------------------------------------

    def title(self, frame: Frame, x: int, y: int, width: int, text: str) -> int:
        frame.write_centred(x, y, width, text, bold=True)
        return y + 1

    def buttons(
        self,
        frame: Frame,
        x: int,
        y: int,
        width: int,
        confirm: tuple[str, Callable[[], object]],
        cancel: tuple[str, Callable[[], object]] | None = None,
        *,
        ready: bool = True,
    ) -> int:
        """The action on the right, the way out on its left, one size. The
        action is dim until it is `ready`. A short window draws neither: the
        footer says both, and takes a click."""
        if narrow.short(frame.height):
            return y
        palette = frame.palette
        left = x + width - _BUTTON_WIDTH
        lit = palette.text if ready else palette.faint
        for (label, press), ink, edge in (
            (confirm, lit, palette.text if ready else palette.line),
            *([(cancel, palette.soft, palette.border)] if cancel else ()),
        ):
            draw_box(frame, left, y, _BUTTON_WIDTH, 1, edge)
            bold = ready and press is confirm[1]
            frame.write_centred(
                left, y + 1, _BUTTON_WIDTH, label, ink, bold=bold
            )
            self.zones.append(Zone(left, y, left + _BUTTON_WIDTH, y + 3, press))
            left -= _BUTTON_WIDTH + 1
        return y + 3


class Value(NamedTuple):
    """A name on the left, what it is worth on the right."""

    label: str
    text: str
    ink: Colour | None = None

    def draw(self, frame: Frame, x: int, y: int, width: int) -> None:
        frame.write(x, y, self.label, frame.palette.soft)
        room = width - len(self.label) - 2
        text, ink = clipped(self.text, room), self.ink or frame.palette.text
        number = text.removeprefix("≥ ")
        if number[:1].isdigit() and len(number) < 12:
            figure(frame, x + width, y, text, ink)
        else:
            frame.write_right(x + width, y, text, ink)


class Share(NamedTuple):
    """A name, the part it takes, and what it is worth."""

    label: str
    part: float
    text: str
    #: The cells of the name: a short figure leaves it more.
    named: int = 8

    def draw(self, frame: Frame, x: int, y: int, width: int) -> None:
        palette = frame.palette
        frame.write(x, y, clipped(self.label, self.named), palette.soft)
        ramp = (palette.faint, palette.soft, palette.text)
        bar(frame, x + self.named + 1, y, width - 21, self.part, ramp)
        figure(frame, x + width, y, self.text, palette.text)


class Balance(NamedTuple):
    """What was sent and received, on one line."""

    sent: float

    def draw(self, frame: Frame, x: int, y: int, width: int) -> None:
        cut = max(1, min(width - 1, round(self.sent * width)))
        for column in range(width):
            if column < cut:
                strength = 0.35 + 0.28 * column / cut
                ink = along(frame.palette.upload, strength)
            else:
                strength = 0.63 - 0.28 * (column - cut) / (width - cut)
                ink = along(frame.palette.download, strength)
            frame.put(x + column, y, "━", ink)


def draw_switch(frame: Frame, end: int, y: int, on: bool) -> None:
    """A switch ending before `end`: its knob says where it stands."""
    palette = frame.palette
    frame.write(end - 4, y, "━━━━", palette.ok if on else palette.faint)
    knob = end - 1 if on else end - 4
    frame.write(knob, y, "●", palette.ok if on else palette.soft)


class Switch(NamedTuple):
    """A name on the left, its switch on the right."""

    label: str
    on: bool

    def draw(self, frame: Frame, x: int, y: int, width: int) -> None:
        palette = frame.palette
        ink = palette.text if self.on else palette.soft
        frame.write(x, y, self.label, ink)
        draw_switch(frame, x + width, y, self.on)


type Row = Value | Share | Balance | Switch


def capped(text: str, width: int, lines: int) -> list[str]:
    """`text` in `lines` rows of `width` cells at most, an ellipsis saying it
    was cut."""
    # A format character is not drawn, and must not part one blank from
    # the next. A combining accent stays with its letter. More is read
    # than a text may show, for what is not drawn not to use it up.
    read = text[:MOST_READ]
    unseen = {ord(c): None for c in set(read) if category(c) == "Cf"}
    said = " ".join(read.translate(unseen).split())
    if len(text) > len(read):
        said += "…"
    rows = wrapped(said, width)
    if len(rows) <= lines:
        return rows
    rest = " ".join(rows[lines - 1 :])
    return [*rows[: lines - 1], f"{wrapped(rest, width - 1)[0]}…"]


def fitting(
    notes: Sequence[tuple[str, Colour]],
    width: int,
    most: int,
    room: int,
    rest: Colour,
) -> list[tuple[str, Colour]]:
    """The rows of `notes`, `most` for each at most. In `room` rows only, the
    first notes are kept whole and a last row counts the others."""
    blocks = [
        [(row, ink) for row in capped(text, width, most)] for text, ink in notes
    ]
    every = [line for block in blocks for line in block]
    if len(every) <= room:
        return every
    kept: list[tuple[str, Colour]] = []
    left = len(blocks)
    for block in blocks:
        if len(kept) + len(block) >= room:
            break
        kept += block
        left -= 1
    return [*kept, (f"… and {left} more", rest)]


def draw_box(
    frame: Frame, x: int, y: int, width: int, lines: int, edge: Colour
) -> None:
    """`lines` empty lines in a rounded frame, `y` being its top edge."""
    paper = frame.palette.background
    rows = [
        "╭" + "─" * (width - 2) + "╮",
        *["│" + " " * (width - 2) + "│"] * lines,
        "╰" + "─" * (width - 2) + "╯",
    ]
    for number, text in enumerate(rows, start=y):
        if 0 <= number < frame.height:
            frame.rows[number][x : x + width] = [
                Cell(glyph, edge, False, paper) for glyph in text
            ]


def draw_group(
    frame: Frame, x: int, y: int, width: int, title: str, rows: Sequence[Row]
) -> int:
    """Rows under their title, in one box. Returns the line after it."""
    frame.write(x + 1, y, title, frame.palette.faint)
    draw_box(frame, x, y + 1, width, len(rows), frame.palette.line)
    for number, row in enumerate(rows, start=y + 2):
        row.draw(frame, x + 3, number, width - 6)
    return y + len(rows) + 3


def highlight(frame: Frame, x: int, y: int, width: int) -> None:
    """The line under the cursor of a menu, with the edge of a list."""
    frame.clear(x, y, width, 1)
    frame.paint(x, y, width, frame.palette.hover)
    frame.put(x, y, "▎", frame.palette.text)

"""A sheet: fields in groups, what they would do, and two buttons."""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial
from typing import ClassVar

from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.colours import Colour
from qbit_ops.tui.canvas.frame import (
    Frame,
    clipped,
    tail_of,
    width_of,
    wrapped,
)
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.typed import typed
from qbit_ops.tui.canvas.window import Window, draw_box, highlight
from qbit_ops.tui.formatting import visible

type Note = tuple[str, Colour]


class Field:
    """One line of a sheet. It keeps its value, and the keys that change it."""

    hint: ClassVar[Hint | None] = None
    #: Whether every key is a character for it.
    typing: ClassVar[bool] = False

    def __init__(self, label: str = "") -> None:
        self.label = label

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        ink = frame.palette.text if here else frame.palette.soft
        frame.write(x, y, self.label, ink, bold=here)

    def press_key(self, key: str) -> None:
        raise NotImplementedError

    def click(self) -> None:
        """Pressed with the pointer, once it has the cursor."""


class TextField(Field):
    """Without a label, it takes a box of its own."""

    typing = True

    def __init__(self, label: str = "", *, placeholder: str = "") -> None:
        super().__init__(label)
        self.value = ""
        self.placeholder = placeholder

    def shown(self) -> str:
        """The value as the screen may show it."""
        return typed(self.value)

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        super().draw(frame, x, y, width, here=here)
        palette, end = frame.palette, x + width - 1
        room = width - 2 - (width_of(self.label) + 2 if self.label else 0)
        text = tail_of(self.shown(), room)
        said, ink = text or self.placeholder, palette.text
        if not text:
            ink = palette.faint
        if self.label:
            frame.write_right(end, y, said, ink)
        else:
            end = frame.write(x if text else x + 1, y, said, ink)
            end = end if text else x
        if here:
            frame.write(end, y, "▏")

    def press_key(self, key: str) -> None:
        if key == "backspace":
            self.value = self.value[:-1]
        elif key == "space":
            self.value += " "
        elif len(key) == 1:
            self.value += key

    def paste(self, text: str) -> None:
        self.value += text.strip().partition("\n")[0].strip()


class ChoiceField(Field):
    """One of a few values, `‹ ›` around it under the cursor."""

    hint = Hint("←→", "Change")

    def __init__(self, label: str, options: Sequence[str]) -> None:
        super().__init__(label)
        self.options = tuple(options)
        self.chosen = 0

    @property
    def value(self) -> str:
        return self.options[self.chosen]

    def offer(self, options: Sequence[str]) -> None:
        """Other values, the first one being no choice. The one chosen
        stays if it is still there."""
        value, others = self.value, options[1:]
        stays = self.chosen and value in others
        self.options = tuple(options)
        self.chosen = 1 + others.index(value) if stays else 0

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        super().draw(frame, x, y, width, here=here)
        end, faint = x + width, frame.palette.soft
        if here:
            frame.write_right(end, y, "›", faint)
            end -= 2
        room = width - width_of(self.label) - 6
        said = clipped(visible(self.value), room)
        start = frame.write_right(end, y, said, bold=here)
        if here:
            frame.write(start - 2, y, "‹", faint)

    def press_key(self, key: str) -> None:
        if key in ("left", "right"):
            step = 1 if key == "right" else -1
            self.chosen = (self.chosen + step) % len(self.options)

    def click(self) -> None:
        self.press_key("right")


class SwitchField(Field):
    hint = Hint("space", "Turn On or Off")

    def __init__(self, label: str, *, on: bool) -> None:
        super().__init__(label)
        self.on = on

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        super().draw(frame, x, y, width, here=here)
        palette, end = frame.palette, x + width
        ink = palette.ok if self.on else palette.faint
        frame.write(end - 4, y, "━━━━", ink)
        knob = end - 1 if self.on else end - 4
        frame.write(knob, y, "●", palette.ok if self.on else palette.soft)

    def press_key(self, key: str) -> None:
        if key == "space":
            self.on = not self.on
        elif key in ("left", "right"):
            self.on = key == "right"

    def click(self) -> None:
        self.on = not self.on


class SheetWindow(Window):
    """`enter` does what the right button says, from any field."""

    heading: str
    #: Lines kept for the notes, so that the sheet stays where it is.
    note_lines: ClassVar[int] = 0
    note_width: ClassVar[int] = Window.width - 10
    #: Without it, `esc` and the footer are the way out.
    cancel_button: ClassVar[bool] = True

    def __init__(self, stage: Stage, groups: Sequence[Sequence[Field]]) -> None:
        super().__init__(stage)
        self.groups = groups
        self.fields = [field for group in groups for field in group]
        self.field = self.fields[0]
        self._silent = 0

    # -- what a sheet says of itself ----------------------------------------

    @property
    def action(self) -> str:
        """What the right button does, in a word or two."""
        raise NotImplementedError

    def ready(self) -> bool:
        """Whether the action can be done with these values."""
        raise NotImplementedError

    def confirm(self) -> None:
        """Do it. The sheet closes itself once it is done."""
        raise NotImplementedError

    @property
    def frozen(self) -> bool:
        """While the action is being done, the fields keep their values."""
        return False

    def notes(self) -> Sequence[Note]:
        """What the action would do, one note per line, or what prevents
        it: a note alone takes all the lines."""
        return ()

    @property
    def way_out(self) -> str:
        """The word of the left button, which `esc` presses too."""
        return "Close" if self.frozen else "Cancel"

    # -- the image -----------------------------------------------------------

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        y = self.title(frame, x, y, width, self.heading)
        for group in self.groups:
            y = self._draw_group(frame, x + 2, y, width - 4, group)
        y = self._draw_notes(frame, x + 5, y)
        action = (self.action, self._press_action)
        cancel = None
        if self.cancel_button:
            cancel = (self.way_out, self.cancel)
        ready = self.ready() and not self.frozen
        return self.buttons(
            frame, x + 2, y, width - 4, action, cancel, ready=ready
        )

    def _draw_group(
        self,
        frame: Frame,
        x: int,
        y: int,
        width: int,
        group: Sequence[Field],
        lines: int = 0,
    ) -> int:
        """The fields of `group` in a box, of `lines` lines at least."""
        palette, alone = frame.palette, not group[0].label
        lit = alone and self.field is group[0] and not self.frozen
        edge = palette.text if lit else palette.line
        rows = max(len(group), lines)
        draw_box(frame, x, y, width, rows, edge)
        for row, field in enumerate(group, start=y + 1):
            here = field is self.field and not self.frozen
            if here and not alone:
                highlight(frame, x + 1, row, width - 2)
            field.draw(frame, x + 3, row, width - 6, here=here)
            press = partial(self._press_field, field)
            self.zones.append(Zone(x, row, x + width, row + 1, press))
        return y + rows + 2

    def _draw_notes(self, frame: Frame, x: int, y: int) -> int:
        width, notes = self.note_width, self.notes()
        lines = [(clipped(text, width), ink) for text, ink in notes]
        if len(notes) == 1:
            ((text, ink),) = notes
            rows = wrapped(text, width)
            if len(rows) > self.note_lines:
                kept = self.note_lines - 1
                rest = " ".join(rows[kept:])
                rows = [*rows[:kept], f"{wrapped(rest, width - 1)[0]}…"]
            lines = [(row, ink) for row in rows]
        self._silent = max(0, self.note_lines - len(lines))
        for row, (line, ink) in enumerate(lines, start=y):
            frame.write(x, row, line, ink)
        return y + len(lines)

    def place(self, frame: Frame, width: int, height: int) -> tuple[int, int]:
        return super().place(frame, width, height + self._silent)

    # -- keys and pointer ----------------------------------------------------

    @property
    def typing(self) -> bool:
        return self.field.typing

    def hints(self) -> Sequence[Hint | None]:
        if self.frozen:
            return (Hint("esc", self.way_out),)
        return (
            *([self.field.hint] if self.field.hint else ()),
            Hint("↑↓", "Move"),
            *([Hint("enter", self.action)] if self.ready() else ()),
            Hint("esc", self.way_out),
        )

    def press_key(self, key: str) -> bool:
        """Every key stays here: nothing typed may quit, or be lost."""
        if key == "escape":
            self.cancel()
        elif self.frozen:
            pass
        elif key == "enter":
            self._press_action()
        elif key in ("up", "down", "tab", "shift+tab"):
            step = 1 if key in ("down", "tab") else -1
            here = self.fields.index(self.field) + step
            self.field = self.fields[here % len(self.fields)]
        else:
            self.field.press_key(key)
        return True

    def paste(self, text: str) -> None:
        if isinstance(self.field, TextField) and not self.frozen:
            self.field.paste(text)

    def cancel(self) -> None:
        """Leave, by `escape` or the button on the left."""
        self.stage.close()

    def _press_field(self, field: Field) -> None:
        if not self.frozen:
            self.field = field
            field.click()

    def _press_action(self) -> None:
        if self.ready() and not self.frozen:
            self.confirm()

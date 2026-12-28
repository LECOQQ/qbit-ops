"""A menu of actions: groups of entries, each with its letter."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from typing import NamedTuple

from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.colours import stepped
from qbit_ops.tui.canvas.frame import Frame, clipped
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.window import Window, draw_box, highlight
from qbit_ops.tui.formatting import visible


class Entry(NamedTuple):
    """One action. `key` is its letter, or `enter`.

    With a reason in `off`, it is shown dim with that reason and answers
    neither its letter, nor the cursor, nor the pointer.
    """

    key: str
    label: str
    press: Callable[[], object]
    off: str = ""
    #: What cannot be taken back: in red, and marked.
    danger: bool = False


class Menu(Window):
    """The entries, the cursor on the first one that can be chosen.

    `at` says where the menu would like to be, its left column and its
    first line; `lit` which line of the page stays as bright as it was.
    """

    veil = 0.4

    def __init__(
        self,
        stage: Stage,
        title: str,
        groups: Sequence[Sequence[Entry]],
        *,
        at: Callable[[], tuple[int, int]],
        lit: Callable[[], int | None] = lambda: None,
        width: int = 36,
    ) -> None:
        super().__init__(stage)
        self.heading = title
        self.groups = groups
        self.width = width
        self._at = at
        self._lit = lit
        self._live = [e for group in groups for e in group if not e.off]
        self.chosen = self._live[0] if self._live else None

    def place(self, frame: Frame, width: int, height: int) -> tuple[int, int]:
        left, top = self._at()
        return (
            max(2, min(left, frame.width - 2 - width)),
            max(3, min(top, frame.height - 4 - height)),
        )

    def draw(self, frame: Frame, top: int = 0) -> None:
        width = min(self.width, frame.width - 4)
        height = sum(len(group) + 1 for group in self.groups) + 1
        self.zones.clear()
        part = self.veil * stepped(self.age / 0.3)
        lit = self._lit()
        for number in range(top, frame.height - 2):
            if number != lit:
                frame.recede(0, number, frame.width, 1, part)
        x, y = self.place(frame, width, height)
        draw_box(frame, x, y - 1, width, height, frame.palette.border)
        self.body(frame, x, y, width)

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        palette = frame.palette
        title = clipped(visible(self.heading), width - 6)
        frame.write(x + 3, y, title, palette.faint)
        line = y + 1
        for group in self.groups:
            frame.write(x + 3, line, "─" * (width - 6), palette.line)
            line += 1
            for entry in group:
                self._draw_entry(frame, x, line, width, entry)
                line += 1
        return line

    def _draw_entry(
        self, frame: Frame, x: int, line: int, width: int, entry: Entry
    ) -> None:
        palette = frame.palette
        here = entry is self.chosen
        if here:
            highlight(frame, x + 1, line, width - 2)
        ink = palette.error if entry.danger else palette.text
        if entry.off:
            ink = palette.faint
        elif entry.danger:
            frame.write(x + 1, line, "!", ink, bold=True)
        end = frame.write(x + 3, line, entry.label, ink, bold=here)
        key_end = x + width - 3
        key = "enter" if entry.key == "enter" else entry.key
        start = frame.write_right(key_end, line, key, palette.faint)
        if entry.off:
            why = clipped(entry.off, start - end - 4)
            frame.write_right(start - 2, line, why, palette.faint)
            return
        press = partial(self._press, entry)
        self.zones.append(Zone(x, line, x + width, line + 1, press))

    def hints(self) -> Sequence[Hint | None]:
        return (
            Hint("↑↓", "Move"),
            *([Hint("enter", "Choose")] if self.chosen else ()),
            Hint("esc", "Close"),
        )

    def press_key(self, key: str) -> bool:
        if key == "escape":
            self.stage.close()
        elif key in ("up", "down", "tab", "shift+tab"):
            if self.chosen:
                step = 1 if key in ("down", "tab") else -1
                here = self._live.index(self.chosen) + step
                self.chosen = self._live[here % len(self._live)]
        elif key == "enter":
            if self.chosen:
                self._press(self.chosen)
        else:
            entries = [e for group in self.groups for e in group]
            found = next((e for e in entries if e.key == key), None)
            if found is None:
                return False
            if not found.off:
                self._press(found)
        return True

    def _press(self, entry: Entry) -> None:
        """The menu goes first: the action may open its own window."""
        self.stage.close()
        entry.press()

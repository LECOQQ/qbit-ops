"""The switches of the Space page: what they light up on its map."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from typing import NamedTuple, Protocol

from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.frame import Frame, clipped
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.window import Window, draw_switch, highlight


class Light(NamedTuple):
    """One row: its name, what it would light, and what pressing it does."""

    label: str
    note: str
    #: `None` for a switch which cannot be turned.
    on: bool | None
    press: Callable[[], object] | None = None
    #: A row without one says something of the switch above.
    switch: bool = True


class Lit(Protocol):
    @property
    def switched(self) -> tuple[bool, bool]: ...

    def switch(self, alone: bool, quiet: bool) -> None: ...

    def lights(self) -> Sequence[Light]: ...


class LightUpWindow(Window):
    width = 48
    veil = 0.0

    def __init__(self, stage: Stage, page: Lit) -> None:
        super().__init__(stage)
        self._page = page
        self._before = page.switched
        self._row = 0

    def place(self, frame: Frame, width: int, height: int) -> tuple[int, int]:
        """Over the key that opened it, at the end of the tabs."""
        return frame.width - 2 - width, 3

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        palette = frame.palette
        frame.write(x + 3, y, "Light Up", palette.faint)
        frame.write(x + 3, y + 1, "─" * (width - 6), palette.line)
        lights = self._page.lights()
        self._row = min(self._row, len(lights) - 1)
        for number, light in enumerate(lights):
            line = y + 2 + number
            chosen = number == self._row
            if chosen:
                highlight(frame, x + 1, line, width - 2)
            ink = palette.text if chosen else palette.soft
            if light.on is None:
                ink = palette.faint
            end = x + width - 3
            label = clipped(light.label, 14 if not light.switch else width - 12)
            frame.write(x + 3, line, label, ink, bold=chosen)
            if light.switch and light.on is None:
                frame.write(end - 4, line, "●━━━", palette.line)
            elif light.switch:
                draw_switch(frame, end, line, bool(light.on))
            frame.write_right(end - 6, line, light.note, palette.faint)
            self.zones.append(
                Zone(x, line, x + width, line + 1, partial(self._click, number))
            )
        return y + 2 + len(lights)

    def _here(self) -> Light:
        return self._page.lights()[self._row]

    def _click(self, number: int) -> None:
        self._row = number
        press = self._here().press
        if press is not None:
            press()

    def hints(self) -> Sequence[Hint | None]:
        here = self._here()
        opens = here.on is None and here.press is not None
        turns = () if here.on is None else (Hint("space", "Turn On or Off"),)
        return (
            *turns,
            Hint("↑↓", "Move"),
            Hint("enter", "Find the Files" if opens else "Done"),
            Hint("esc", "Cancel"),
        )

    def press_key(self, key: str) -> bool:
        lights = self._page.lights()
        self._row = min(self._row, len(lights) - 1)
        here = lights[self._row]
        if key in ("up", "down", "tab", "shift+tab"):
            step = 1 if key in ("down", "tab") else -1
            self._row = (self._row + step) % len(lights)
        elif key in ("space", "left", "right"):
            turns = here.on is not None and here.press is not None
            if turns and (key == "space" or here.on != (key == "right")):
                self._click(self._row)
        elif key == "enter" and here.on is None and here.press is not None:
            here.press()
        elif key in ("enter", "f"):
            self.stage.close()
        elif key == "escape":
            self.cancel()
        else:
            return False
        return True

    def cancel(self) -> None:
        self._page.switch(*self._before)
        super().cancel()

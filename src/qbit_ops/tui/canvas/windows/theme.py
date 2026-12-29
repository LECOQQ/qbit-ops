"""The themes: moving tries one on the page, `escape` gives back the last."""

from __future__ import annotations

from collections.abc import Sequence

from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.colours import Colour, across, contrast, mix
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.palettes import PALETTES
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.window import Window, highlight

_SAMPLE = 10
#: The dark ones first.
THEME_NAMES = sorted(PALETTES, key=lambda name: PALETTES[name].is_light)


class ThemeWindow(Window):
    width = 32
    veil = 0.0

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        self._before = stage.palette

    def place(self, frame: Frame, width: int, height: int) -> tuple[int, int]:
        """Above the key that opened it, at the end of the footer."""
        return frame.width - 2 - width, frame.height - 3 - height

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        palette = frame.palette
        frame.write(x + 3, y, "Theme", palette.faint)
        light = None
        for name in THEME_NAMES:
            if PALETTES[name].is_light != light:
                light = PALETTES[name].is_light
                y += 1
                frame.write(x + 3, y, "─" * (width - 6), palette.line)
            y += 1
            self._draw_theme(frame, x, y, width, name)
            self.zones.append(
                Zone(x, y, x + width, y + 1, lambda name=name: self._keep(name))
            )
        return y + 1

    def _draw_theme(
        self, frame: Frame, x: int, y: int, width: int, name: str
    ) -> None:
        palette, chosen = frame.palette, name == frame.palette.name
        if chosen:
            highlight(frame, x + 1, y, width - 2)
            frame.write(x + 3, y, "✓", bold=True)
        ink = palette.text if chosen else palette.soft
        frame.write(x + 6, y, name, ink, bold=chosen)
        paper = palette.hover if chosen else palette.background
        for step in range(_SAMPLE):
            colour = across(PALETTES[name].brand, step / _SAMPLE)
            colour = _readable(colour, paper, palette.text)
            frame.put(x + width - 3 - _SAMPLE + step, y, "━", colour)

    def hints(self) -> Sequence[Hint | None]:
        return (
            Hint("↑↓", "Try"),
            Hint("enter", "Keep"),
            Hint("esc", "Back to the Previous One"),
        )

    def press_key(self, key: str) -> bool:
        if key in ("up", "down", "tab", "shift+tab"):
            step = 1 if key in ("down", "tab") else -1
            here = THEME_NAMES.index(self.stage.palette.name)
            name = THEME_NAMES[(here + step) % len(THEME_NAMES)]
            self.stage.palette = PALETTES[name]
        elif key in ("enter", "t"):
            self._keep(self.stage.palette.name)
        elif key == "escape":
            self.cancel()
        else:
            return False
        return True

    def cancel(self) -> None:
        self.stage.palette = self._before
        super().cancel()

    def _keep(self, name: str) -> None:
        self.stage.palette = PALETTES[name]
        if not self.stage.keep_theme(name):
            self.stage.warn("This theme could not be saved for next time")
        self.stage.close()


def _readable(colour: Colour, paper: Colour, text: Colour) -> Colour:
    """A colour of another theme, pulled towards the text of this one until
    it shows on this paper."""
    for step in range(9):
        shown = mix(colour, text, step / 10)
        if contrast(shown, paper) >= 3:
            return shown
    return text

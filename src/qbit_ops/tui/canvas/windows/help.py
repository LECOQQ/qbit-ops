"""Every key: those of the tab one is on, then those of everywhere."""

from __future__ import annotations

from collections.abc import Sequence

from qbit_ops import __version__
from qbit_ops.tui.canvas import narrow
from qbit_ops.tui.canvas.chrome import BOTH_TABS, Hint, Zone
from qbit_ops.tui.canvas.colours import across
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.stage import Page, Stage
from qbit_ops.tui.canvas.window import Window
from qbit_ops.tui.canvas.windows.star import (
    REPOSITORY,
    BugWindow,
    StarWindow,
)

EVERYWHERE: tuple[tuple[str, str] | None, ...] = (
    ("Switch Tabs", "1 to 5"),
    ("Tab Before, After", "shift ← →"),
    ("Instances", "o"),
    None,
    ("Search", "/"),
    ("Add Torrents", "+"),
    ("Undo", "u"),
    ("Reset This Page", "ctrl r"),
    None,
    ("Statistics", "i"),
    ("Settings", ","),
    ("Theme", "t"),
    ("Star on GitHub", "*"),
    ("Report a Bug", "!"),
    ("Help", "?"),
    ("Quit", "q"),
)
#: The line of a page moved along as a list, and what the help says of it.
_MOVE, _ALONG = ("Move", "↑ ↓"), ("Move", "↑ ↓ pgup pgdn home end")
_GUTTER = 8


def keys_of(page: Page) -> tuple[tuple[str, str] | None, ...]:
    """The keys of a page, those of every list with it when it is one."""
    return tuple(_ALONG if key == _MOVE else key for key in page.keys)


class HelpWindow(Window):
    """As tall for one tab as for another, so that nothing jumps."""

    width = 74

    def __init__(
        self, stage: Stage, pages: Sequence[Page], current: int
    ) -> None:
        super().__init__(stage)
        self._pages = pages
        self._shown = current

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        palette = frame.palette
        self.title(frame, x, y, width, "Keyboard Shortcuts")
        left, half = x + 5, (width - 10 - _GUTTER) // 2
        right = left + half + _GUTTER
        lists = [EVERYWHERE, *map(keys_of, self._pages)]
        # Short, the blank rows and the repository go, and the version
        # stands under the shorter column.
        short = narrow.short(frame.height)
        if short:
            lists = [tuple(filter(None, keys)) for keys in lists]
        tabs, head = (y + 1, y + 3) if short else (y + 2, y + 5)
        self._draw_tabs(frame, left, tabs)
        frame.write(left, head, "On This Tab", palette.faint)
        frame.write(right, head, "Everywhere", palette.faint)
        first = head + (1 if short else 2)
        self._draw_keys(frame, left, first, half, lists[1 + self._shown])
        self._draw_keys(frame, right, first, half, lists[0])
        bottom = first + max(map(len, lists)) + (0 if short else 1)
        version, column = bottom + 1, left
        if short:
            version, column = first + len(lists[0]), right
        end = frame.write(column, version, "qbit-ops ", palette.faint)
        end = frame.write(end, version, __version__, palette.faint)
        if short:
            return max(bottom, version + 1)
        frame.write(end + 3, version, REPOSITORY, palette.faint)
        return self.buttons(
            frame, x + 2, bottom, width - 4, ("Done", self.stage.close)
        )

    def _draw_tabs(self, frame: Frame, x: int, y: int) -> None:
        palette = frame.palette
        for number, page in enumerate(self._pages):
            chosen = number == self._shown
            ink = palette.text if chosen else palette.faint
            end = frame.write(x, y, page.title, ink, bold=chosen)
            if chosen:
                for column in range(x, end):
                    part = (column - x) / (end - x)
                    frame.put(column, y + 1, "━", across(palette.brand, part))
            self.zones.append(
                Zone(
                    x - 1,
                    y,
                    end + 1,
                    y + 2,
                    lambda number=number: self._show(number),
                )
            )
            x = end + 3

    def _draw_keys(
        self,
        frame: Frame,
        x: int,
        y: int,
        width: int,
        keys: Sequence[tuple[str, str] | None],
    ) -> None:
        for row, entry in enumerate(keys, start=y):
            if entry:
                does, key = entry
                frame.write(x, row, does, frame.palette.soft)
                frame.write_right(x + width, row, key, bold=True)

    def _show(self, number: int) -> None:
        self._shown = number % len(self._pages)

    def hints(self) -> Sequence[Hint | None]:
        return (Hint(BOTH_TABS, "Other Tabs"), Hint("enter", "Done"))

    def press_key(self, key: str) -> bool:
        if key in ("right", "tab"):
            self._show(self._shown + 1)
        elif key in ("left", "shift+tab"):
            self._show(self._shown - 1)
        elif key.isdecimal() and 1 <= int(key) <= len(self._pages):
            self._show(int(key) - 1)
        elif key in ("enter", "escape", "?"):
            self.stage.close()
        elif key == "*":
            self.stage.show(StarWindow(self.stage))
        elif key == "!":
            self.stage.show(BugWindow(self.stage))
        else:
            return False
        return True

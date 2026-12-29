"""Every order the list of torrents knows. Moving tries one."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.pages.torrents_data import Order
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.window import Window, highlight

#: The orders above the line which sets the others apart.
_FIRST = 7


class Sortable(Protocol):
    order: Order
    reverse: bool

    @property
    def orders(self) -> tuple[Order, ...]: ...

    @property
    def followed(self) -> str | None: ...

    def sort_by(
        self, order: Order, *, reverse: bool = False, follow: str | None = None
    ) -> None: ...


class SortWindow(Window):
    width = 44
    veil = 0.0

    def __init__(self, stage: Stage, page: Sortable) -> None:
        super().__init__(stage)
        self._page = page
        self._before = page.order, page.reverse, page.followed

    def place(self, frame: Frame, width: int, height: int) -> tuple[int, int]:
        """Above the key that opened it, at the end of the footer."""
        return frame.width - 2 - width, frame.height - 3 - height

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        palette = frame.palette
        frame.write(x + 3, y, "Sort By", palette.faint)
        rule = "─" * (width - 6)
        frame.write(x + 3, y + 1, rule, palette.line)
        frame.write(x + 3, y + 2 + _FIRST, rule, palette.line)
        for number, order in enumerate(self._page.orders):
            line = y + 2 + number + (number >= _FIRST)
            chosen = order is self._page.order
            end = x + width - 3
            if chosen:
                highlight(frame, x + 1, line, width - 2)
                frame.write(x + 3, line, "✓", bold=True)
                self._draw_ways(frame, end, line, order)
            else:
                frame.write_right(end, line, order.forward, palette.faint)
            ink = palette.text if chosen else palette.soft
            frame.write(x + 6, line, order.label, ink, bold=chosen)
            self.zones.append(
                Zone(
                    x,
                    line,
                    x + width,
                    line + 1,
                    lambda order=order: self._take(order),
                )
            )
        return y + 3 + len(self._page.orders)

    def _draw_ways(
        self, frame: Frame, end: int, line: int, order: Order
    ) -> None:
        """The way in force between two arrows, the one which leads to the
        other way lit."""
        palette, turned = frame.palette, self._page.reverse
        way = order.backward if turned else order.forward
        start = frame.write_right(end - 2, line, way) - 2
        lit, unlit = palette.text, palette.line
        frame.write(start, line, "‹", lit if turned else unlit, bold=True)
        frame.write(end - 1, line, "›", unlit if turned else lit, bold=True)

    def hints(self) -> Sequence[Hint | None]:
        return (
            Hint("↑↓", "Try"),
            Hint("←→", "Reverse"),
            Hint("enter", "Keep"),
            Hint("esc", "Back to the Previous One"),
        )

    def press_key(self, key: str) -> bool:
        if key in ("up", "down", "tab", "shift+tab"):
            step = 1 if key in ("down", "tab") else -1
            orders = self._page.orders
            here = orders.index(self._page.order)
            self._page.sort_by(orders[(here + step) % len(orders)])
        elif key in ("left", "right"):
            self._turn_around()
        elif key in ("enter", "s"):
            self.stage.close()
        elif key == "escape":
            self.cancel()
        else:
            return False
        return True

    def cancel(self) -> None:
        order, reverse, follow = self._before
        self._page.sort_by(order, reverse=reverse, follow=follow)
        super().cancel()

    def _take(self, order: Order) -> None:
        """A click tries an order and keeps it, the one in force as it is."""
        if order is not self._page.order:
            self._page.sort_by(order)
        self.stage.close()

    def _turn_around(self) -> None:
        page = self._page
        page.sort_by(page.order, reverse=not page.reverse)

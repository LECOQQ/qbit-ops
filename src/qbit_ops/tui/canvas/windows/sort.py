"""Every order the list of torrents knows. Moving tries one."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.pages.torrents_data import ORDERS, Order
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.window import Window, highlight


class Sortable(Protocol):
    order: Order
    reverse: bool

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
        frame.write(x + 3, y + 1, "─" * (width - 6), palette.line)
        for line, order in enumerate(ORDERS, start=y + 2):
            chosen = order is self._page.order
            if chosen:
                highlight(frame, x + 1, line, width - 2)
                frame.write(x + 3, line, "✓", bold=True)
                way = order.backward if self._page.reverse else order.forward
                end = x + width - 3
                start = frame.write_right(end, line, f"‹ {way} ›", palette.soft)
                self.zones.append(
                    Zone(start, line, end, line + 1, self._turn_around)
                )
            ink = palette.text if chosen else palette.soft
            frame.write(x + 6, line, order.label, ink, bold=chosen)
            if not chosen:
                self.zones.append(
                    Zone(
                        x,
                        line,
                        x + width,
                        line + 1,
                        lambda order=order: self._page.sort_by(order),
                    )
                )
        return y + 2 + len(ORDERS)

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
            here = ORDERS.index(self._page.order)
            self._page.sort_by(ORDERS[(here + step) % len(ORDERS)])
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

    def _turn_around(self) -> None:
        page = self._page
        page.sort_by(page.order, reverse=not page.reverse)

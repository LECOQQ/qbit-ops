"""The tabs that are still drawn by the current TUI only."""

from __future__ import annotations

from collections.abc import Sequence

from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.stage import Page


class _PendingPage(Page):
    def draw(self, frame: Frame) -> list[Zone]:
        middle = frame.height // 2 - 1
        frame.write_centred(0, middle, frame.width, self.title, bold=True)
        frame.write_centred(
            0, middle + 1, frame.width, "Not here yet", frame.palette.faint
        )
        return []

    def hints(self) -> Sequence[Hint | None]:
        return (Hint("?", "Help"), Hint("q", "Quit"))


class TorrentsPage(_PendingPage):
    title = "Torrents"


class TrackersPage(_PendingPage):
    title = "Trackers"


class SpacePage(_PendingPage):
    title = "Space"


class HistoryPage(_PendingPage):
    title = "History"

"""How many torrents qBittorrent runs at once, as the windows say it.

The preferences hold it and no refresh reads them: a window asks once, for
each instance it shows.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from qbit_core.features.status import QueueSettings
from qbit_ops.tui.state import ConnectionState, TuiController, TuiState

if TYPE_CHECKING:
    from qbit_ops.tui.canvas.window import Window


class QueueReads:
    """What one window has asked."""

    def __init__(self, window: Window) -> None:
        self._window = window
        self._asked: set[tuple[TuiController, int]] = set()

    def ask(self, controller: TuiController) -> None:
        """Ask an instance that answers, unless it was already: one that
        does not is not signed in to for this."""
        key = controller, controller.connection_generation
        if (
            key in self._asked
            or controller.state.connection is not ConnectionState.CONNECTED
        ):
            return
        # A page reads one thing at a time: ask again while it is busy.
        if self._window.stage.read(
            partial(controller.collect_queue, self._wanted),
            partial(_take, controller),
        ):
            self._asked.add(key)

    def _wanted(self) -> bool:
        stage = self._window.stage
        return stage.window is self._window and not stage.leaving()


def _take(
    controller: TuiController,
    queue: QueueSettings | None,
    error: Exception | None,
) -> None:
    if error is None:
        if queue is not None:
            controller.apply_queue(queue)
    elif controller.state.queue is None:
        controller.apply_queue(QueueSettings())


def queue_said(state: TuiState, unread: str) -> str:
    """`5 down, 20 up`, `Off`, or `unread` while nothing was read."""
    queue = state.queue
    if queue is None:
        answers = state.connection is ConnectionState.CONNECTED
        return "…" if answers else unread
    if queue.enabled is False:
        return "Off"
    downloads, uploads = queue.active_downloads, queue.active_uploads
    if queue.enabled is None or downloads is None or uploads is None:
        return "unknown"
    return f"{_at_once(downloads)} down, {_at_once(uploads)} up"


def _at_once(limit: int) -> str:
    """A negative limit is qBittorrent's way to say there is none."""
    return str(limit) if limit >= 0 else "no limit"

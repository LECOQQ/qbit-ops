"""The Textual application of the canvas: its timers and its workers.

Every call to qBittorrent runs on a thread started here; its result is
applied to the state on the UI thread, never from that thread.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from functools import partial
from typing import Any

from textual.app import ComposeResult
from textual.worker import Worker, WorkerState

from qbit_core.errors import AppError, ErrorCategory
from qbit_core.features.trackers import sanitize_tracker_text
from qbit_core.qbit.client import failure_text
from qbit_ops.app_services import create_qbit_client
from qbit_ops.config import stop_password_commands
from qbit_ops.tui.canvas.palettes import DEFAULT_PALETTE
from qbit_ops.tui.canvas.screen import CanvasScreen
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import MOVING
from qbit_ops.tui.safe_trace import SafeTraceApp
from qbit_ops.tui.state import (
    ConnectionState,
    TuiController,
    connection_policy,
)

SAMPLE_SECONDS = 1.0

type Outcome = tuple[int, Any, Exception | None]


async def _on_daemon_thread[T](call: Callable[[], T]) -> T:
    """Await `call` on a thread that does not hold the process back.

    A thread worker runs on the executor of the event loop, which is joined
    at exit: a read the instance never answers would keep the terminal for
    its whole timeout. `call` must not raise.
    """
    loop = asyncio.get_running_loop()
    done: asyncio.Future[T] = loop.create_future()

    def settle(outcome: T) -> None:
        if not done.done():
            done.set_result(outcome)

    def run() -> None:
        outcome = call()
        # The loop is closed once the application has left.
        with suppress(RuntimeError):
            loop.call_soon_threadsafe(settle, outcome)

    threading.Thread(target=run, daemon=True).start()
    return await done


class CanvasApp(SafeTraceApp):
    """One full-size widget, and three reads that never overlap."""

    ENABLE_COMMAND_PALETTE = False
    CSS = "Screen { background: transparent; }"

    def __init__(
        self,
        *,
        client_factory: Any = create_qbit_client,
        host: str | None = None,
        refresh_interval: float,
        theme: str = DEFAULT_PALETTE,
        keep_theme: Callable[[str], bool] = lambda name: True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__()
        self.controller = TuiController(
            client_factory=client_factory, host=host
        )
        self._refresh_interval = refresh_interval
        self._clock = clock
        self._theme_name = theme
        self._keep_theme = keep_theme
        self._reads: dict[str, Worker[Outcome]] = {}
        self._sample_tick: int | None = None
        self._peers_owed = False
        self._leaving = False

    def compose(self) -> ComposeResult:
        self.shell = Shell(
            self.controller,
            theme=self._theme_name,
            calm=self.animation_level == "none",
            keep_theme=self._keep_theme,
        )
        self.canvas = CanvasScreen(self.shell, self._clock)
        yield self.canvas

    def on_mount(self) -> None:
        self.canvas.focus()
        self.set_interval(MOVING, self.canvas.tick)
        self.set_interval(self._refresh_interval, self._refresh_library)
        self.set_interval(SAMPLE_SECONDS, self._sample_rates)
        self._refresh_library()

    def exit(self, *args: Any, **kwargs: Any) -> None:
        # Threads hold the exit back: one that waits for a password command,
        # one that reads the peers of many torrents.
        self._leaving = True
        stop_password_commands()
        super().exit(*args, **kwargs)

    # -- workers -------------------------------------------------------------

    def _start(self, name: str, read: Callable[[], Any]) -> bool:
        """Run `read` on a thread, unless the previous one still runs: a
        slow instance is asked less often, never by several at once."""
        running = self._reads.get(name)
        if not self.is_running or (running and not running.is_finished):
            return False
        generation = self.controller.connection_generation

        def body() -> Outcome:
            try:
                return generation, read(), None
            except Exception as error:
                return generation, None, error

        self._reads[name] = self.run_worker(
            partial(_on_daemon_thread, body),
            name=name,
            group=name,
            exit_on_error=False,
        )
        return True

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.state is not WorkerState.SUCCESS or not self.is_running:
            return
        assert event.worker.result is not None
        generation, result, error = event.worker.result
        if generation != self.controller.connection_generation:
            return
        apply = {
            "refresh": self._apply_refresh,
            "peers": self._apply_peers,
            "rates": self._apply_rates,
        }[event.worker.name]
        try:
            apply(result, error)
        except Exception as defect:
            self._halt(defect)
        self.canvas.paint()

    def _halt(self, defect: Exception) -> None:
        text = sanitize_tracker_text(failure_text(defect))
        self.controller.mark_halted(
            AppError(
                category=ErrorCategory.INTERNAL,
                code="internal_error",
                message=f"{type(defect).__name__}: {text}",
            )
        )

    def _refresh_library(self) -> None:
        policy = connection_policy(self.controller.state.connection)
        if policy.logs_in or self.controller.login_owed:
            self._start("refresh", self.controller.collect_refresh)

    def _apply_refresh(self, result: Any, error: Exception | None) -> None:
        if error is not None:
            self.controller.apply_refresh_failure(error)
            return
        self.controller.apply_refresh_success(result)
        self._peers_owed = True
        self._read_peers()

    def _read_peers(self) -> None:
        """Once per refresh, and only if the page on screen shows them."""
        if not self._peers_owed or not self.shell.page.shows_peers:
            return
        controller = self.controller
        if self._start(
            "peers",
            lambda: controller.collect_peer_traffic(lambda: not self._leaving),
        ):
            self._peers_owed = False

    def _apply_peers(self, result: Any, error: Exception | None) -> None:
        # The refresh is what tells how the connection is.
        if error is None:
            self.controller.apply_peer_traffic(result)
        else:
            self.controller.apply_peer_failure()

    def _sample_rates(self) -> None:
        if self.controller.state.connection is not ConnectionState.CONNECTED:
            return
        # Back on a page that shows them, the peers are read without waiting
        # for the next refresh.
        self._read_peers()
        tick = self.controller.open_rate_slot()
        controller = self.controller
        if self._start(
            "rates",
            lambda: controller.collect_transfer_rates(
                lambda: controller.has_client() and not self._leaving
            ),
        ):
            self._sample_tick = tick

    def _apply_rates(self, result: Any, error: Exception | None) -> None:
        tick, self._sample_tick = self._sample_tick, None
        if error is None and result is not None and tick is not None:
            self.controller.settle_rate_sample(tick, result)


def run_canvas(
    *,
    client_factory: Any = create_qbit_client,
    host: str | None = None,
    refresh_interval: float,
    theme: str = DEFAULT_PALETTE,
    keep_theme: Callable[[str], bool] = lambda name: True,
) -> None:
    """Run the canvas TUI until the operator quits."""
    CanvasApp(
        client_factory=client_factory,
        host=host,
        refresh_interval=refresh_interval,
        theme=theme,
        keep_theme=keep_theme,
    ).run()

"""The Textual application of the canvas: its timers and its workers.

Every call to qBittorrent runs on a thread started here; its result is
applied to the state on the UI thread, never from that thread.

One `TuiController` per instance shown. A read belongs to the controller
that asked for it: what an instance answers never reaches another's state.
"""

from __future__ import annotations

import asyncio
import gc
import math
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from functools import partial
from typing import Any

from textual.app import ComposeResult
from textual.timer import Timer
from textual.worker import Worker, WorkerState

from qbit_core.errors import AppError, ErrorCategory, QbitConnectionError
from qbit_core.features.space import FREE_SPACE_SECONDS
from qbit_core.features.status import StatusSnapshot
from qbit_core.features.trackers import sanitize_tracker_text
from qbit_core.qbit.client import failure_text
from qbit_ops.app_services import (
    TuiRefreshResult,
    bounded_clients,
    create_qbit_client,
)
from qbit_ops.config import (
    DEFAULT_INSTANCE_NAME,
    ConfigError,
    InstanceSummary,
    describe_instances,
    load_instance_config,
    selected_instance,
    stop_password_commands,
)
from qbit_ops.connecting import Saved, Typed, shown_address
from qbit_ops.history_store import HistoryWrite
from qbit_ops.tui.canvas.frame import spelled
from qbit_ops.tui.canvas.palettes import DEFAULT_PALETTE
from qbit_ops.tui.canvas.screen import CanvasScreen
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import MOVING, Instance
from qbit_ops.tui.canvas.together import ALL_TOGETHER, TOGETHER
from qbit_ops.tui.client_guard import HALTED_REFUSAL
from qbit_ops.tui.clipboard import copy_to_system_clipboard
from qbit_ops.tui.data import (
    CHANGES_SECONDS,
    SPACE_SECONDS,
    TRACKERS_SECONDS,
    Reading,
    read_failure,
)
from qbit_ops.tui.safe_trace import SafeTraceApp
from qbit_ops.tui.state import (
    ConnectionState,
    TransferRates,
    TuiController,
    connection_policy,
)

SAMPLE_SECONDS = 1.0
#: What quitting gives the last write of the history. A large one is left
#: unfinished: the file stays as it was, and the amounts it misses are read
#: again from the counters of qBittorrent.
CLOSE_SECONDS = 0.5
#: The longest a sign-in waits for one answer; twice that after it started,
#: no more of it is sent.
SIGN_IN_SECONDS = 5.0
#: How long a try waits for the reads under way before it goes on beside them.
LEFT_SECONDS = 1.0

_HISTORY_NOT_WRITTEN = {
    HistoryWrite.UNWRITABLE: "History not recorded: it cannot be written.",
    HistoryWrite.UNREADABLE: "History not recorded: it cannot be read.",
    HistoryWrite.NEWER: "History not recorded: a newer qbit-ops wrote it.",
}

#: The controller that asked, its connection generation, what came back.
type Outcome = tuple[TuiController | None, int, Any, Exception | None]
#: How to reach another instance: its client factory and its address.
type Connect = Callable[[str], tuple[Callable[[], Any], str | None]]


def connect_instance(name: str) -> tuple[Callable[[], Any], str | None]:
    """The client factory and the address of the configured instance
    `name`. A configuration that cannot be read is raised by the factory."""

    def factory() -> Any:
        return create_qbit_client(load_instance_config(name))

    try:
        return factory, load_instance_config(name).host
    except ConfigError:
        return factory, None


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
    """One full-size widget, and reads that never overlap themselves."""

    ENABLE_COMMAND_PALETTE = False
    CSS = "Screen { background: transparent; }"
    #: The first defect of the program that stopped the application.
    defect: Exception | None = None

    def _handle_exception(self, error: Exception) -> None:
        # Textual would print its own trace and return as after a quit:
        # `run_canvas` raises the defect instead.
        self.defect = self.defect or error
        super()._handle_exception(error)
        self._exit_renderables.clear()

    def __init__(
        self,
        *,
        client_factory: Any = create_qbit_client,
        host: str | None = None,
        refresh_interval: float,
        theme: str = DEFAULT_PALETTE,
        keep_theme: Callable[[str], bool] = lambda name: True,
        clock: Callable[[], float] = time.monotonic,
        connect: Connect = connect_instance,
        system_copy: Callable[[str], bool] = copy_to_system_clipboard,
        first_run: bool = False,
    ) -> None:
        super().__init__()
        self._system_copy = system_copy
        self._first_run = first_run
        # Cleared while a connection is tried: the environment is then the
        # try's, and nothing of an instance is sent.
        self._may_send = threading.Event()
        self._may_send.set()
        left = threading.Event()
        self.controller = TuiController(
            client_factory=self._bounded(
                client_factory, selected_instance(), left
            ),
            host=host,
            # A session started on one connection: the default name, once
            # its file lists instances.
            name=selected_instance() or DEFAULT_INSTANCE_NAME,
        )
        #: Set once the settings a controller connected with are replaced.
        self._left = {self.controller: left}
        self.instance = selected_instance()
        """The name of the instance on screen, `None` when none is named."""
        self.instances: Reading[tuple[InstanceSummary, ...]] = Reading()
        self._controllers = {self.instance: self.controller}
        #: Why the TUI stopped, once an internal error did: no connection,
        #: made before or after, sends anything then.
        self._halted: AppError | None = None
        self._connect = connect
        self._refresh_interval = refresh_interval
        self._refresh_timer: Timer | None = None
        self._clock = clock
        self._theme_name = theme
        self._keep_theme = keep_theme
        self._reads: dict[tuple[TuiController | None, str], Worker] = {}
        self._due: dict[tuple[TuiController, str], float] = {}
        self._peers_owed: set[TuiController] = set()
        #: The torrents last sized up for a delete, the space reading seen
        #: then, and what of the listing the answer rests on.
        self._freed_asked: dict[
            TuiController, tuple[tuple[str, ...], object, object]
        ] = {}
        #: What the page asks about now: a read for anything else stops.
        self._freed_aim: tuple[str, ...] = ()
        #: The refresh each estimate of the whole library was asked at.
        self._estimated: dict[TuiController, StatusSnapshot | None] = {}
        self._work_done: Callable[[Any, Exception | None], None] | None = None
        self._leaving = False

    def _new_shell(self) -> Shell:
        return Shell(
            self.controller,
            theme=self._theme_name,
            calm=self.animation_level == "none",
            keep_theme=self._keep_theme,
            run=self._run_work,
            read=self._run_read,
            scan=self._run_scan,
            recount=self._run_recount,
            copy=self._copy,
            refresh=self._refresh_library,
            leaving=lambda: self._leaving,
            interval=self._refresh_interval,
            retime=self._retime,
            choose_history=self._choose_history,
            forget_peers=self._forget_peers,
            hold=self._hold,
            first_run=self._connected_first if self._first_run else None,
            instances=self._instance_rows,
            show_instance=self.show_instance,
            look=self._look,
            leave=self._leave,
            connected=self._connected,
            member=self._member,
        )

    def _retime(self, seconds: float) -> None:
        self._refresh_interval = seconds
        if self._refresh_timer is not None:
            self._refresh_timer.stop()
        self._refresh_timer = self.set_interval(seconds, self._refresh_library)

    def _choose_history(self, recording: bool) -> None:
        for controller in self._controllers.values():
            controller.choose_history(recording)

    def _forget_peers(self) -> None:
        for controller in self._controllers.values():
            controller.forget_peers()

    def compose(self) -> ComposeResult:
        self.shell = self._new_shell()
        self.canvas = CanvasScreen(self.shell, self._clock)
        yield self.canvas

    def on_mount(self) -> None:
        self.canvas.focus()
        self.set_interval(MOVING, self.canvas.tick)
        self._retime(self._refresh_interval)
        self.set_interval(SAMPLE_SECONDS, self._sample_rates)
        self.set_interval(MOVING, self._read_freed)
        self.set_interval(MOVING, self._read_estimate)
        self._start("instances", describe_instances, None)
        self._refresh_library()

    def exit(self, *args: Any, **kwargs: Any) -> None:
        # Threads stop asking: one that waits for a password command, one
        # that reads the peers or the trackers of many torrents.
        self._leaving = True
        stop_password_commands()
        shell = getattr(self, "shell", None)  # none before the first image
        if shell is not None:
            shell.page.gone()
        super().exit(*args, **kwargs)

    def close_history(self, seconds: float = CLOSE_SECONDS) -> None:
        """Write what the recorders still hold, within `seconds`."""

        def close() -> None:
            # Each one is closed, whatever another raises. The stack goes
            # from its last to its first: the instance of the launch leads.
            with ExitStack() as closing:
                for controller in reversed(self._controllers.values()):
                    closing.callback(controller.close_history)

        writing = threading.Thread(target=close, daemon=True)
        writing.start()
        writing.join(seconds)

    def show_instance(self, name: str) -> None:
        """Show another configured instance, on its own connection, or
        `TOGETHER` for all of them; what each one read stays with it."""
        if name == self.instance:
            return
        self.instance = name
        # All together, the connection of the one left still holds what is
        # no instance's own, such as the settings of the tool.
        if name != TOGETHER:
            self.controller = self._member(name)
        # What its window has not started must not be, once out of sight,
        # and what it was only trying is put back.
        if window := self.shell.stage.window:
            window.cancel()
        self._replace_shell()

    def _member(self, name: str) -> TuiController:
        """The connection of the instance `name`, made on first use."""
        controller = self._controllers.get(name)
        if controller is None:
            factory, host = self._connect(name)
            left = threading.Event()
            controller = TuiController(
                client_factory=self._bounded(factory, name, left),
                host=host,
                name=name,
            )
            if self._halted:
                controller.mark_halted(self._halted)
            self._controllers[name] = controller
            self._left[controller] = left
        return controller

    def _bounded(
        self,
        factory: Callable[[], Any],
        name: str | None,
        left: threading.Event,
    ) -> Callable[[], Any]:
        """`factory`, whose client sends nothing while a connection is tried,
        nor once `left` is set, and signs in no more after an internal error.
        A sign-in nobody answers is given up early, unless `name` is the
        instance on screen: that one keeps the usual wait."""

        def connect() -> Any:
            limit = math.inf if name == self.instance else SIGN_IN_SECONDS
            deadline = math.inf
            signed_in = False

            def wanted() -> bool:
                nonlocal deadline
                held = time.monotonic()
                self._may_send.wait()
                now = time.monotonic()
                if deadline == math.inf:
                    # From the first request: a password command came before.
                    deadline = now + 2 * limit
                else:
                    deadline += now - held
                return not left.is_set() and (
                    signed_in or (now < deadline and not self._halted)
                )

            try:
                with bounded_clients(
                    send_while=wanted,
                    sign_in_timeout=None if limit == math.inf else limit,
                ):
                    client = factory()
            except QbitConnectionError:
                if time.monotonic() < deadline:
                    raise
                raise QbitConnectionError(
                    "No answer in time from qBittorrent."
                ) from None
            signed_in = True
            return client

        return connect

    def _instance_rows(self) -> list[Instance]:
        listed = self.instances.value
        if listed is None:
            if self.instances.failure is None:
                return []
            # What cannot be listed leaves the one on screen.
            name = self.instance or "default"
            default = self.instance is None
            return [Instance(name, "", self.controller.state, True, default)]
        rows = []
        for each in listed:
            controller = self._controllers.get(each.name)
            rows.append(
                Instance(
                    each.name,
                    each.host.partition("://")[2] or each.host,
                    None if controller is None else controller.state,
                    each.name == self.instance,
                    each.default,
                )
            )
        if len(rows) > 1:
            everyone = Instance(TOGETHER, "", None, self.instance == TOGETHER)
            rows.insert(0, everyone)
        return rows

    def _look(self) -> None:
        self._start("instances", describe_instances, None)
        self._refresh_library()

    def _watched(self) -> tuple[TuiController, ...]:
        """The connections of what is on screen, and every other one while a
        window shows them all."""
        window = self.shell.stage.window
        everyone = self.instance == TOGETHER
        shown = () if everyone else (self.controller,)
        if not everyone and (window is None or not window.watches_instances):
            return shown
        others = (
            self._member(each.name)
            for each in self.instances.value or ()
            if each.name != self.instance
        )
        return (*shown, *others)

    def _shows(self, controller: TuiController) -> bool:
        """Whether the page on screen shows what `controller` reads. Asked
        from threads too: it makes no connection."""
        return self.instance == TOGETHER or controller is self.controller

    def _replace_shell(self) -> None:
        self.shell.page.gone()
        shell = self._new_shell()
        shell.current = self.shell.current
        for number, page in enumerate(shell.pages):
            page.shown = number == shell.current
        shell.stage.palette = self.shell.stage.palette
        shell.stage.now = self.shell.stage.now
        for new, previous in zip(shell.pages, self.shell.pages, strict=True):
            new.carry(previous)
        self.shell = self.canvas.shell = shell
        self._refresh_library()
        self.canvas.paint()

    def _connected_first(
        self, typed: Typed, saved: Saved, version: str
    ) -> None:
        """The install has its connection: read it and show the tabs."""
        self._first_run = False
        self.controller.reset_connection(saved.host)
        self.instance = selected_instance()
        self._controllers = {self.instance: self.controller}
        self._replace_shell()
        self._say_connected(typed, saved, version)
        self._start("instances", describe_instances, None)

    def _leave(self, typed: Typed) -> None:
        """What the former settings connected sends nothing more: the
        session then takes those just written."""
        # The first connection of an install is kept, and only reset.
        if self._first_run:
            return
        name = typed.name or DEFAULT_INSTANCE_NAME
        for each in {typed.previous or name, name}:
            if (controller := self._controllers.get(each)) is not None:
                self._left[controller].set()

    def _connected(self, typed: Typed, saved: Saved, version: str) -> None:
        """An instance was added or edited: show it, on a connection made
        from what was just written."""
        name = typed.name or "default"
        # What the former settings connected is dropped with them.
        self._controllers.pop(typed.previous or name, None)
        self._controllers.pop(name, None)
        self.instance, self.controller = name, self._member(name)
        self._replace_shell()
        self._say_connected(typed, saved, version)
        self._look()

    def _say_connected(self, typed: Typed, saved: Saved, version: str) -> None:
        stage = self.shell.stage
        name = spelled(typed.name or shown_address(saved.host))
        if saved.warnings:
            said, count = saved.warnings[0], len(saved.warnings)
            if count > 1:
                # The count first: a long line is clipped at its end.
                said = f"{count} warnings, first: {said}"
            stage.warn(spelled(said))
        elif version:
            stage.tell(f"Connected to {name}, qBittorrent {spelled(version)}")
        else:
            stage.tell(f"Saved {name}. It will connect when it answers")

    @contextmanager
    def _hold(self, waiting: Callable[[], bool]) -> Iterator[None]:
        """No request of any instance, while a connection is being tried.

        Raises `ConfigError` once the TUI stopped: no connection is tried.
        """
        if self._halted:
            raise ConfigError(HALTED_REFUSAL)
        until = time.monotonic() + LEFT_SECONDS

        def reading() -> bool:
            return waiting() and time.monotonic() < until

        self._may_send.clear()
        try:
            with ExitStack() as stack:
                for controller in tuple(self._controllers.values()):
                    # A read nobody answers is left behind: what it would
                    # send next waits for the try to end.
                    with suppress(TimeoutError):
                        stack.enter_context(
                            controller.requests_held_back(reading)
                        )
                yield
        finally:
            self._may_send.set()

    # -- workers -------------------------------------------------------------

    def _under_way(self, name: str, controller: TuiController | None) -> bool:
        """Whether a read runs, or its answer is not taken in yet: the next
        one would start from what stood before it."""
        worker = self._reads.get((controller, name))
        return worker is not None and worker.state not in (
            WorkerState.CANCELLED,
            WorkerState.ERROR,
        )

    def _start(
        self,
        name: str,
        read: Callable[[], Any],
        controller: TuiController | None,
    ) -> bool:
        """Run `read` on a thread, unless the previous one still runs: a
        slow instance is asked less often, never by several at once."""
        if (
            not self.is_running
            or self._leaving
            or self._under_way(name, controller)
        ):
            return False
        generation = (
            0 if controller is None else controller.connection_generation
        )

        def body() -> Outcome:
            try:
                return controller, generation, read(), None
            except Exception as error:
                return controller, generation, None, error

        self._reads[controller, name] = self.run_worker(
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
        controller, generation, result, error = event.worker.result
        name = event.worker.name
        self._reads.pop((controller, name), None)
        if controller is None:
            self._apply_instances(result, error)
            self.canvas.changed()
            return
        # Whoever asked for some work waits for its end, whatever happened
        # to the connection since. What the disk says is of no connection.
        if (
            name not in ("work", "links", "recount")
            and generation != controller.connection_generation
        ):
            return
        apply = {
            "refresh": self._apply_refresh,
            "peers": self._apply_peers,
            "rates": self._apply_rates,
            "record": self._apply_recorded,
            "freed": self._apply_freed,
            "estimate": self._apply_estimate,
            "work": self._end_work,
            "detail": self._end_read,
            "links": self._end_read,
            "recount": self._end_read,
        }.get(name)
        try:
            if apply is None:
                self._apply_data(name, controller, result, error)
            else:
                apply(controller, result, error)
        except Exception as defect:
            self._halt(controller, defect)
        self.canvas.changed()

    def _run_work(
        self,
        work: Callable[[], Any],
        done: Callable[[Any, Exception | None], None],
    ) -> bool:
        """What a window asks for, one at a time."""
        if self._work_done is not None or not self._start(
            "work", work, self.controller
        ):
            return False
        asked, name = self.shell.stage, self.instance or "default"
        if self.instance == TOGETHER:
            name = ALL_TOGETHER

        def settle(result: Any, error: Exception | None) -> None:
            before = asked.notice
            done(result, error)
            said = asked.notice
            # Another instance came on screen while this one was answering.
            if (
                asked is not self.shell.stage
                and said is not None
                and said is not before
            ):
                self.shell.stage.relay(said, name)

        self._work_done = settle
        return True

    def _run_read(
        self,
        work: Callable[[], Any],
        done: Callable[[Any, Exception | None], None],
    ) -> bool:
        """What a page asks for, one at a time. An answer of a connection
        since left is dropped, as the other reads are."""
        return self._run_apart("detail", work, done)

    def _run_scan(
        self,
        work: Callable[[], Any],
        done: Callable[[Any, Exception | None], None],
    ) -> bool:
        """A read of the disk, one at a time, apart from the reads of the
        server: it may take long, and keeps none of them waiting."""
        return self._run_apart("links", work, done)

    def _run_recount(
        self,
        work: Callable[[], Any],
        done: Callable[[Any, Exception | None], None],
    ) -> bool:
        """The links a question reads again, apart from a read of every
        torrent under way."""
        return self._run_apart("recount", work, done)

    def _run_apart(
        self,
        name: str,
        work: Callable[[], Any],
        done: Callable[[Any, Exception | None], None],
    ) -> bool:
        def read() -> tuple[Any, Any, Exception | None]:
            try:
                return done, work(), None
            except Exception as error:
                return done, None, error

        return self._start(name, read, self.controller)

    def _end_read(
        self, controller: TuiController, result: Any, error: Exception | None
    ) -> None:
        done, answer, failure = result
        done(answer, failure)

    def _copy(self, text: str) -> bool:
        """Both ways: through the terminal, which nothing confirms, and
        through the system, which does."""
        self.copy_to_clipboard(text)
        return self._system_copy(text)

    def _end_work(
        self, controller: TuiController, result: Any, error: Exception | None
    ) -> None:
        done, self._work_done = self._work_done, None
        if done is not None:
            done(result, error)

    def _halt(self, controller: TuiController, defect: Exception) -> None:
        # The words of a defect may carry an address or a key: they are
        # logged, its type alone is shown.
        text = sanitize_tracker_text(failure_text(defect))
        self.log.error(f"{type(defect).__name__}: {text}")
        self._halted = AppError(
            category=ErrorCategory.INTERNAL,
            code="internal_error",
            message=f"{type(defect).__name__}. Restart qbit-ops.",
        )
        for each in {controller, *self._controllers.values()}:
            each.mark_halted(self._halted)

    def _apply_instances(self, result: Any, error: Exception | None) -> None:
        if error is not None:
            self.instances = self.instances.failed(read_failure(error))
            return
        self.instances = Reading(result)
        if self.instance is None:
            self.instance = next(
                (each.name for each in result if each.default), None
            )
            self._controllers = {self.instance: self.controller}
        # A window waits for the list to read them all.
        if len(self._watched()) > 1:
            self._refresh_library()

    def _refresh_library(self) -> None:
        if self._first_run:
            return
        for controller in self._watched():
            if connection_policy(controller.state.connection).logs_in:
                self._start("refresh", controller.collect_refresh, controller)

    def _apply_refresh(
        self,
        controller: TuiController,
        result: TuiRefreshResult,
        error: Exception | None,
    ) -> None:
        # What a replaced connection answers late is dropped: a refused
        # request is no outage, and a reading is of the former settings.
        if self._left[controller].is_set():
            return
        if error is not None:
            controller.apply_refresh_failure(error)
            if controller.state.connection is ConnectionState.RECONNECTING:
                self._record(controller, None)
            return
        controller.apply_refresh_success(result)
        self._record(controller, result)
        self._peers_owed.add(controller)
        self._read_peers()
        self._read_data(controller)

    def _record(
        self, controller: TuiController, result: TuiRefreshResult | None
    ) -> None:
        """Give the history recorder one reading, unless the write of the
        previous one still runs: the counters carry what it held. Nothing
        is recorded before "Keep History" is known."""
        if (
            not controller.records_history
            or controller.state.history_recording is not True
            or self._under_way("record", controller)
        ):
            return
        self._start("record", controller.history_job(result), controller)

    def _apply_recorded(
        self,
        controller: TuiController,
        result: Any,
        error: Exception | None,
    ) -> None:
        if error is not None:
            controller.apply_read_failure("history", error)
            return
        before = controller.state.history_write
        controller.apply_recorded(result)
        said = _HISTORY_NOT_WRITTEN.get(result[0])
        if said and result[0] != before and self._shows(controller):
            self.shell.stage.warn(said)

    def _read_data(self, controller: TuiController) -> None:
        """Start what is due of the data beside the library of an instance
        on screen."""
        if (
            not self._shows(controller)
            or controller.state.connection is not ConnectionState.CONNECTED
            or not controller.may_read_data()
        ):
            return

        def wanted() -> bool:
            return not self._leaving and self._shows(controller)

        now = self._clock()
        if controller.trackers_owed:
            # A change was written: what the page lists is no longer so.
            controller.trackers_owed = False
            self._due.pop((controller, "trackers"), None)
        if controller.folders_owed and not self._under_way(
            "free_space", controller
        ):
            controller.folders_owed = False
            self._due.pop((controller, "free_space"), None)
        for name, seconds, collect in (
            ("history", math.inf, controller.collect_history),
            ("changes", CHANGES_SECONDS, controller.collect_changes),
            ("space", SPACE_SECONDS, controller.collect_space),
            (
                "free_space",
                FREE_SPACE_SECONDS,
                partial(controller.collect_free_space, wanted),
            ),
            (
                "trackers",
                TRACKERS_SECONDS,
                partial(controller.collect_trackers, wanted),
            ),
        ):
            if now >= self._due.get((controller, name), 0.0) and self._start(
                name, collect, controller
            ):
                self._due[controller, name] = now + seconds

    def _apply_data(
        self,
        name: str,
        controller: TuiController,
        result: Any,
        error: Exception | None,
    ) -> None:
        if error is not None:
            controller.apply_read_failure(name, error)
            return
        if result is None:
            # Given up before it was read: due again at once.
            self._due.pop((controller, name), None)
        getattr(controller, f"apply_{name}")(result)

    def _read_freed(self) -> None:
        """What a delete would free, when the page asks about other torrents
        or a new space reading finds that the answer may have changed."""
        controller = self.controller
        hashes = self._freed_aim = self.shell.page.wants_freed()
        if (
            not hashes
            or controller.state.connection is not ConnectionState.CONNECTED
            or not controller.may_read_data()
        ):
            return
        usage = controller.state.space.value
        asked = self._freed_asked.get(controller)
        if asked is not None and asked[0] == hashes and asked[1] is usage:
            return
        # The figure on screen, kept while what it rests on has not changed.
        kept, basis = None, None
        freed = controller.state.freed
        if (
            asked is not None
            and asked[0] == hashes
            and freed.value is not None
            and freed.value[0] == hashes
            and freed.failure is None
        ):
            kept, basis = freed.value, asked[2]

        def wanted() -> bool:
            return (
                not self._leaving
                and controller is self.controller
                and self._freed_aim == hashes
            )

        request = (hashes, usage, basis)

        def read() -> tuple[object, object, Any, Exception | None]:
            # Both walk the whole listing: never on the interface thread.
            # The answer names its request: the next one may have left.
            try:
                rests_on = controller.freed_basis(hashes)
                if kept is not None and rests_on == basis:
                    return request, rests_on, kept, None
                freed = controller.collect_freed(hashes, wanted)
            except Exception as error:
                return request, None, None, error
            return request, rests_on, freed, None

        if self._start("freed", read, controller):
            self._freed_asked[controller] = request

    def _apply_freed(
        self,
        controller: TuiController,
        result: Any,
        error: Exception | None,
    ) -> None:
        request, rests_on, freed, error = result or (None, None, None, error)
        asked = self._freed_asked.get(controller)
        # A late answer leaves a newer request alone.
        if asked is not request:
            asked = None
        if error is not None:
            if asked is not None:
                controller.apply_freed_failure(asked[0], error)
            return
        if asked is not None:
            if freed is None:
                # Given up before it was read: asked again at once.
                del self._freed_asked[controller]
            else:
                self._freed_asked[controller] = (asked[0], asked[1], rests_on)
        controller.apply_freed(freed)

    def _read_estimate(self) -> None:
        """What a delete of each torrent would free, asked to each instance
        on screen once per refresh of it while the page shows it, and dropped
        once it does not."""
        shows = self.shell.page.wants_estimate()
        for controller in filter(self._shows, self._watched()):
            if not shows:
                if self._estimated.pop(controller, None) is not None:
                    controller.forget_estimate()
                continue
            status = controller.state.status
            if (
                controller.state.connection is not ConnectionState.CONNECTED
                or not controller.may_read_data()
                or self._estimated.get(controller) is status
            ):
                continue
            wanted = partial(self._still_shown, controller)
            read = partial(controller.collect_estimate, self._clock(), wanted)
            if self._start("estimate", read, controller):
                self._estimated[controller] = status

    def _still_shown(self, controller: TuiController) -> bool:
        return not self._leaving and self._shows(controller)

    def _apply_estimate(
        self,
        controller: TuiController,
        estimate: Any,
        error: Exception | None,
    ) -> None:
        if controller not in self._estimated:
            # The order was left while it was read: nothing of it is kept.
            return
        if error is not None:
            controller.apply_read_failure("estimate", error)
            return
        if estimate is None:
            # Given up before it was read: asked again at once.
            self._estimated.pop(controller, None)
        controller.apply_estimate(estimate)

    def _read_peers(self) -> None:
        """Once per refresh of each instance, and only if the page on screen
        shows them."""
        if (
            not self.shell.page.shows_peers
            or not self.shell.stage.peers_by_country
        ):
            return

        def wanted(controller: TuiController) -> bool:
            return (
                not self._leaving
                and self._shows(controller)
                and self.shell.stage.peers_by_country
            )

        for controller in tuple(self._peers_owed):
            if self._shows(controller) and self._start(
                "peers",
                partial(
                    controller.collect_peer_traffic,
                    partial(wanted, controller),
                ),
                controller,
            ):
                self._peers_owed.discard(controller)

    def _apply_peers(
        self,
        controller: TuiController,
        result: Any,
        error: Exception | None,
    ) -> None:
        # What was under way when they were switched off is not kept: it
        # would show as current once they are back on.
        if not self.shell.stage.peers_by_country:
            return
        # The refresh is what tells how the connection is.
        if error is None:
            controller.apply_peer_traffic(result)
        else:
            controller.apply_peer_failure()

    def _sample_rates(self) -> None:
        for controller in self._watched():
            if controller.state.connection is not ConnectionState.CONNECTED:
                continue
            if self._shows(controller):
                # Back on a page that shows them, the peers are read without
                # waiting for the next refresh.
                self._read_peers()
                self._read_data(controller)
            self._sample(controller)

    def _sample(self, controller: TuiController) -> None:
        tick = controller.open_rate_slot()

        def wanted() -> bool:
            return controller.has_client() and not self._leaving

        def read() -> tuple[int, TransferRates | None]:
            # The answer names its second: the next one may have been asked.
            return tick, controller.collect_transfer_rates(wanted)

        self._start("rates", read, controller)

    def _apply_rates(
        self,
        controller: TuiController,
        result: Any,
        error: Exception | None,
    ) -> None:
        if error is None:
            tick, rates = result
            if rates is not None:
                controller.settle_rate_sample(tick, rates)


def run_canvas(
    *,
    client_factory: Any = create_qbit_client,
    host: str | None = None,
    refresh_interval: float,
    theme: str = DEFAULT_PALETTE,
    keep_theme: Callable[[str], bool] = lambda name: True,
    first_run: bool = False,
) -> None:
    """Run the canvas TUI until the operator quits."""
    # The program itself is never freed. Left to the garbage collector, each
    # full pass goes through it again, and the next image comes late.
    gc.freeze()
    app = CanvasApp(
        client_factory=client_factory,
        host=host,
        refresh_interval=refresh_interval,
        theme=theme,
        keep_theme=keep_theme,
        first_run=first_run,
    )
    try:
        app.run()
    finally:
        app.close_history()
        # In the `finally`: it takes the place of what the way out raised.
        if app.defect is not None:
            raise app.defect

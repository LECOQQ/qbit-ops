"""Textual application for `qbit-ops tui` (LOW-risk bulk actions only).

Security boundary -- of the functions that plan or apply a torrent
mutation, the TUI imports only the two frozen-plan ones
(`apply_bulk_torrent_action`, `build_bulk_action_plan_from_
snapshot`), never a rescanning or deletion function, and never
`qbit_ops.cli`. This application passes them a `TuiBulkAction` only,
all `MutationRisk.LOW`. Enforced by
`tests/test_tui_security.py`, which only ever sees imports: `"delete"`
is a value, not a name, so `qbit_ops.tui.state.TuiController
.build_bulk_plan` is the one that actually keeps it unreachable, typed
`TuiBulkAction` and refusing it at runtime besides. The canvas
(`tui/canvas/`) also deletes, by one path only,
`TuiController.apply_delete_plan`, behind its own preview and
confirmation.

Every qBittorrent API call runs on a Textual thread worker, never on
the UI thread; `apply_*` (state-mutating) `TuiController` methods only
ever run from `on_worker_state_changed`, which Textual delivers on the
UI thread.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Any, cast

from rich.console import RenderableType
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.timer import Timer
from textual.widgets import (
    Button,
    DataTable,
    Input,
)
from textual.widgets.data_table import (
    CellDoesNotExist,
    ColumnDoesNotExist,
    RowDoesNotExist,
)
from textual.worker import Worker, WorkerState

from qbit_core.config import HOST_VARIABLE, QbitConfig
from qbit_core.errors import AppError, ErrorCategory, InvalidInputError
from qbit_core.features.connection_setup import (
    ConnectionAttempt,
    EnvFileExistsError,
    build_connection_config,
    try_connection,
    write_connection_env_file,
)
from qbit_core.features.explain import ExplanationReport
from qbit_core.features.status import redact_host, shown_host
from qbit_core.features.torrents import BulkTorrentActionPlan
from qbit_core.features.trackers import sanitize_tracker_text
from qbit_core.qbit.client import failure_text
from qbit_core.shared.execution import MutationStatus
from qbit_core.shared.private_file import private_mode_note
from qbit_core.shared.selection import (
    TorrentFilter,
    describe_torrent_filter,
)
from qbit_core.shared.sorting import SortOrder
from qbit_ops import REPOSITORY_NOTICE, __version__
from qbit_ops.app_services import (
    TuiRefreshResult,
    create_qbit_client,
)
from qbit_ops.config import (
    PROJECT_ENV_FILE,
    ConfigError,
    WithheldCredentialsError,
    check_instance_list,
    collect_masking_sources,
    describe_connection_config_source,
    forget_failed_password_commands,
    get_user_env_file,
    instance_host_variable,
    keep_other_lines,
    load_qbit_config,
    settings_for_a_try,
    shell_host_contradicts,
    stop_password_commands,
)
from qbit_ops.tui.clipboard import copy_to_system_clipboard
from qbit_ops.tui.formatting import (
    _COLUMN_WIDTHS,
    NARROW_WIDTH_THRESHOLD,
    TABLE_NAV_HINT,
    _column_header,
    _columns_for_width,
    _format_last_action_line,
    _format_result_notification,
    _format_torrents_title,
    _indicator_cell,
    _name_column_width,
    _progress_column_width,
    _shorten_hash,
    _torrent_row_values,
    _truncate,
    resolve_key_display,
    shown,
    sort_order_label,
)
from qbit_ops.tui.modals.actions import ActionsScreen
from qbit_ops.tui.modals.details import DetailsScreen
from qbit_ops.tui.modals.explain import ExplainScreen
from qbit_ops.tui.modals.filters import FiltersScreen
from qbit_ops.tui.modals.help import HelpScreen
from qbit_ops.tui.modals.preview import AimingScreen, PreviewScreen
from qbit_ops.tui.modals.result import ResultScreen
from qbit_ops.tui.modals.setup import SetupScreen
from qbit_ops.tui.modals.sort import SortScreen
from qbit_ops.tui.modals.value import (
    CategorySetScreen,
    TagAddScreen,
    TagRemoveScreen,
    ThrottleScreen,
    ValueActionScreen,
)
from qbit_ops.tui.safe_trace import SafeTraceApp
from qbit_ops.tui.state import (
    DEFAULT_REFRESH_INTERVAL_SECONDS,
    GRAPH_SAMPLE_INTERVAL_SECONDS,
    ConnectionState,
    FreshTorrentRead,
    MutationUiResult,
    TuiBulkAction,
    TuiController,
    Workspace,
    _classify_mutation_error,
    connection_policy,
)
from qbit_ops.tui.theme import (
    BRAND_CSS_VARIABLES,
    QBIT_OPS_THEME,
    THEME_NAME,
)
from qbit_ops.tui.widgets.details import DetailsPanel
from qbit_ops.tui.widgets.overview import OverviewPanel, WorkspaceTabs
from qbit_ops.tui.widgets.status_bar import (
    CommandBar,
    ConnectionBanner,
    FilterSummary,
    FooterTotal,
    GlobalRateDisplay,
    LastActionBar,
)

# Distinguishes worker messages in on_worker_state_changed, which Textual
# delivers through a single handler regardless of group.
REFRESH_WORKER_GROUP = "qbit-refresh"
DETAIL_WORKER_GROUP = "qbit-detail"
MUTATION_WORKER_GROUP = "qbit-mutation"
SETUP_WORKER_GROUP = "qbit-setup"
SAMPLE_WORKER_GROUP = "qbit-sample"
INSTANCE_LISTS_WORKER_GROUP = "qbit-instance-lists"
AIM_WORKER_GROUP = "qbit-aim"
PREFERENCES_WORKER_GROUP = "qbit-preferences"

# Trailing debounce for search-as-you-type: `set_search` costs ~120 ms
# at 5,000 torrents on the UI thread (see `scripts/profile_tui_table.py`),
# long enough to stall the keystroke just typed. 150 ms coalesces a
# typed word into one recompute instead of one per character.
SEARCH_DEBOUNCE_SECONDS = 0.15


class MainScreen(Screen[None]):
    """The app's single primary screen.

    Exists only so `on_resize` fires reliably: Textual dispatches a
    real terminal resize's `on_resize` to the Screen, not the App.
    """

    def on_resize(self, event: events.Resize) -> None:
        self._apply_width(event.size.width)

    def _apply_width(self, width: int) -> None:
        is_narrow = width < NARROW_WIDTH_THRESHOLD
        self.set_class(is_narrow, "narrow")

        assert isinstance(self.app, QbitOpsTuiApp)
        self.app._render_table()


_ADDRESS_PART_DROPPED_NOTE = (
    "Part of the address is not shown and is not kept. "
    "Put it back in the address if you need it."
)
_ADDRESS_NOT_SHOWN_NOTE = "The address cannot be shown: type it again."
_FOLDER_HOST_NOTE = "This host comes from the .env in the current folder."


def _host_is_from_folder() -> bool:
    """Whether the configured host was read in the current folder's `.env`."""
    # An exported host wins over the file that supplied the other values.
    if HOST_VARIABLE in os.environ:
        return False
    source = describe_connection_config_source()
    try:
        folder = Path.cwd()
    except OSError:  # deleted under the running app
        return False
    return source is not None and folder / source == folder / PROJECT_ENV_FILE


class QbitOpsTuiApp(SafeTraceApp):
    """The Overview-first operator dashboard."""

    # No qbit-ops commands live in the command palette yet.
    ENABLE_COMMAND_PALETTE = False

    # Every rule lives in one external sheet, shipped inside the wheel
    # (see `tests/test_distribution.py`); `QbitModal` leaves each
    # surface only what is its own.
    CSS_PATH = "qbit_ops.tcss"

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        # Never shown in the footer: the top workspace-tabs strip is
        # the sole visible way to advertise switching pages (see
        # `WorkspaceTabs`) -- these keys work all the same.
        Binding("1", "show_overview", "Overview", show=False),
        Binding("g", "show_overview", "Overview", show=False),
        Binding("2", "show_torrents", "Torrents", show=False),
        Binding("t", "show_torrents", "Torrents", show=False),
        # Non-priority on purpose: a focused `Input` handles `left`/
        # `right` first and keeps them, so typing a search term still
        # moves the caret instead of changing page.
        Binding("left", "show_overview", "Overview", show=False),
        Binding("right", "show_torrents", "Torrents", show=False),
        # `j`/`k` keep working; the help modal lists `j/k, ↑/↓` together.
        #
        # The token hangs off `j`, not `down`, and that is load-bearing:
        # a focused `DataTable` binds `up`/`down` itself, so the screen's
        # own arrow bindings are shadowed out of `active_bindings` and
        # the command bar would render nothing at all.
        Binding("j", "cursor_down", "Navigate", key_display="↑/↓"),
        Binding("k", "cursor_up", "Navigate", show=False),
        Binding("down", "cursor_down", "Navigate", show=False),
        Binding("up", "cursor_up", "Navigate", show=False),
        # `,` needs no Shift on QWERTY, AZERTY or QWERTZ, where `/`
        # often does. Not priority: an `Input` types it.
        Binding("slash", "focus_search", "Search", key_display="/|,"),
        Binding("comma", "focus_search", "Search", show=False),
        Binding("f", "open_filters", "Filters"),
        Binding("s", "open_sort", "Sort"),
        # priority=True: DataTable's own `enter` binding (select_cursor)
        # would otherwise win while the table has focus.
        Binding("enter", "activate", "Open", show=False, priority=True),
        # Focused-torrent actions: reachable by key and via Help/the
        # Details modal, but not in the global footer (kept to primary
        # workspace actions -- see `check_action`/Footer rendering).
        Binding("c", "copy_hash", "Copy", show=False),
        Binding("e", "explain", "Explain", show=False),
        Binding("r", "refresh_details", "Refresh", show=False),
        # Explicit multi-selection, distinct from focus: only an
        # explicit Space press toggles it, never mere highlighting.
        Binding("space", "toggle_selection", "Select"),
        # Announced in the command bar, and safe to announce: `Input`
        # claims `ctrl+a` for "start of line", but `CommandBar` renders
        # search tokens instead of bindings whenever `#search-input`
        # holds focus -- so this is only ever shown where it acts.
        Binding("ctrl+a", "select_all_visible", "Select visible"),
        Binding("ctrl+d", "deselect_all", "Deselect all", show=False),
        # `ctrl+r` is free at this level: it only ever resolves through
        # `check_action` outside a modal, and `FiltersScreen`'s own
        # `ctrl+r` ("Clear", the draft) lives on a different screen in
        # the binding chain -- the two never compete for the same
        # keypress. "R" already means refresh (one torrent); the
        # modifier marks this as the broader, view-wide gesture.
        Binding("ctrl+r", "reset_view", "Reset"),
        Binding("a", "open_actions", "Actions"),
        # `ctrl+o`: unused anywhere else in this app, absent from
        # `Input.BINDINGS` (so it still fires while `#search-input`
        # holds focus, unlike a bare letter), not a common terminal
        # multiplexer prefix, and typable on a stock Apple keyboard with
        # no `fn` and no `alt` (excluded -- window managers intercept
        # it, see `modals/filters.py`).
        Binding("ctrl+o", "reconfigure", "Reconfigure"),
        # No space in these displays: the command bar wraps at one.
        Binding("question_mark", "toggle_help", "Help", key_display="?|F1"),
        # priority=True: `f1` also opens the help from a text field and
        # over a modal, where the bindings above do not reach.
        Binding("f1", "toggle_help", "Help", show=False, priority=True),
        # priority=True so escape always wins over whatever has focus.
        Binding("escape", "dismiss_overlay", "Back", show=False, priority=True),
    ]

    def __init__(
        self,
        *,
        client_factory: Any = create_qbit_client,
        host: str | None = None,
        refresh_interval: float = DEFAULT_REFRESH_INTERVAL_SECONDS,
        needs_setup: bool = False,
        small_caps_titles: bool = False,
        platform: str = sys.platform,
        system_clipboard_copy: Callable[[str], bool] | None = None,
        before_setup: Callable[[], None] = lambda: None,
    ) -> None:
        super().__init__()
        self.controller = TuiController(
            client_factory=client_factory, host=host
        )
        self.refresh_interval = refresh_interval
        self.needs_setup = needs_setup
        # Called before the form reads or writes a connection.
        self._before_setup = before_setup
        # Off by default: window titles are ordinary capitals, which
        # need no glyph a terminal font might not have.
        # The Unicode small capitals stay available for whoever has a
        # font that covers all three of their blocks.
        self.small_caps_titles = small_caps_titles
        # Captured once, here -- never read as `sys.platform` inside
        # `get_key_display` itself, which would make the OS branch
        # untestable without a real `sys.platform` to run on.
        self._is_macos = platform == "darwin"
        # Injected so tests never touch a real clipboard; the
        # default decides from platform/SSH/available commands
        # and reports whether the copy was confirmed (issue #106).
        self._system_clipboard_copy = system_clipboard_copy or partial(
            copy_to_system_clipboard, platform=platform
        )
        self._hash_by_row: dict[int, str] = {}
        self._rebuilding_table = False
        # Incremental-update bookkeeping for `_render_table` -- see its
        # docstring. `_last_table_signature` also folds in the active
        # sort, since a sort-only change still needs a fresh header
        # arrow even when the column set/widths themselves haven't
        # changed (`_column_header` renders it into the header text).
        self._last_table_signature: tuple[Any, ...] | None = None
        self._last_row_order: list[str] = []
        self._last_row_values: dict[str, dict[str, Any]] = {}
        self._last_row_sources: dict[str, tuple[Any, ...]] = {}
        self._refresh_worker: Worker[Any] | None = None
        self._last_detail_worker: Worker[Any] | None = None
        self._pending_explain_request_id: int | None = None
        self._explain_screen: ExplainScreen | None = None
        self._mutation_worker: Worker[Any] | None = None
        self._preview_screen: PreviewScreen | None = None
        self._active_mutation_plan: BulkTorrentActionPlan | None = None
        self._last_operation_id = 0
        # The client that listed the rows the open selection was made on.
        self._selection_identity = 0
        self._last_mutation_result: MutationUiResult | None = None
        self._setup_worker: Worker[Any] | None = None
        self._sample_worker: Worker[Any] | None = None
        self._sample_tick: int | None = None
        self._instance_lists_requested = False
        """One-shot latch: `collect_instance_lists` runs once per
        connection, right after its first successful refresh, and again
        after a mutation that can widen it (see `_on_mutation_worker_
        state_changed`) -- never on the periodic refresh timer."""
        self._login_form_offered = False
        """One-shot latch: the connection form opens by itself once per
        refusal, never again until a refresh succeeds -- after that the
        banner names `ctrl+o` and the operator decides."""
        self._sample_timer: Timer | None = None
        self._refresh_timer: Timer | None = None
        self._search_debounce_timer: Timer | None = None
        self._pending_search_text: str = ""
        # Nothing may reach qBittorrent before the first-run form is
        # answered, and `_render_workspace_visibility()` runs before it.
        # Sampling therefore stays shut until `_begin_refreshing()` has
        # opened it, rather than relying on call order.
        self._refreshing_started = False
        self._setup_config: QbitConfig | None = None

    def get_default_screen(self) -> Screen[None]:
        return MainScreen(id="_default")

    def compose(self) -> ComposeResult:
        with Horizontal(id="top-bar"):
            yield WorkspaceTabs(id="workspace-tabs")
            yield GlobalRateDisplay(id="global-rate")
        yield ConnectionBanner(id="banner")
        yield OverviewPanel(
            id="overview-workspace", small_caps=self.small_caps_titles
        )
        with Vertical(id="torrents-workspace"):
            yield FilterSummary(id="filter-summary")
            yield DataTable(id="torrents", cursor_type="row")
            yield LastActionBar(id="last-action")
        with Horizontal(id="footer-row"):
            yield CommandBar(id="command-bar")
            yield FooterTotal(id="footer-total")

    def get_css_variables(self) -> dict[str, str]:
        # The brand gradient has two ends and a `Theme` has one
        # `primary` slot, so the ends reach the stylesheet here.
        return {**super().get_css_variables(), **BRAND_CSS_VARIABLES}

    def get_key_display(self, binding: Binding) -> str:
        """The one override point: every rendered key
        (`QbitModal.key_hints`, `CommandBar`) already calls
        `self.app.get_key_display(binding)`, so overriding it here is
        enough to make both OS-aware without a second render path. See
        `resolve_key_display`'s docstring for why `^R` reads as macOS
        but nowhere else."""
        return resolve_key_display(binding, is_macos=self._is_macos)

    def exit(
        self,
        result: None = None,
        return_code: int = 0,
        message: RenderableType | None = None,
    ) -> None:
        # The thread waiting for a password command would hold the exit back.
        stop_password_commands()
        super().exit(result, return_code, message)

    def on_mount(self) -> None:
        # Registered before anything paints: `$primary` must already be
        # the brand orange the first time a rule resolves it.
        self.register_theme(QBIT_OPS_THEME)
        self.theme = THEME_NAME
        self.screen.border_title = f"qbit-ops v{__version__}"
        self.query_one("#torrents", DataTable).border_subtitle = TABLE_NAV_HINT
        # Render the initial empty state so the screen isn't blank
        # while the first refresh worker is still in flight.
        self._render_workspace_visibility()
        self._render_all()
        self.refresh_bindings()
        if self.needs_setup:
            # Nothing may reach qBittorrent before the form is answered:
            # the periodic refresh only starts once a file is written.
            self._open_setup_form()
            return
        self._begin_refreshing()

    def _begin_refreshing(self) -> None:
        """Start the periodic-refresh timer and the sampler, once.

        Also the re-entry point for `_complete_setup` after a
        reconfigure of an already-running TUI: both timers are already
        alive then, so `set_interval` must not run a second time --
        each call would register one more, permanently doubling (then
        tripling, ...) the refresh cadence. Only an immediate tick is
        forced, against whatever instance `TuiController.reset_
        connection` just pointed at; the sampler needs none, its own
        next tick being at most a second away.
        """
        if self._refreshing_started:
            self._start_periodic_refresh()
            return
        self._refreshing_started = True
        self._refresh_timer = self.set_interval(
            self.refresh_interval, self._start_periodic_refresh
        )
        self._start_periodic_refresh()
        self._start_sampling()

    # -- the graph's own clock ----------------------------------------
    #
    # A second timer, deliberately not `refresh_interval`: the graph
    # window is wall-clock time, so its axis label must stay true
    # regardless of `--interval`. It does not pause off the Overview
    # page: the `transfer_info()` call it would save costs 214 bytes
    # against the demo instance and, unlike a library read, does not grow
    # with the library: not worth a hole in the graph on every return to
    # Overview. It samples for the life of the session.

    def _start_sampling(self) -> None:
        if self._sample_timer is not None:
            return
        self._sample_timer = self.set_interval(
            GRAPH_SAMPLE_INTERVAL_SECONDS, self._start_rate_sample
        )
        self._start_rate_sample()

    def _start_rate_sample(self) -> None:
        """Start one rate sample, unless one is still in flight.

        Coalesces rather than queues, exactly like the periodic refresh:
        an instance slower than a second must not accumulate a backlog
        of workers. This timer never stops, so it can still be
        due the moment the app starts shutting down -- `is_running`
        guards it exactly like `_on_refresh_worker_state_changed` guards
        a late result, so this tick never touches a widget that may
        already be torn down.
        """
        if not self.is_running:
            return
        if not connection_policy(self.controller.state.connection).logs_in:
            return

        # The column is opened first, on the clock, whatever happens
        # next: a second that passed is a second the trace has to
        # account for, even if nothing is asked of qBittorrent for it.
        tick = self.controller.open_rate_slot()
        self._render_overview()
        if self._testing_connection() or (
            self._sample_worker is not None and self._sample_worker.is_running
        ):
            # An instance slower than a second, or the form is trying a
            # connection: this tick asks nothing and its slot stays
            # unmeasured, which is the truth.
            return
        self._sample_tick = tick
        generation = self.controller.connection_generation
        self._sample_worker = self.run_worker(
            # A sample opens no session: logging in is the refresh's.
            lambda: (
                generation,
                self.controller.collect_transfer_rates(
                    self.controller.has_client
                ),
            ),
            group=SAMPLE_WORKER_GROUP,
            thread=True,
            exit_on_error=False,
        )

    def _on_sample_worker_state_changed(
        self, event: Worker.StateChanged
    ) -> None:
        if event.state is not WorkerState.SUCCESS:
            # A failed sample is not an incident: the periodic refresh
            # owns connection state, and this second simply goes
            # unmeasured like any other second nobody watched.
            return
        if not self.is_running:
            # A late result must never mutate state or touch a widget
            # that may already be torn down.
            return
        if self._sample_tick is None:
            return
        assert event.worker.result is not None
        generation, rates = event.worker.result
        if rates is None or generation != self.controller.connection_generation:
            # Nothing was asked, or asked of the configuration just left.
            return
        self.controller.settle_rate_sample(self._sample_tick, rates)
        self._sample_tick = None
        self._render_overview()

    # -- refresh -----------------------------------------------------

    def _start_periodic_refresh(self) -> None:
        """Start one periodic refresh tick, unless one is already running.

        Coalesces rather than queues: a tick that fires while the
        previous refresh (or a mutation) is still in flight is skipped,
        not deferred -- `action_apply_plan` triggers a refresh
        explicitly right after a mutation completes instead. None runs
        while the form is trying a connection.
        """
        if self._testing_connection():
            return
        if (
            self._refresh_worker is not None
            and not self._refresh_worker.is_finished
        ):
            return
        if (
            self._mutation_worker is not None
            and not self._mutation_worker.is_finished
        ):
            return

        policy = connection_policy(self.controller.state.connection)
        if not (policy.logs_in or self.controller.login_owed):
            return

        generation = self.controller.connection_generation
        self._refresh_worker = self.run_worker(
            lambda: self._refresh_worker_body(generation),
            group=REFRESH_WORKER_GROUP,
            thread=True,
            exit_on_error=False,
        )

    def _refresh_worker_body(
        self, generation: int
    ) -> tuple[int, TuiRefreshResult | None, Exception | None]:
        """Run on a background thread: blocking I/O only, never raises.

        The outcome travels back as a tagged `(generation, result, error)`
        tuple rather than relying on Textual's `WorkerState.ERROR`/
        `exit_on_error` machinery.
        """
        try:
            return (generation, self.controller.collect_refresh(), None)
        except Exception as error:
            return (generation, None, error)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker.group == REFRESH_WORKER_GROUP:
            self._on_refresh_worker_state_changed(event)
        elif event.worker.group == DETAIL_WORKER_GROUP:
            self._on_detail_worker_state_changed(event)
        elif event.worker.group == MUTATION_WORKER_GROUP:
            self._on_mutation_worker_state_changed(event)
        elif event.worker.group == SAMPLE_WORKER_GROUP:
            self._on_sample_worker_state_changed(event)
        elif event.worker.group == SETUP_WORKER_GROUP:
            self._on_setup_worker_state_changed(event)
        elif event.worker.group == INSTANCE_LISTS_WORKER_GROUP:
            self._on_instance_lists_worker_state_changed(event)
        elif event.worker.group == AIM_WORKER_GROUP:
            self._on_aim_worker_state_changed(event)
        elif event.worker.group == PREFERENCES_WORKER_GROUP:
            self._on_preferences_worker_state_changed(event)

    def _on_refresh_worker_state_changed(
        self, event: Worker.StateChanged
    ) -> None:
        if event.state is not WorkerState.SUCCESS:
            return
        if not self.is_running:
            # A late result must never mutate state or touch a widget
            # that may already be torn down.
            return

        assert event.worker.result is not None
        generation, result, error = event.worker.result
        if self.controller.state.connection is ConnectionState.HALTED:
            return
        if generation != self.controller.connection_generation:
            # Asked of the configuration just left: dropped, and the new
            # one is read now rather than an interval from now.
            if event.worker is self._refresh_worker:
                self._refresh_worker = None
                self._start_periodic_refresh()
            return
        # finally ensures preview freshness fails closed even on an
        # unclassifiable exception, not just a recognized failure.
        try:
            if error is not None:
                try:
                    self.controller.apply_refresh_failure(error)
                except Exception as internal_error:
                    self._show_fatal(internal_error)
                    return
            else:
                assert result is not None
                previous = self.controller.listed_client_identity
                self.controller.apply_refresh_success(result)
                if previous != self.controller.listed_client_identity:
                    # Another connection, which may reach another instance
                    # under the same label: the lists held may not be its own.
                    self.controller.apply_instance_lists_success((), ())
                    self._instance_lists_requested = False
                self._login_form_offered = False
                if not self._instance_lists_requested:
                    self._instance_lists_requested = True
                    self._start_instance_lists_refresh()
            self._render_all()
            if error is not None:
                self._offer_login_form()
        finally:
            self._refresh_preview_freshness(refresh_failed=error is not None)

    def _offer_login_form(self) -> None:
        """Open the connection form once after a refused login.

        Nothing retries a refusal (`TuiController` keeps it), so the
        operator is the only way out. A modal already open is never
        replaced: the banner names `ctrl+o` for later."""
        if (
            self.controller.state.connection is not ConnectionState.AUTH_FAILED
            or self._login_form_offered
        ):
            return
        self._login_form_offered = True
        if len(self.screen_stack) > 1:
            return
        self._open_setup_form()

    def _start_instance_lists_refresh(self) -> None:
        """Dispatch one `collect_instance_lists()` -- see
        `_instance_lists_requested`'s docstring for when this runs."""
        generation = self.controller.connection_generation

        def collect() -> tuple[int, tuple[str, ...], tuple[str, ...]]:
            return (generation, *self.controller.collect_instance_lists())

        self.run_worker(
            collect,
            group=INSTANCE_LISTS_WORKER_GROUP,
            thread=True,
            exit_on_error=False,
        )

    def _on_instance_lists_worker_state_changed(
        self, event: Worker.StateChanged
    ) -> None:
        if event.state is not WorkerState.SUCCESS:
            # Best-effort: a failed read leaves categories_available/
            # tags_available exactly as they were (empty at startup) --
            # never fatal, never retried on a timer.
            return
        if not self.is_running:
            return
        assert event.worker.result is not None
        generation, categories, tags = event.worker.result
        if generation == self.controller.connection_generation:
            self.controller.apply_instance_lists_success(categories, tags)

    def _show_fatal(self, error: Exception) -> None:
        self.controller.mark_halted(
            AppError(
                category=ErrorCategory.INTERNAL,
                code="internal_error",
                message=f"{type(error).__name__}: "
                f"{sanitize_tracker_text(failure_text(error))}",
            )
        )
        for timer in (self._refresh_timer, self._sample_timer):
            if timer is not None:
                timer.stop()
        self._refresh_preview_freshness()
        self.refresh_bindings()
        self._render_banner()
        self._render_overview()

    # -- rendering -----------------------------------------------------

    def _render_all(self) -> None:
        self._render_workspace_tabs()
        self._render_global_rate()
        self._render_banner()
        self._render_overview()
        self._render_filter_summary()
        self._render_last_action()
        self._render_table()
        self._render_details_panels()

    def _render_workspace_tabs(self) -> None:
        self.query_one("#workspace-tabs", WorkspaceTabs).render_state(
            self.controller.state.workspace
        )

    def _render_global_rate(self) -> None:
        self.query_one("#global-rate", GlobalRateDisplay).render_state(
            self.controller.state.status
        )

    def _render_overview(self) -> None:
        self.query_one("#overview-workspace", OverviewPanel).render_state(
            self.controller.state
        )

    def _render_banner(self) -> None:
        banner = self.query_one("#banner", ConnectionBanner)
        state = self.controller.state
        detail = shown(state.last_error.message) if state.last_error else ""
        message = connection_policy(state.connection, detail).banner
        if message is None:
            banner.remove_class("visible")
            return
        banner.update(message)
        banner.add_class("visible")

    def _render_filter_summary(self) -> None:
        """One line: active criteria and sort on the left, the count
        flushed right -- a row saved, and a right edge that lines up."""
        summary = self.query_one("#filter-summary", FilterSummary)
        state = self.controller.state
        visible = state.visible
        total = state.total_torrents or 0
        shown = len(visible.matched) if visible is not None else 0

        counts = f"{shown:,} shown / {total:,}"
        if state.selected_hashes:
            counts += f" · {len(state.selected_hashes):,} selected"

        criteria = []
        description = describe_torrent_filter(state.filters)
        if description != "none":
            criteria.append(description)
        if state.search:
            criteria.append(f"search: {state.search}")

        criteria_text = " · ".join(criteria) if criteria else "No filters"
        sort_label = sort_order_label(state.sort)
        summary.render_state(
            criteria=f"{criteria_text} · Sorted by {sort_label}",
            counts=counts,
        )

        self.query_one("#torrents", DataTable).border_title = (
            _format_torrents_title(
                shown, len(state.selected_hashes), sort_label
            )
        )
        self._refresh_search_command_bar_if_active()

    def _render_last_action(self) -> None:
        bar = self.query_one("#last-action", LastActionBar)
        outcome = self._last_mutation_result
        if outcome is None:
            bar.remove_class("visible")
            return
        bar.update(_format_last_action_line(outcome))
        bar.add_class("visible")

    def _render_table(self) -> None:
        """Apply `state.visible` to the `#torrents` `DataTable`.

        Formatting (`_last_row_sources`), column rebuild
        (`_last_table_signature`), row rebuild (visible-hash order), and
        per-cell diff (`_last_row_values`) are each gated
        independently, so a resize or a search keystroke only pays for
        what actually changed -- an unwatched torrent is never
        reformatted, and an unchanged cell is never re-written.
        Re-measure with `scripts/profile_tui_table.py`.
        """
        table = self.query_one("#torrents", DataTable)
        state = self.controller.state
        visible = state.visible
        columns = _columns_for_width(self.size.width)
        # Progress renders a bar+percentage once there's room for it,
        # a bare percentage below the narrow threshold -- same
        # threshold `_columns_for_width` already uses to decide
        # whether Rate fits.
        bar_progress = self.size.width >= NARROW_WIDTH_THRESHOLD
        # `Name` gets whatever width remains once every other visible
        # column's own rendered width (declared width + DataTable's
        # padding) is accounted for -- never auto-sized to its content,
        # or a long release name would force horizontal scrolling.
        name_width = _name_column_width(
            self.size.width,
            tuple(c for c in columns if c != "Name"),
            bar=bar_progress,
        )
        previously_focused = state.focused_hash

        table_signature = (columns, name_width, bar_progress, state.sort)
        columns_rebuilt = table_signature != self._last_table_signature
        # Shared across every row this render -- folded into each row's
        # own source tuple below, so a bar/width/search change alone
        # (without the row's own data changing) still forces a
        # reformat of that row's `Name`/`Progress` cell.
        shared_context = (bar_progress, name_width, state.search)

        new_order = [] if visible is None else [t.hash for t in visible.matched]
        new_values: dict[str, dict[str, Any]] = {}
        new_sources: dict[str, tuple[Any, ...]] = {}
        changed_hashes: set[str] = set()
        if visible is not None:
            for torrent in visible.matched:
                focused = torrent.hash == previously_focused
                selected = torrent.hash in state.selected_hashes
                source = (
                    torrent.name,
                    torrent.state,
                    torrent.progress,
                    torrent.download_rate,
                    torrent.upload_rate,
                    torrent.ratio,
                    torrent.category,
                    focused,
                    selected,
                    shared_context,
                )
                new_sources[torrent.hash] = source
                if source == self._last_row_sources.get(torrent.hash):
                    new_values[torrent.hash] = self._last_row_values[
                        torrent.hash
                    ]
                    continue
                new_values[torrent.hash] = _torrent_row_values(
                    torrent,
                    focused=focused,
                    selected=selected,
                    bar=bar_progress,
                    name_width=name_width,
                    search=state.search,
                )
                changed_hashes.add(torrent.hash)

        rows_reusable = (
            not columns_rebuilt and new_order == self._last_row_order
        )

        self._rebuilding_table = True
        try:
            if columns_rebuilt:
                table.clear(columns=True)
                for name in columns:
                    width = (
                        name_width
                        if name == "Name"
                        else (
                            _progress_column_width(bar=bar_progress)
                            if name == "Progress"
                            else _COLUMN_WIDTHS.get(name)
                        )
                    )
                    table.add_column(
                        _column_header(name, state.sort, width=width),
                        width=width,
                        key=name,
                    )
                self._last_table_signature = table_signature
                self._add_all_rows(table, columns, new_order, new_values)
            elif rows_reusable:
                self._diff_rows(table, columns, changed_hashes, new_values)
            else:
                table.clear()
                self._add_all_rows(table, columns, new_order, new_values)

            if not rows_reusable and previously_focused is not None:
                for row_index, torrent_hash in enumerate(new_order):
                    if torrent_hash == previously_focused:
                        table.move_cursor(row=row_index)
                        break
        finally:
            self._rebuilding_table = False

        self._hash_by_row = dict(enumerate(new_order))
        self._last_row_order = new_order
        self._last_row_values = new_values
        self._last_row_sources = new_sources

    def _add_all_rows(
        self,
        table: DataTable[Any],
        columns: tuple[str, ...],
        order: list[str],
        values_by_hash: dict[str, dict[str, Any]],
    ) -> None:
        for torrent_hash in order:
            values = values_by_hash[torrent_hash]
            table.add_row(*(values[name] for name in columns), key=torrent_hash)

    def _diff_rows(
        self,
        table: DataTable[Any],
        columns: tuple[str, ...],
        changed_hashes: set[str],
        new_values: dict[str, dict[str, Any]],
    ) -> None:
        """Update only the cells of rows whose source data actually
        changed, and only the cells whose formatted value differs.

        Relies on `_last_row_sources`/`_last_row_values` accurately
        describing what is currently painted -- `_refresh_indicator_cell`
        drops both caches for a hash it writes to directly, so this
        never compares against a baseline that predates that write.
        """
        for torrent_hash in changed_hashes:
            values = new_values[torrent_hash]
            old_values = self._last_row_values.get(torrent_hash)
            for name in columns:
                value = values[name]
                if old_values is not None and old_values.get(name) == value:
                    continue
                try:
                    table.update_cell(
                        torrent_hash, name, value, update_width=False
                    )
                except (CellDoesNotExist, ColumnDoesNotExist, RowDoesNotExist):
                    pass

    def _refresh_indicator_cell(self, torrent_hash: str | None) -> None:
        """Update one row's focus/selection glyphs in place.

        Cheaper than a full `_render_table()` rebuild for a cursor move
        or selection toggle. A no-op if the row isn't currently in the
        table (e.g. focus cleared, or filtered out).

        Drops `torrent_hash` from `_last_row_sources`/`_last_row_values`
        after writing: those caches describe the *last full render*, and
        this write happens outside one. Left alone, a later
        `_render_table()` could diff against a source snapshot that
        predates this write, find no difference (the state can cycle
        back to what that snapshot already says, e.g. select then
        reset), and skip re-issuing the cell -- leaving this glyph on
        screen until something else touches the row directly again.
        """
        if torrent_hash is None:
            return
        table = self.query_one("#torrents", DataTable)
        state = self.controller.state
        cell = _indicator_cell(
            focused=state.focused_hash == torrent_hash,
            selected=torrent_hash in state.selected_hashes,
        )
        try:
            table.update_cell(torrent_hash, "Sel", cell, update_width=False)
        except (CellDoesNotExist, ColumnDoesNotExist, RowDoesNotExist):
            return
        self._last_row_sources.pop(torrent_hash, None)
        self._last_row_values.pop(torrent_hash, None)

    def _render_details_panels(self) -> None:
        # `self.query()` only ever searches `App.default_screen`: the
        # Details modal's `DetailsPanel` is on a screen of the stack, not
        # always the top one, since the help opens over it. A no-op when
        # no modal is open.
        state = self.controller.state
        for screen in self.screen_stack:
            for panel in screen.query(DetailsPanel):
                panel.render_state(state, app_width=self.size.width)

    # -- context-aware footer ---------------------------------------------

    def check_action(
        self, action: str, parameters: tuple[object, ...]
    ) -> bool | None:
        """Hide (and disable) footer/help-panel actions not meaningful
        in the current context; also gates whether a key press fires.
        """
        if isinstance(self.screen, AimingScreen):
            # Nothing opens over a preview being aimed: wait or give up.
            return action in ("quit", "dismiss_overlay")
        if action in ("cursor_up", "cursor_down"):
            # Unchanged inside a modal, where the dialog scrolls. On
            # the main screen `action_cursor_*` already no-ops outside
            # Torrents -- gating it here only stops the command bar
            # advertising a move there is nothing to move through.
            if len(self.screen_stack) > 1:
                return True
            return self.controller.state.workspace is Workspace.TORRENTS
        if action in (
            "quit",
            "toggle_help",
            "activate",
            "dismiss_overlay",
            # Textual's Screen base binds Tab/Shift+Tab to
            # app.focus_next/focus_previous -- must stay allowed even
            # while a modal is open, or in-modal Tab navigation breaks.
            "focus_next",
            "focus_previous",
        ):
            return True
        if len(self.screen_stack) > 1:
            return False
        state = self.controller.state
        if action == "reconfigure":
            # Nothing restarts a halted TUI but a restart of the process.
            return state.connection is not ConnectionState.HALTED
        if action == "show_overview":
            return state.workspace is Workspace.TORRENTS
        if action == "show_torrents":
            return state.workspace is Workspace.OVERVIEW
        if action in ("focus_search", "open_filters", "open_sort"):
            return state.workspace is Workspace.TORRENTS
        if action in ("copy_hash", "explain", "refresh_details"):
            return (
                state.workspace is Workspace.TORRENTS
                and state.focused_hash is not None
            )
        if action == "toggle_selection":
            return state.workspace is Workspace.TORRENTS
        if action == "select_all_visible":
            return state.workspace is Workspace.TORRENTS and bool(
                state.visible and state.visible.matched
            )
        if action in ("deselect_all", "open_actions"):
            return state.workspace is Workspace.TORRENTS and bool(
                state.selected_hashes
            )
        if action == "reset_view":
            return state.workspace is Workspace.TORRENTS and (
                state.filters != TorrentFilter()
                or state.sort != SortOrder()
                or bool(state.selected_hashes)
            )
        return True

    # -- workspace navigation --------------------------------------------

    def action_show_overview(self) -> None:
        self._switch_workspace(Workspace.OVERVIEW)

    def action_show_torrents(self) -> None:
        self._switch_workspace(Workspace.TORRENTS)

    def _switch_workspace(self, workspace: Workspace) -> None:
        """Switch the active workspace; a no-op while a modal is open."""
        if len(self.screen_stack) > 1:
            return
        if self.controller.state.workspace is workspace:
            if workspace is Workspace.TORRENTS:
                self.query_one("#torrents", DataTable).focus()
            return

        self.controller.set_workspace(workspace)
        self._render_workspace_visibility()
        self._render_workspace_tabs()
        if workspace is Workspace.TORRENTS:
            self.query_one("#torrents", DataTable).focus()
        else:
            # `#search-input` lives in the always-mounted `#footer-row`,
            # not inside `#torrents-workspace` -- it does not disappear
            # on its own when that workspace is hidden, and would
            # otherwise keep eating keystrokes meant for Overview
            # navigation.
            search_inputs = self.query("#search-input")
            if search_inputs:
                self._flush_pending_search()
                search_inputs.first().remove()
                self._push_search_state(None)
            self.screen.set_focus(None)
        self.refresh_bindings()

    def _render_workspace_visibility(self) -> None:
        workspace = self.controller.state.workspace
        self.query_one("#overview-workspace", OverviewPanel).display = (
            workspace is Workspace.OVERVIEW
        )
        self.query_one("#torrents-workspace", Vertical).display = (
            workspace is Workspace.TORRENTS
        )

    def _in_torrents_workspace(self) -> bool:
        return self.controller.state.workspace is Workspace.TORRENTS

    # -- interaction -----------------------------------------------------

    def on_data_table_row_highlighted(
        self, event: DataTable.RowHighlighted
    ) -> None:
        # Textual can post row_key=None/cursor_row=-1 for an empty or
        # transitioning table. Suppressed entirely while _render_table
        # is rebuilding; only the post-rebuild cursor restoration
        # should reach the controller.
        if self._rebuilding_table:
            return

        if event.row_key is None or event.cursor_row < 0:
            self._clear_focus_and_render()
            return

        torrent_hash = event.row_key.value
        if torrent_hash is None:
            self._clear_focus_and_render()
            return

        self._focus_torrent(str(torrent_hash))

    def _clear_focus_and_render(self) -> None:
        previous_hash = self.controller.state.focused_hash
        self.controller.clear_focus()
        self._render_details_panels()
        self._refresh_indicator_cell(previous_hash)
        self.refresh_bindings()

    def _focus_torrent(self, torrent_hash: str) -> None:
        """Focus a torrent -- zero qBittorrent calls.

        `begin_focus_change` bumps the detail-request generation
        (invalidating any in-flight fetch for the previous torrent) and
        clears the cached tracker details; the fetch itself is
        dispatched only when the Details modal opens or is refreshed --
        see `DetailsScreen.on_mount`/`action_refresh_details`.
        """
        previous_hash = self.controller.state.focused_hash
        self.controller.begin_focus_change(torrent_hash)
        self._render_details_panels()
        self._refresh_indicator_cell(previous_hash)
        self._refresh_indicator_cell(torrent_hash)
        self.refresh_bindings()

    def _start_detail_fetch(
        self, torrent_hash: str, request_id: int
    ) -> Worker[Any]:
        """Dispatch one focused-detail fetch on a background thread.

        Multiple detail workers may be in flight at once -- an older
        one is left to finish rather than cancelled. `TuiController`
        discards any result whose `request_id` no longer matches its
        current `_detail_request_id`, so rapid focus A -> B -> C only
        ever applies C's result.
        """
        worker = self.run_worker(
            lambda: self._detail_worker_body(torrent_hash, request_id),
            group=DETAIL_WORKER_GROUP,
            thread=True,
            exit_on_error=False,
        )
        self._last_detail_worker = worker
        return worker

    def _start_preferences_fetch(self, torrent_hash: str) -> None:
        """Read the queue limits once, to explain a queued torrent."""
        raw_torrent = self.controller.raw_torrent_by_hash(torrent_hash)
        self.run_worker(
            lambda: (
                torrent_hash,
                self.controller.collect_queue_preferences(raw_torrent),
            ),
            group=PREFERENCES_WORKER_GROUP,
            thread=True,
            exit_on_error=False,
        )

    def _on_preferences_worker_state_changed(
        self, event: Worker.StateChanged
    ) -> None:
        if event.state is not WorkerState.SUCCESS or not self.is_running:
            return

        assert event.worker.result is not None
        torrent_hash, preferences = event.worker.result
        self.controller.state.queue_preferences = preferences

        # A report not built yet will read them when its details arrive.
        screen = self._explain_screen
        if screen is None or screen not in self.screen_stack:
            return
        if screen.report is None:
            return
        if self.controller.state.focused_hash != torrent_hash:
            return
        report = self.controller.build_explanation()
        if report is None:
            return
        screen.report = report
        if screen.is_mounted:
            screen.refresh_content()

    def _detail_worker_body(
        self, torrent_hash: str, request_id: int
    ) -> tuple[int, str, Any, Exception | None]:
        """Run on a background thread: blocking I/O only, never raises."""
        try:
            raw_trackers = self.controller.collect_tracker_details(torrent_hash)
            return (request_id, torrent_hash, raw_trackers, None)
        except Exception as error:
            return (request_id, torrent_hash, None, error)

    def _on_detail_worker_state_changed(
        self, event: Worker.StateChanged
    ) -> None:
        if event.state is not WorkerState.SUCCESS:
            return
        if not self.is_running:
            return

        assert event.worker.result is not None
        request_id, torrent_hash, raw_trackers, error = event.worker.result
        if error is not None:
            try:
                self.controller.apply_tracker_details_failure(request_id, error)
            except Exception as internal_error:
                self._show_fatal(internal_error)
                return
        else:
            self.controller.apply_tracker_details_success(
                request_id, torrent_hash, raw_trackers
            )
        self._render_details_panels()
        self._maybe_resolve_pending_explain(request_id, torrent_hash)

    def _maybe_resolve_pending_explain(
        self, request_id: int, torrent_hash: str
    ) -> None:
        """Update a still-open Explain modal once its awaited detail
        fetch completes; a no-op for any stale or superseded result.
        """
        if self._pending_explain_request_id != request_id:
            return
        self._pending_explain_request_id = None

        if self._explain_screen is None or self._explain_screen not in (
            self.screen_stack
        ):
            return
        if self.controller.state.focused_hash != torrent_hash:
            return
        if self.controller.detail_request_id != request_id:
            return

        report = self.controller.build_explanation()
        if report is None:
            self._close_help(self._explain_screen)
            self.pop_screen()
            self.notify("Torrent no longer available.", severity="warning")
            return
        self._explain_screen.report = report
        # `push_screen` adds a screen to `screen_stack` synchronously
        # but mounts it (and composes `#explain-content`) on a later
        # tick -- a worker's completion message can be processed before
        # that tick runs. `report` is set either way; if the screen
        # isn't mounted yet, its own `on_mount` calls `refresh_content()`
        # once it is, and picks up the value just assigned above.
        if self._explain_screen.is_mounted:
            self._explain_screen.refresh_content()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "search-input":
            self._schedule_search(event.value)

    def _schedule_search(self, text: str) -> None:
        """Coalesce a burst of keystrokes into one recompute+render.

        Restarts the timer on every keystroke (trailing debounce): only
        the text still current once `SEARCH_DEBOUNCE_SECONDS` passes
        with no further keystroke is ever applied. The `Input` widget
        renders the typed character itself regardless -- only the
        expensive half (`_apply_search`) is delayed.
        """
        self._pending_search_text = text
        if self._search_debounce_timer is not None:
            self._search_debounce_timer.stop()
        self._search_debounce_timer = self.set_timer(
            SEARCH_DEBOUNCE_SECONDS, self._on_search_debounce_elapsed
        )

    def _on_search_debounce_elapsed(self) -> None:
        """The debounce's own firing, which can land mid-shutdown.

        Skipped once the app stops running, like a late worker result:
        the screen it would render into may already be torn down. An
        explicit `_flush_pending_search` call keeps its effect.
        """
        if not self.is_running:
            return
        self._flush_pending_search()

    def _flush_pending_search(self) -> None:
        """Apply the pending search now, cancelling its timer first.

        Both the debounce's own natural firing and every call site that
        must not leave a stale `state.search` behind (the search input
        being torn down) go through here -- otherwise the input could be
        re-mounted from a `state.search` its own last keystrokes never
        reached.
        """
        timer = self._search_debounce_timer
        if timer is None:
            return
        timer.stop()
        self._search_debounce_timer = None
        self._apply_search(self._pending_search_text)

    def _apply_search(self, text: str) -> None:
        """Recompute and render for one settled search text.

        Only ever reached through `_flush_pending_search` -- never
        called directly from a keystroke, see `SEARCH_DEBOUNCE_SECONDS`.

        The hidden-selection count `set_search` returns isn't surfaced
        as a notification: search reconciles on every settled search,
        and a toast per keystroke would be noise. The filter summary
        (re-rendered below) still reflects it immediately.
        """
        self.controller.set_search(text)
        self._render_filter_summary()
        self._render_table()
        self._render_details_panels()

    def _reconcile_selection_and_notify(self) -> None:
        removed = self.controller.reconcile_selection()
        self._render_table()
        self._render_filter_summary()
        if removed:
            self.notify(f"{removed} hidden selection(s) cleared.")

    async def action_focus_search(self) -> None:
        if not self._in_torrents_workspace():
            return
        await self.mount_search_input()

    async def mount_search_input(self) -> None:
        existing = self.query("#search-input")
        if existing:
            existing.first().focus()
            return
        search = Input(value=self.controller.state.search, id="search-input")
        # Mounted into `#footer-row`, alongside `CommandBar` -- not a
        # separate row above the footer. Zero-width/borderless (see the
        # stylesheet): it renders nothing itself, it only captures
        # keystrokes, while `CommandBar.set_search_state` renders the
        # visible `search: xxx`/`Total: y` tokens in its place. Awaited:
        # focusing a widget immediately after an unawaited `mount()` can
        # silently lose the focus request under real key-dispatch timing.
        await self.query_one("#footer-row", Horizontal).mount(search)
        self._push_search_state(self.controller.state.search)
        search.focus()

    def _push_search_state(self, text: str | None) -> None:
        """Push the live search text (or `None` to restore the normal
        `[/|,→Search]` token) into `CommandBar`, and the right-aligned
        `|Total: y|` token (or clear it) into `FooterTotal`."""
        command_bar = self.query_one("#command-bar", CommandBar)
        footer_total = self.query_one("#footer-total", FooterTotal)
        if text is None:
            command_bar.set_search_state(None)
            footer_total.set_total(None)
            return
        command_bar.set_search_state(text)
        state = self.controller.state
        total = state.total_torrents or 0
        footer_total.set_total(total)

    def _refresh_search_command_bar_if_active(self) -> None:
        """Keep the footer's `|Total: y|` token current across a
        refresh, without touching it while search isn't open."""
        if self.query("#search-input"):
            self._push_search_state(self.controller.state.search)

    # Input.Submitted never fires for #search-input: the App's priority
    # `enter` binding (action_activate) intercepts it first and handles
    # the search input directly instead.

    def action_open_filters(self) -> None:
        if not self._in_torrents_workspace():
            return
        self.push_screen(FiltersScreen(self.controller.state.filters))
        self.refresh_bindings()

    def action_open_sort(self) -> None:
        if not self._in_torrents_workspace():
            return
        self.push_screen(SortScreen(self.controller.state.sort))
        self.refresh_bindings()

    def apply_sort(self, order: SortOrder) -> None:
        """Apply a new local sort order picked from `SortScreen`.

        Purely local reordering (zero API calls) -- focus and
        selection are untouched by `TuiController.set_sort`, and
        `_render_table` already restores the cursor to the previously
        focused hash after any rebuild.
        """
        self.controller.set_sort(order)
        self._render_table()
        self._render_filter_summary()

    def action_cursor_down(self) -> None:
        if not self._in_torrents_workspace():
            return
        self.query_one("#torrents", DataTable).action_cursor_down()

    def action_cursor_up(self) -> None:
        if not self._in_torrents_workspace():
            return
        self.query_one("#torrents", DataTable).action_cursor_up()

    def _after_typed_keys(self, action: Callable[[], object]) -> None:
        """Run a form's `enter` once the focused field has the keys typed
        before it: the app handles that priority binding first."""
        screen = self.screen

        def run() -> None:
            # A second `enter`, or `escape`, may have left this form meanwhile.
            if self.screen is screen:
                action()

        (self.focused or screen).call_later(self.call_later, run)

    def action_activate(self) -> None:
        """Bound to `enter` with `priority=True`, so this always fires
        before a focused widget's own `enter` binding -- including
        `#search-input`'s native submit and a focused modal `Button`'s
        native click, which this dispatches manually via `Button.press()`.
        On `FiltersScreen`, `enter` commits the draft and *stays open*
        (see its class docstring). On a value-action modal (`category
        set`/`tag add`/`tag remove`/`throttle`), `enter` collects the
        argument and opens `PreviewScreen` -- there is no `Button` to
        press there either. In the connection form, `enter` in a field
        tests and saves, while a focused button is pressed as usual.
        Every other modal dispatches by active workspace instead.
        """
        if len(self.screen_stack) > 1:
            if isinstance(self.screen, FiltersScreen):
                self._after_typed_keys(self.screen.apply_draft)
                return
            if isinstance(self.screen, ValueActionScreen):
                self._after_typed_keys(self.screen.action_preview)
                return
            focused = self.focused
            if isinstance(self.screen, SetupScreen) and isinstance(
                focused, Input
            ):
                self._after_typed_keys(self.screen.submit)
                return
            if isinstance(focused, Button):
                focused.press()
            return

        if self.controller.state.workspace is Workspace.OVERVIEW:
            self._switch_workspace(Workspace.TORRENTS)
            return

        focused = self.focused
        if isinstance(focused, Input) and focused.id == "search-input":
            self.query_one("#torrents", DataTable).focus()
            return

        self.push_screen(DetailsScreen())
        self.refresh_bindings()

    def action_refresh_details(self) -> Worker[Any] | None:
        """Manually refresh the focused torrent's tracker details.

        Always allocates a new request id so this explicit request
        wins over a slower, already-in-flight automatic fetch.
        """
        if not self._in_torrents_workspace():
            return None
        torrent_hash = self.controller.state.focused_hash
        if torrent_hash is None:
            return None
        request_id = self.controller.begin_manual_detail_refresh()
        if request_id is None:
            return None
        return self._start_detail_fetch(torrent_hash, request_id)

    def action_copy_hash(self) -> None:
        """Copy the focused torrent's full canonical hash to the clipboard.

        OSC 52 (Textual's `App.copy_to_clipboard`) always runs -- over
        SSH it is the only way back to the local clipboard -- but some
        terminals (notably macOS Terminal.app) silently ignore it, so
        a local system clipboard command runs beside it and only its
        success lets the notification claim the copy happened. When
        nothing confirms the copy, the notification says so and shows
        the full hash to copy by hand (issue #106).
        """
        torrent_hash = self.controller.state.focused_hash
        if torrent_hash is None:
            self.notify("No torrent focused.", severity="warning")
            return
        self.copy_to_clipboard(torrent_hash)
        if self._system_clipboard_copy(torrent_hash):
            self.notify(f"Copied hash {shown(_shorten_hash(torrent_hash))}")
        else:
            self.notify(
                f"Copy unconfirmed -- hash: {shown(torrent_hash)}",
                severity="warning",
            )

    def action_explain(self) -> Worker[Any] | None:
        """Open an evidence-based explanation of the focused torrent.

        Reuses an already in-flight focused-detail worker instead of
        starting a redundant fetch when one is already running.
        """
        if not self._in_torrents_workspace():
            return None
        state = self.controller.state
        torrent_hash = state.focused_hash
        if torrent_hash is None:
            self.notify("No torrent focused.", severity="warning")
            return None

        torrent = state.focused_torrent()
        name = torrent.name if torrent is not None else torrent_hash

        state.queue_preferences = None
        if torrent is not None and torrent.state.startswith("queued"):
            self._start_preferences_fetch(torrent_hash)

        if state.focused_tracker_details is not None:
            report = self.controller.build_explanation()
            if report is None:
                self.notify("Torrent no longer available.", severity="warning")
                return None
            self._open_explain_screen(name, report)
            return None

        self._open_explain_screen(name, None)
        worker_in_flight = (
            self._last_detail_worker is not None
            and not self._last_detail_worker.is_finished
        )
        if worker_in_flight:
            self._pending_explain_request_id = self.controller.detail_request_id
            return self._last_detail_worker

        request_id = self.controller.begin_manual_detail_refresh()
        if request_id is None:
            return None
        self._pending_explain_request_id = request_id
        self._render_details_panels()
        return self._start_detail_fetch(torrent_hash, request_id)

    def _open_explain_screen(
        self, torrent_name: str, report: ExplanationReport | None
    ) -> None:
        screen = ExplainScreen(torrent_name, report)
        self._explain_screen = screen
        self.push_screen(screen)
        self.refresh_bindings()

    # -- multi-selection + LOW-risk bulk actions -----------------------------

    def action_toggle_selection(self) -> None:
        if not self._in_torrents_workspace():
            return
        torrent_hash = self.controller.state.focused_hash
        if torrent_hash is None:
            self.notify("No torrent focused.", severity="warning")
            return
        self.controller.toggle_selection(torrent_hash)
        self._refresh_indicator_cell(torrent_hash)
        self._render_filter_summary()
        self.refresh_bindings()

    def action_select_all_visible(self) -> None:
        if not self._in_torrents_workspace():
            return
        self.controller.select_all_visible()
        self._render_table()
        self._render_filter_summary()
        self.refresh_bindings()

    def action_deselect_all(self) -> None:
        if not self._in_torrents_workspace():
            return
        if not self.controller.state.selected_hashes:
            return
        count = len(self.controller.state.selected_hashes)
        self.controller.clear_selection()
        self._render_table()
        self._render_filter_summary()
        self.refresh_bindings()
        self.notify(f"Cleared {count} selection(s).")

    def action_reset_view(self) -> None:
        """Put filters, sort and selection back to their initial state
        in one gesture -- zero qBittorrent calls, every field local to
        `TuiController`.

        Deliberately calls `clear_selection()`, not
        `reconcile_selection()`: reconciling only drops hashes hidden
        by the *new* filter, and a reset widens filters back to none,
        so nothing stays hidden and reconcile would remove nothing --
        it is not a narrower substitute here. This is an explicit,
        unconditional wipe of the selection, the gesture the operator
        actually asked for.
        """
        if not self._in_torrents_workspace():
            return
        state = self.controller.state
        if (
            state.filters == TorrentFilter()
            and state.sort == SortOrder()
            and not state.selected_hashes
        ):
            return
        self.controller.set_filters(TorrentFilter())
        self.controller.set_sort(SortOrder())
        self.controller.clear_selection()
        self._render_filter_summary()
        self._render_table()
        self._render_details_panels()
        self.refresh_bindings()
        self.notify("Filters, sort and selection reset.")

    def action_open_actions(self) -> None:
        if not self._in_torrents_workspace():
            return
        state = self.controller.state
        if not state.selected_hashes:
            self.notify("No torrents selected.", severity="warning")
            return

        snapshot = tuple(sorted(state.selected_hashes))
        self._selection_identity = self.controller.listed_client_identity
        name_by_hash = {
            torrent.hash: torrent.name
            for torrent in (state.visible.matched if state.visible else ())
        }
        names = tuple(
            name_by_hash.get(torrent_hash, _shorten_hash(torrent_hash))
            for torrent_hash in snapshot
        )
        self.push_screen(ActionsScreen(snapshot, names))
        self.refresh_bindings()

    _NO_LIST_VALUE_SCREEN_BY_ACTION: dict[str, type[ValueActionScreen]] = {
        "tag_remove": TagRemoveScreen,
        "throttle": ThrottleScreen,
    }

    def _open_value_screen(
        self,
        action: TuiBulkAction,
        hashes: tuple[str, ...],
        names: tuple[str, ...],
    ) -> None:
        """Open the value-action modal that collects `action`'s
        argument -- `category_set`/`tag_add`/`tag_remove`/`throttle`.

        Zero API calls: `TorrentSnapshot`s come from the already-
        fetched raw listing (`TuiController.snapshots_for`), and
        `categories_available`/`tags_available` are the cached
        instance-wide lists `collect_instance_lists` last read.
        """
        selected = self.controller.snapshots_for(hashes)
        state = self.controller.state
        screen: ValueActionScreen
        if action == "category_set":
            screen = CategorySetScreen(
                selected, names, state.categories_available
            )
        elif action == "tag_add":
            screen = TagAddScreen(selected, names, state.tags_available)
        else:
            screen = self._NO_LIST_VALUE_SCREEN_BY_ACTION[action](
                selected, names
            )
        self.push_screen(screen)
        self.refresh_bindings()

    def _open_preview_for_action(
        self,
        action: TuiBulkAction,
        hashes: tuple[str, ...],
        *,
        category: str | None = None,
        tags: Sequence[str] = (),
        category_needs_creation: bool = False,
        download_limit: int | None = None,
        upload_limit: int | None = None,
    ) -> None:
        """Read the library afresh, then open the Preview of a frozen
        plan over `hashes` (already a snapshot taken at Actions-selection
        time).

        The read runs on a worker behind `AimingScreen`; see
        `_on_aim_worker_state_changed` for what comes back. The
        keyword-only arguments are the value-action modals' collected
        input (`category_set`/`tag_add`/`tag_remove`/`throttle`); every
        other action ignores them.
        """
        if any(isinstance(s, AimingScreen) for s in self.screen_stack):
            return
        build = partial(
            self.controller.build_bulk_plan,
            action,
            hashes,
            category=category,
            tags=tags,
            category_needs_creation=category_needs_creation,
            download_limit=download_limit,
            upload_limit=upload_limit,
        )
        waiting = AimingScreen()
        self.push_screen(waiting)
        self.refresh_bindings()
        generation = self.controller.connection_generation
        identity = self._selection_identity
        was_fresh = self._snapshot_is_fresh()

        def aim() -> tuple[
            AimingScreen,
            int,
            int,
            bool,
            tuple[BulkTorrentActionPlan, FreshTorrentRead] | Exception,
        ]:
            # The plan is built here too: an answer it cannot be built
            # from is a failed read, not a crash of the UI thread.
            aimed: tuple[BulkTorrentActionPlan, FreshTorrentRead] | Exception
            try:

                def wanted() -> bool:
                    return not waiting.closed.is_set()

                read = self.controller.collect_aim_read(still_wanted=wanted)
                plan = self.controller.add_category_moves(
                    build(read=read), read, still_wanted=wanted
                )
                aimed = (plan, read)
            except Exception as error:
                aimed = error
            return (waiting, generation, identity, was_fresh, aimed)

        self.run_worker(
            aim, group=AIM_WORKER_GROUP, thread=True, exit_on_error=False
        )

    def _on_aim_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.state is not WorkerState.SUCCESS or not self.is_running:
            return
        assert event.worker.result is not None
        waiting, generation, identity, was_fresh, aimed = event.worker.result
        if self.screen is not waiting:
            # Given up with Escape: the read opens nothing.
            return
        self.pop_screen()
        self.refresh_bindings()
        if generation != self.controller.connection_generation or (
            not isinstance(aimed, Exception)
            and aimed[1].client_identity != identity
        ):
            self.notify(
                "Connection changed. No preview was built.",
                severity="warning",
            )
            self._start_periodic_refresh()
            return
        if isinstance(aimed, Exception):
            # The reason may quote the server: cleaned and cut.
            message = sanitize_tracker_text(_classify_mutation_error(aimed)[1])
            self.notify(
                f"{shown(_truncate(message, 200))} No preview was built.",
                severity="error",
            )
            self._start_periodic_refresh()
            return
        plan, read = aimed
        self._last_operation_id += 1
        preview = PreviewScreen(
            plan,
            read.taken_at,
            operation_id=self._last_operation_id,
            client_identity=read.client_identity,
        )
        self.push_screen(preview)
        # A preview asked for or built while disconnected/stale is stale
        # from birth -- its selection or its data is not current.
        if not (was_fresh and self._snapshot_is_fresh()):
            preview.mark_stale()
        self.refresh_bindings()

    def _snapshot_is_fresh(self) -> bool:
        """Whether the current torrent snapshot may ground an Apply.

        Requires a state that offers Apply (see `connection_policy`)
        *and* a non-stale snapshot.
        """
        state = self.controller.state
        return (
            connection_policy(state.connection).offers_apply and not state.stale
        )

    def _refresh_preview_freshness(
        self, *, refresh_failed: bool = False
    ) -> None:
        """Propagate snapshot staleness into any open `PreviewScreen`.

        Called from a `finally` after every refresh outcome, so no
        failure path can skip it. Staleness is sticky -- a later
        recovery never re-enables an old preview, the operator
        rebuilds it. `refresh_failed=True` invalidates unconditionally
        rather than trusting `_snapshot_is_fresh()`, since an
        unclassifiable exception can leave connection/stale flags
        looking healthy despite refreshing having actually stopped.
        """
        if not refresh_failed and self._snapshot_is_fresh():
            return
        for screen in self.screen_stack:
            if isinstance(screen, PreviewScreen):
                screen.mark_stale()

    def action_apply_plan(self) -> None:
        """Apply the plan owned by the currently open `PreviewScreen`.

        A no-op unless `PreviewScreen` is on top and no mutation is
        already in flight -- double-pressing Apply dispatches at most
        one worker. `preview.can_apply` is re-checked here (not just
        the button's `disabled` state) so a keyboard Apply on a stale
        preview is genuinely rejected, not merely discouraged.
        """
        if not isinstance(self.screen, PreviewScreen):
            return
        if (
            self._mutation_worker is not None
            and not self._mutation_worker.is_finished
        ):
            return

        preview_screen = self.screen
        if not preview_screen.can_apply:
            self.notify(
                "Snapshot stale -- rebuild the preview after reconnection.",
                severity="warning",
            )
            return

        preview_screen.set_applying(True)
        self._preview_screen = preview_screen
        self._active_mutation_plan = preview_screen.plan
        plan = preview_screen.plan
        operation_id = preview_screen.operation_id
        generation = self.controller.connection_generation
        identity = preview_screen.client_identity
        self._mutation_worker = self.run_worker(
            lambda: self._mutation_worker_body(
                plan, operation_id, generation, identity
            ),
            group=MUTATION_WORKER_GROUP,
            thread=True,
            exit_on_error=False,
        )

    def _mutation_worker_body(
        self,
        plan: BulkTorrentActionPlan,
        operation_id: int,
        generation: int,
        identity: int,
    ) -> tuple[int, bool, Exception | None]:
        """Run on a background thread: blocking I/O only, never raises.

        `operation_id` lets a late completion be matched to the exact
        preview that started it, not whatever is on top of the stack.
        `should_proceed` runs after the shared remote lock is acquired,
        so a mutation queued behind a blocked read is abandoned rather
        than sent if, while it waited, the app shut down, the connection
        was entered again, another client was built or its state stopped
        offering Apply.
        """
        try:
            dispatched = self.controller.apply_bulk_plan(
                plan,
                should_proceed=lambda: (
                    self.is_running
                    and generation == self.controller.connection_generation
                    and identity == self.controller.client_identity
                    and self._snapshot_is_fresh()
                ),
            )
            return (operation_id, dispatched, None)
        except Exception as error:
            return (operation_id, False, error)

    def _on_mutation_worker_state_changed(
        self, event: Worker.StateChanged
    ) -> None:
        if event.state is not WorkerState.SUCCESS:
            return
        if not self.is_running:
            # The app is shutting down -- never enqueue another
            # operation, never let a late result touch a closed app.
            return

        preview_screen = self._preview_screen
        plan = self._active_mutation_plan
        self._preview_screen = None
        self._active_mutation_plan = None
        if preview_screen is None or plan is None:
            return

        assert event.worker.result is not None
        operation_id, dispatched, error = event.worker.result
        if operation_id != preview_screen.operation_id:
            # A completion from a superseded operation -- never allow it
            # to touch a newer preview or result.
            return

        outcome = self._classify_mutation_outcome(plan, error, dispatched)
        self._last_mutation_result = outcome
        self._render_last_action()

        # Whatever happens to the UI, this operation's own preview must
        # always stop being logically "applying" -- otherwise, once an
        # overlay above it is closed, the operator is left on a modal
        # that neither Escape nor Cancel will dismiss, with the whole
        # TUI stuck after a mutation that really was submitted.
        self._close_help(preview_screen)
        preview_is_active = self.screen is preview_screen
        preview_still_exists = preview_screen in self.screen_stack

        if preview_still_exists:
            preview_screen.set_applying(False)
            if not preview_is_active:
                # Hidden behind an unrelated screen: never pop or
                # replace that screen, never reopen this one. Just hand
                # back control of it -- and mark it stale, since its
                # plan has now been acted on and must not be re-applied.
                preview_screen.mark_stale()

        if preview_is_active:
            # Only ever dismiss *this* operation's own preview, and only
            # while it is genuinely the active screen. A bare
            # `pop_screen()` would remove whatever sits on top --
            # potentially Help/Filters/Details/Explain.
            self.pop_screen()
            self.refresh_bindings()

        if outcome.status is MutationStatus.APPLIED:
            # One immediate refresh after a real mutation, per plan.
            # Never scheduled for a cancelled-before-dispatch outcome:
            # nothing was sent, so there is nothing new to observe.
            self._start_periodic_refresh()
            if plan.action in ("category_set", "tag_add"):
                # The only two actions that can *widen*
                # categories_available/tags_available, which are
                # re-read only after our own mutations. tag_remove and
                # category_clear only narrow usage, never the instance's
                # declared set.
                self._start_instance_lists_refresh()

        if preview_is_active:
            self._push_result_screen(outcome)
            return

        # The request really may have been submitted, so it must never
        # vanish silently just because its preview is no longer on top.
        # The persistent last-action line (rendered above) is the
        # durable record; this transient toast is supplemental only.
        self.notify(
            _format_result_notification(outcome),
            severity=(
                "information"
                if outcome.status is MutationStatus.APPLIED
                else "warning"
            ),
        )
        self._apply_selection_policy(outcome)

    def _classify_mutation_outcome(
        self,
        plan: BulkTorrentActionPlan,
        error: Exception | None,
        dispatched: bool,
    ) -> MutationUiResult:
        """Map a raw Apply outcome to one truthful, structured result.

        `error` is classified via `_classify_mutation_error`, checking
        `__cause__` too since `apply_bulk_torrent_action` wraps
        failures in a `RuntimeError`. `dispatched=False` with no error
        means the mutation lost authority while queued behind the
        shared remote lock and never left -- reported as a distinct
        cancelled-before-dispatch outcome, not UNAVAILABLE or APPLIED.
        """
        if error is None and not dispatched:
            return MutationUiResult.from_plan(
                plan,
                MutationStatus.CANCELLED,
                operation_id=self._last_operation_id,
                cancelled_before_dispatch=True,
            )

        if error is None:
            status = self.controller.classify_plan_status(plan)
            if status is MutationStatus.PREVIEW:
                status = MutationStatus.APPLIED
            return MutationUiResult.from_plan(
                plan, status, operation_id=self._last_operation_id
            )

        category, message = _classify_mutation_error(error)
        return MutationUiResult.from_plan(
            plan,
            MutationStatus.CANCELLED,
            operation_id=self._last_operation_id,
            error_category=category,
            error_message=message,
        )

    def _push_result_screen(self, outcome: MutationUiResult) -> None:
        self.push_screen(ResultScreen(outcome))
        self.refresh_bindings()

    def _on_result_dismissed(self, outcome: MutationUiResult) -> None:
        """Dismissing a Result never dispatches, rebuilds, or mutates
        anything -- it only applies the selection policy below."""
        self._apply_selection_policy(outcome)

    def _apply_selection_policy(self, outcome: MutationUiResult) -> None:
        """Update the selection after a mutation, per outcome status.

        APPLIED drops submitted hashes, NO_CHANGES drops planned
        hashes, NO_MATCH drops only hashes proven absent -- on any
        failure the selection is left intact for a deliberate retry.
        Survivors are then reconciled against visible hashes.
        """
        if outcome.cancelled_before_dispatch:
            # Nothing was sent, so nothing may be treated as submitted:
            # the live selection is kept intact.
            pass
        elif outcome.error_category is None:
            if outcome.status is MutationStatus.APPLIED:
                self.controller.clear_selection_for(outcome.submitted_hashes)
            elif outcome.status is MutationStatus.NO_CHANGES:
                self.controller.clear_selection_for(outcome.planned_hashes)
            elif outcome.status is MutationStatus.NO_MATCH:
                self.controller.clear_selection_for(outcome.not_found_hashes)

        self.controller.reconcile_selection()
        self._render_table()
        self._render_filter_summary()
        self.refresh_bindings()

    # -- connection setup: first run and reconfigure ----------------------

    def submit_setup(
        self,
        *,
        host: str,
        username: str,
        password: str,
        api_key: str = "",
        force: bool,
    ) -> None:
        """Validate the form, then test the connection off the UI thread.

        `force` carries the operator's answer to whatever
        `SetupScreen.request_confirmation` already reported (a failed
        test, an existing file), so a confirmed submission writes
        without testing again.
        """
        screen = self._setup_screen()
        if screen is None:
            return
        try:
            config = build_connection_config(
                host=host,
                username=username,
                password=password,
                api_key=api_key,
            )
        except InvalidInputError as error:
            screen.show_message(str(error))
            return
        # The write below runs in this frame's stack, and a crash trace
        # prints its locals.
        del host, username, password, api_key

        # Before the test and the write: a saved file is used at the next
        # launch too.
        if shell_host_contradicts(config.host):
            screen.show_message(
                f"{instance_host_variable()} is exported by this shell and "
                "names another instance. Unset it, then start qbit-ops again."
            )
            return

        if force:
            self._complete_setup(config, force=True)
            return

        if self._testing_connection():
            # No settings held: the try under way is one the form was left on.
            if self._setup_config is None:
                screen.show_message(
                    "An earlier connection test is still running. "
                    "Try again once it has ended."
                )
            return

        self._setup_config = config
        screen.show_message(f"Testing {redact_host(config.host)}...")
        self._setup_worker = self.run_worker(
            self._setup_worker_body,
            group=SETUP_WORKER_GROUP,
            thread=True,
            exit_on_error=False,
        )

    def _testing_connection(self) -> bool:
        """Whether a try of the form is under way, a left one included."""
        return (
            self._setup_worker is not None
            and not self._setup_worker.is_finished
        )

    def _setup_worker_body(self) -> ConnectionAttempt | None:
        """Run on a background thread: one login attempt, never raises
        for a recognized unreachable/rejected instance.

        The settings of a try are those of the whole process, so no
        request of the instance in use runs meanwhile: the one under way
        ends first. `None` when the form was left before that.
        """
        with self.controller.requests_held_back():
            config = self._setup_config
            if config is None:
                return None
            self._before_setup()
            with settings_for_a_try(config.host):
                return try_connection(config)

    def _on_setup_worker_state_changed(
        self, event: Worker.StateChanged
    ) -> None:
        if not self.is_running:
            return
        screen = self._setup_screen()
        if event.state is WorkerState.ERROR:
            # A defect, not an instance out of reach: the form must not stay
            # on "Testing".
            error = cast(Exception, event.worker.error)
            self._show_fatal(error)
            if screen is not None:
                screen.show_message(
                    f"Internal error: {type(error).__name__}. Restart qbit-ops."
                )
            return
        config = self._setup_config
        attempt = cast("ConnectionAttempt | None", event.worker.result)
        if (
            event.state is not WorkerState.SUCCESS
            or screen is None
            or config is None
            or attempt is None
        ):
            return

        reasons: list[str] = []
        if not attempt.ok:
            reasons.append(attempt.detail or "Connection failed.")
        target = get_user_env_file()
        if os.path.exists(target):
            reasons.append(f"{target} already exists.")

        if reasons:
            # A failed test informs, it never cancels: an instance that
            # is simply not started yet is as ordinary as a typo.
            screen.request_confirmation(reasons)
            return
        self._complete_setup(config, force=False)

    def _complete_setup(self, config: QbitConfig, *, force: bool) -> None:
        screen = self._setup_screen()
        if screen is None:
            return
        target = get_user_env_file()
        warnings: list[str] = []

        def merge(existing: str, connection: str) -> str:
            # What would be left as it is was not written: refused here.
            check_instance_list(target, existing, config.host)
            return keep_other_lines(
                config.host, existing, connection, warnings=warnings
            )

        self._before_setup()
        try:
            written = write_connection_env_file(
                target, config, force=force, merge=merge
            )
        except ConfigError as error:
            screen.show_message(str(error))
            return
        except (EnvFileExistsError, OSError) as error:
            screen.show_message(str(error))
            return

        reconfiguring = not self.needs_setup
        # What the next refresh reaches: the shell or `QBIT_OPS_ENV_FILE`
        # may outrank the file just written. Read only, here and in the
        # form: a request may be under way, and the next login applies it.
        try:
            host = load_qbit_config(apply_settings=False).host
        except (ConfigError, OSError):
            host = config.host
        # Saving is how the user asks again, a failed command with it.
        forget_failed_password_commands()
        self.controller.reset_connection(host)
        # The instance-wide category/tag read is otherwise a one-shot
        # latch (`_instance_lists_requested`'s own docstring): reopen
        # it so the next successful refresh re-reads them from whatever
        # instance is now configured, instead of leaving the previous
        # one's list on screen indefinitely. A no-op at first run,
        # where it is already `False`.
        self._instance_lists_requested = False
        self.needs_setup = False
        self._close_help(screen)
        self.pop_screen()
        wrote = f"Wrote {shown(written)}{private_mode_note()}."
        if self.controller.state.connection is ConnectionState.HALTED:
            self.notify(f"{wrote} Restart qbit-ops to use it.")
        elif reconfiguring:
            self.notify(wrote)
            self.notify(f"Reconnecting to {shown(redact_host(host))}...")
        else:
            self.notify(f"{wrote}\n{REPOSITORY_NOTICE}")
        for source in collect_masking_sources(written):
            warnings.append(source.message)
        for warning in warnings:
            self.notify(shown(warning), severity="warning")
        self.refresh_bindings()
        self._render_all()
        self._begin_refreshing()

    def _setup_screen(self) -> SetupScreen | None:
        return next(
            (
                screen
                for screen in self.screen_stack
                if isinstance(screen, SetupScreen)
            ),
            None,
        )

    def action_reconfigure(self) -> None:
        """Reopen the connection form to point the TUI at a different
        instance without restarting the process.

        Goes through `SetupScreen` and `_complete_setup`, the same as
        the first-run form -- `qbit-ops init` and both TUI paths still
        share one write/validate contract. Only reachable with no other
        modal open (`check_action`'s default), so it can never race a
        mutation applying from `PreviewScreen`.
        """
        self._open_setup_form()

    def _open_setup_form(self) -> None:
        """Push the form, host and user of the active configuration
        filled in -- never the password, which the cursor waits for. A
        configuration that cannot be read (missing, invalid, or a file
        this user may not open) leaves the form empty, as on a first
        run; when the credentials of a file are left out, the form also
        says why and names what to export. Credentials, a query and a
        fragment held in the address are not shown, so the form says that
        part of the address will not be kept. An address that cannot be
        shown leaves the host field empty: what is saved is what was
        typed."""
        host = username = None
        note = ""
        self._before_setup()
        try:
            config = load_qbit_config(apply_settings=False)
        except WithheldCredentialsError as error:
            note = shown(error)
        except (ConfigError, OSError):
            pass
        else:
            address = shown_host(config.host)
            host, username = address or "", config.username
            if address is None:
                note = _ADDRESS_NOT_SHOWN_NOTE
            else:
                notes = [_FOLDER_HOST_NOTE] if _host_is_from_folder() else []
                if address != config.host:
                    notes.append(_ADDRESS_PART_DROPPED_NOTE)
                note = " ".join(notes)
        self.push_screen(SetupScreen(host=host, username=username, note=note))
        self.refresh_bindings()

    def action_toggle_help(self) -> None:
        # One help at most, even with another screen on top of it.
        if isinstance(self.screen, HelpScreen):
            self.pop_screen()
        elif not any(isinstance(s, HelpScreen) for s in self.screen_stack):
            self.push_screen(HelpScreen())
        self.refresh_bindings()

    def _close_help(self, under: Screen[Any]) -> None:
        """Drop a help opened over `under`, before `under` closes or
        hands over to the next screen; Textual only ever pops the top."""
        if (
            isinstance(self.screen, HelpScreen)
            and self.screen_stack[-2] is under
        ):
            self.pop_screen()

    def action_dismiss_overlay(self) -> None:
        """Close a modal, return focus from a text input to the table,
        or clear a non-empty selection.

        On `FiltersScreen`, escape means *cancel*: it closes without
        undoing anything already `Apply`-ed (see the class docstring --
        `esc` does not revert to the filter that was in effect when the
        screen opened: re-filtering is not live, and undoing an explicit
        commit would violate least-surprise).
        Refuses to close `PreviewScreen` while `applying=True`, so an
        already-dispatched Apply always has something to observe its
        result. On `ResultScreen`, this priority binding pre-empts the
        screen's own `action_dismiss`, so its selection-clearing policy
        is triggered explicitly here instead.

        Closing the search input this way never touches `state.search`
        or the filtering it drives -- only the input widget and its
        footer token are torn down; the search term and its results
        survive.
        """
        if len(self.screen_stack) > 1:
            screen = self.screen
            if isinstance(screen, PreviewScreen) and screen.applying:
                return
            if isinstance(screen, SetupScreen):
                if self.needs_setup:
                    # First run: nothing behind it to go back to --
                    # leaving is the form's own Quit button, never a
                    # dismissal.
                    return
                # A reconfigure of an already-running TUI: there is a
                # dashboard to return to, so escape cancels like any
                # other modal. Drop the pending config so a setup-test
                # worker still in flight cannot apply a stale result
                # (a leftover "file already exists" confirmation) to
                # whatever `SetupScreen` opens next.
                self._setup_config = None
                self.pop_screen()
                self.refresh_bindings()
                return
            if isinstance(screen, ValueActionScreen):
                # A value modal was opened *from* Actions, so escape
                # pops one conceptual level rather than closing the
                # stack: it goes back to every other action, and a
                # second escape closes from there -- not `alt+left`,
                # which a window manager typically intercepts before
                # the app ever sees it.
                screen.action_back()
                return
            if isinstance(screen, ResultScreen):
                outcome = screen.outcome
                self.pop_screen()
                self.refresh_bindings()
                self._on_result_dismissed(outcome)
                return
            self.pop_screen()
            self.refresh_bindings()
            return

        was_editing_text = isinstance(self.focused, Input)

        search_inputs = self.query("#search-input")
        if search_inputs:
            self._flush_pending_search()
            search_inputs.first().remove()
            self._push_search_state(None)
            was_editing_text = True

        if was_editing_text:
            self.query_one("#torrents", DataTable).focus()
            return

        if self.controller.state.selected_hashes:
            count = len(self.controller.state.selected_hashes)
            self.controller.clear_selection()
            self._render_table()
            self._render_filter_summary()
            self.refresh_bindings()
            self.notify(f"Cleared {count} selection(s).")


def run_tui(
    *,
    client_factory: Any = create_qbit_client,
    host: str | None = None,
    refresh_interval: float = DEFAULT_REFRESH_INTERVAL_SECONDS,
    needs_setup: bool = False,
    small_caps_titles: bool = False,
    before_setup: Callable[[], None] = lambda: None,
) -> None:
    """Run the TUI application (blocking until the user quits)."""
    app = QbitOpsTuiApp(
        client_factory=client_factory,
        host=host,
        refresh_interval=refresh_interval,
        needs_setup=needs_setup,
        small_caps_titles=small_caps_titles,
        before_setup=before_setup,
    )
    app.run()

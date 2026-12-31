"""Pure(-ish) TUI state and refresh controller, independent of Textual.

Blocking qBittorrent calls are split into `collect_*()` (blocking) /
`apply_*()` (UI-thread) halves so `qbit_ops.tui.canvas` can run them
off the Textual event loop.

Security boundary: `TuiController.build_bulk_plan` makes `"delete"`
inexpressible at runtime, since the import scan in
`tests/test_tui_security.py` cannot see a value passed at a call site.
A delete has its own path, `collect_delete_plans` then
`apply_delete_plan`.
"""

from __future__ import annotations

import itertools
import os
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from functools import cache, partial
from pathlib import Path
from typing import Any, Literal, NamedTuple, assert_never, cast, get_args

from qbit_core.errors import (
    AppError,
    ErrorCategory,
    QbitAuthenticationError,
    QbitConnectionError,
    require_non_blank,
)
from qbit_core.features.backup import (
    BackupExportError,
    BackupRestorePlan,
    BackupRestoreResult,
    apply_backup_restore,
    count_rss_rules,
    export_destination_problem,
    export_instance_state,
    load_export_file,
    plan_backup_restore,
    write_export_file,
)
from qbit_core.features.history import RecordedHistory, library_reading
from qbit_core.features.peers import (
    PeerTraffic,
    TorrentTraffic,
    merge_peer_traffic,
    read_torrent_traffic,
    torrents_worth_reading,
)
from qbit_core.features.shared_files import (
    DeleteFilesReport,
    FileLists,
    FreedEstimate,
    SharedFiles,
    estimate_freed_bytes_lent,
    judge_delete_files,
    judge_delete_files_lent,
    judgement_basis,
)
from qbit_core.features.space import (
    DiskFreeSpace,
    SpaceUsage,
    build_space_usage,
    read_free_space_lent,
    unread_paths,
)
from qbit_core.features.status import (
    EngineLoad,
    InstanceStats,
    QueueSettings,
    StatusSnapshot,
    TransferRates,
    read_engine_load,
    read_queue_settings,
    read_server_versions,
    read_transfer_rates,
)
from qbit_core.features.torrent_import import (
    AddOutcome,
    TorrentAddPlan,
    TorrentImportPlan,
    TorrentImportResult,
    apply_torrent_add,
    apply_torrent_import,
    classify_torrent_import,
    parse_add_source,
    plan_torrent_add,
    read_torrent_import,
)
from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
    PartialDeleteError,
    TorrentBulkAction,
    apply_bulk_torrent_action,
    build_bulk_action_plan_from_snapshot,
    get_safe_tracker_details,
    known_categories,
    known_tags,
    read_torrent_items,
    read_torrent_trackers,
    select_torrents_from_items,
    with_category_moves,
)
from qbit_core.features.trackers import (
    PASSKEY_PLACEHOLDER,
    PasskeyReplacementPlan,
    TrackerAdditionPlan,
    TrackerRemovalPlan,
    TrackerReplacementPlan,
    apply_tracker_addition,
    apply_tracker_passkey_replacement,
    apply_tracker_removal,
    apply_tracker_replacement,
    compared_and_shown_host,
    fill_passkey_template,
    has_tracker_host,
    plan_passkey_rotation,
    plan_tracker_addition,
    plan_tracker_removal,
    plan_tracker_replacement,
    redact_tracker_identity,
    sanitize_tracker_text,
)
from qbit_core.features.transfer import (
    read_transfer_settings,
    set_alternative_mode,
)
from qbit_core.features.undo import (
    UndoPlan,
    apply_undo,
    plan_undo,
)
from qbit_core.qbit.client import (
    is_refused_login,
    went_unanswered,
)
from qbit_core.qbit.fields import get_field_as_string
from qbit_core.qbit.protocols import QbitClient
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.inspection import Inspection, select_and_inspect
from qbit_core.shared.query import Query
from qbit_core.shared.search import search_snapshots
from qbit_core.shared.selection import (
    Selection,
    SelectionRequest,
    TorrentFilter,
)
from qbit_core.shared.sorting import SortOrder, sort_torrent_snapshots
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops import __version__
from qbit_ops.app_services import (
    TuiRefreshCache,
    TuiRefreshResult,
    classify_recoverable_qbit_failure,
    collect_tui_refresh,
    create_qbit_client,
)
from qbit_ops.changes_store import (
    JournalEntry,
    address_keys,
    foretold,
    instance_keys,
    mark_if_back,
    mark_undone,
    record_and_apply,
    refusal,
    reread,
)
from qbit_ops.config import (
    ConfigError,
    describe_config_error,
    load_instance_config,
    load_qbit_config,
)
from qbit_ops.history_store import (
    HistoryFileError,
    HistoryRecorder,
    HistoryWrite,
    Visit,
    chosen_keep_history,
    history_path,
    load_history,
    note_backup,
    note_visit,
    read_backup,
    read_visit,
    recorder_for,
)
from qbit_ops.tui.data import (
    TRACKERS_SECONDS,
    Reading,
    TrackerReading,
    read_changes,
    read_failure,
    read_trackers,
)
from qbit_ops.tui_preferences import misread_history_choices

TuiBulkAction = Literal[
    "pause",
    "resume",
    "start",
    "reannounce",
    "category_set",
    "category_clear",
    "tag_add",
    "tag_remove",
    "throttle",
]
"""`TorrentBulkAction` minus `"delete"` -- everything the TUI may ever
request. Kept as a real `Literal`, not just a runtime set, so a call
site passing a `TorrentBulkAction`-typed value (which *does* include
`"delete"`) is a Pyright error before it is ever a `ValueError`.
"""

# Derived from `TuiBulkAction` itself, not re-listed, so the runtime
# guard in `build_bulk_plan` can never drift from the type it backs.
_TUI_BULK_ACTIONS: frozenset[TorrentBulkAction] = frozenset(
    get_args(TuiBulkAction)
)

# Peers cost one call per torrent: on a slow link, the quietest torrents
# are left out rather than the next refresh delayed.
PEER_READ_SECONDS = 1.5

# Enough history for a very wide terminal without unbounded growth; a
# sample is two integers, so this costs nothing worth measuring.
GRAPH_MAX_SLOTS = 600


class RateHistory:
    """A rolling second-by-second window of transfer samples.

    Samples are `int | None`, and the difference is load-bearing:
    `None` means *not measured*, which is never the same claim as a
    measured zero. Two things produce it -- the first minute after
    launch, and a second whose reading never came back. The sampler
    itself runs for the life of the session regardless of which
    page is on screen, so changing page adds no third source.

    **A slot belongs to the second that asked for it, not to the second
    its answer arrived in.** `open_slot()` advances the window on the
    clock and `settle()` fills the slot afterwards, so a reply that took
    900 ms and one that took 50 ms still land one column apart. Writing
    the sample on arrival instead put network jitter straight into the
    time axis: measured spacing between recorded samples ran from 0.05 s
    to 1.94 s while the timer itself never left 1.00 s.

    Nothing is persisted; the window dies with the process.
    """

    def __init__(self, slots: int = GRAPH_MAX_SLOTS) -> None:
        self._slots = slots
        self._download: deque[int | None] = deque(maxlen=slots)
        self._upload: deque[int | None] = deque(maxlen=slots)
        # Seconds elapsed since the window opened. Only ever increases,
        # so a slot's identity survives the deque discarding it.
        self._ticks = 0

    @property
    def slots(self) -> int:
        return self._slots

    @property
    def measured(self) -> int:
        """How many of the held slots carry a real measurement."""
        return sum(1 for value in self._download if value is not None)

    @property
    def downloads(self) -> tuple[int | None, ...]:
        return tuple(self._download)

    @property
    def uploads(self) -> tuple[int | None, ...]:
        return tuple(self._upload)

    def window(self, slots: int) -> tuple[list[int | None], list[int | None]]:
        """The newest `slots` samples of each series, oldest first.

        Left-padded with `None` when the history is shorter: the plot is
        always as wide as the panel, so a short history shows as unmeasured
        ground rather than as a narrower chart.
        """
        return (
            _padded(self._download, slots),
            _padded(self._upload, slots),
        )

    def open_slot(self) -> int:
        """Advance the window by one second and return that slot's tick.

        Called the moment the timer fires, before anything is asked of
        qBittorrent: the column exists because the second passed, not
        because a reading came back for it.
        """
        self._download.append(None)
        self._upload.append(None)
        self._ticks += 1
        return self._ticks - 1

    def settle(self, tick: int, *, download: int, upload: int) -> bool:
        """Fill the slot `tick` owns. `False` once it has scrolled away."""
        oldest = self._ticks - len(self._download)
        index = tick - oldest
        if not 0 <= index < len(self._download):
            return False
        self._download[index] = max(download, 0)
        self._upload[index] = max(upload, 0)
        return True

    def record_transfer(self, *, download: int, upload: int) -> None:
        """Open a slot and settle it at once -- for tests and fixtures."""
        self.settle(self.open_slot(), download=download, upload=upload)


def _padded(samples: deque[int | None], slots: int) -> list[int | None]:
    held = list(samples)[-slots:]
    return [None] * (slots - len(held)) + held


class ConnectionState(StrEnum):
    """The TUI's high-level connection/session state.

    Distinct from `qbit_core.features.status.Health`: this tracks
    whether the TUI *can talk to qBittorrent at all*, not the
    instance's own operational health (which is carried inside
    `TuiState.status` once connected).
    """

    CONNECTING = "connecting"
    CONNECTED = "connected"
    RECONNECTING = "reconnecting"
    SESSION_ENDED = "session_ended"
    """A session was refused, and one login more decides."""
    AUTH_FAILED = "auth_failed"
    CONFIG_FAILED = "config_failed"
    HALTED = "halted"
    """An internal error stopped the TUI; only a restart leaves it."""


@dataclass(frozen=True)
class ConnectionPolicy:
    """What one `ConnectionState` lets the TUI do."""

    logs_in: bool
    """Whether a refresh or a sample may go out, logging in if needed."""


def connection_policy(connection: ConnectionState) -> ConnectionPolicy:
    """The one table of connection states."""
    match connection:
        case (
            ConnectionState.CONNECTING
            | ConnectionState.CONNECTED
            | ConnectionState.RECONNECTING
            | ConnectionState.SESSION_ENDED
            # The settings may be put right: they are read again.
            | ConnectionState.CONFIG_FAILED
        ):
            return ConnectionPolicy(logs_in=True)
        case ConnectionState.AUTH_FAILED | ConnectionState.HALTED:
            return ConnectionPolicy(logs_in=False)
        case _:
            assert_never(connection)


@dataclass
class TuiState:
    """The TUI's complete state, split into three kinds of field.

    Authoritative, replaced wholesale by a successful refresh:
    `status`, `instance_stats`, `total_torrents`.
    Derived, recomputed locally, never fetched: `visible`. Everything
    else is ephemeral UI state, never persisted.
    """

    connection: ConnectionState = ConnectionState.CONNECTING
    status: StatusSnapshot | None = None
    instance_stats: InstanceStats | None = None
    total_torrents: int | None = None
    """Instance-wide torrent count from the last successful refresh;
    `None` until one has landed."""
    peer_traffic: PeerTraffic | None = None
    """Where the library sends and receives, country by country; `None`
    until it has been read on this connection, and after a failed read."""
    peers_unread: bool = False
    """Whether the last read of the peers failed."""
    rate_history: RateHistory = field(default_factory=RateHistory)
    """The graph's rolling window, filled by the sampler's own timer
    rather than by the refresh."""
    search: str = ""
    visible: Selection | None = None
    stale: bool = False
    last_successful_refresh: datetime | None = None
    last_error: AppError | None = None
    selected_hashes: set[str] = field(default_factory=set)
    """Explicit multi-selection for bulk actions -- full canonical
    hashes only. Deliberately distinct from `visible` (the current
    search result) and any CLI `--all` concept: `set()` always means
    "nothing selected", never "every torrent" -- see
    `TuiController.reconcile_selection`.
    """
    categories_available: tuple[str, ...] = ()
    """Every category declared on the instance, including one no torrent
    currently carries -- read by
    `TuiController.collect_instance_lists`."""
    history: Reading[RecordedHistory] = Reading()
    history_write: HistoryWrite | None = None
    """What became of the last write of the history file."""
    history_recording: bool | None = None
    """`False` when "Keep History" is off."""
    history_misread: tuple[str, ...] = ()
    """The history settings that are not understood."""
    history_seen: Visit | None = None
    """What had been read when the History page of this instance was last
    left."""
    changes: Reading[tuple[JournalEntry, ...]] = Reading()
    """The changes `undo` knows for this instance, newest first."""
    changes_read_at: float | None = None
    """When `changes` was read."""
    journal_failure: str | None = None
    """Why the last change is not in the undo journal, if it is not."""
    trackers: Reading[TrackerReading] = Reading()
    space: Reading[SpaceUsage] = Reading()
    """The library by save path and category."""
    free_space: Reading[tuple[DiskFreeSpace, ...]] = Reading()
    estimate: Reading[FreedEstimate] = Reading()
    """What a delete of each torrent alone would free, while a page asks."""
    freed: Reading[tuple[tuple[str, ...], DeleteFilesReport]] = Reading()
    """What the delete last looked at would free, and of which torrents."""
    freed_failed: tuple[str, ...] = ()
    """The torrents the failure of `freed` is about."""
    load: EngineLoad | None = None
    """What waits on the trackers and the disks, from the last refresh."""
    queue: QueueSettings | None = None
    """The queue of the preferences, `None` until a window reads it."""


@dataclass(frozen=True)
class FreshTorrentRead:
    """A complete `torrents_info` read taken for one preview.

    The only input a mutation plan is built from: the listing kept
    between refreshes may still hold a removed torrent or an old state.
    """

    torrents: Sequence[Any]
    client_identity: int


@dataclass(frozen=True)
class FreshAddPlan:
    """What adding one torrent would do, and the client it was read from."""

    plan: TorrentAddPlan
    client_identity: int


@dataclass(frozen=True)
class FreshImportPlan:
    """What a folder or a `.zip` would add, and the client it was compared
    with."""

    plan: TorrentImportPlan
    client_identity: int


@dataclass(frozen=True)
class TrackerChange:
    """A change asked of a tracker, as typed. Any text of it may hold a
    key: none is in its `repr`."""

    kind: Literal["replace", "add", "remove", "passkey"]
    tracker: str = field(repr=False)
    target: str = field(default="", repr=False)
    #: The new passkey, or the one a `{passkey}` target is filled with.
    passkey: str = field(default="", repr=False)
    old_passkey: str = field(default="", repr=False)


type TrackerPlan = (
    TrackerReplacementPlan
    | TrackerAdditionPlan
    | TrackerRemovalPlan
    | PasskeyReplacementPlan
)


@dataclass(frozen=True)
class FreshTrackerPlan:
    """What a tracker change would write, and the client it was read from."""

    plan: TrackerPlan = field(repr=False)
    client_identity: int
    #: Torrents a removal leaves with no tracker.
    bare: int = 0
    #: Other trackers that hold the old passkey too: a change asked from
    #: one tracker leaves them.
    elsewhere: int = 0
    #: What undo will not give back, as the commands say it.
    notes: tuple[str, ...] = field(default=(), repr=False)

    def says_the_same(self, other: FreshTrackerPlan) -> bool:
        """Whether both would write the same, to the same torrents."""
        return (self.plan.changes, self.bare) == (
            other.plan.changes,
            other.bare,
        )


#: Why a change which was undone is not planned again.
ALREADY_UNDONE = "Already undone."


@dataclass(frozen=True)
class FreshUndoPlan:
    """What undoing one change would put back, and the client it was read
    from."""

    entry: JournalEntry
    plan: UndoPlan
    client_identity: int


class ChangesRead(NamedTuple):
    """The undo journal as it was at `at`."""

    at: float
    entries: tuple[JournalEntry, ...]


@dataclass(frozen=True)
class UndoOutcome:
    """What an undo sent, or `changed` when nothing was: the instance or
    the journal no longer read as previewed."""

    changed: bool = False
    warnings: tuple[str, ...] = ()
    #: The journal as it stands after the undo.
    changes: ChangesRead | None = None


#: Characters kept of each end of the address a backup file names.
_ADDRESS_END = 500


@dataclass(frozen=True)
class TorrentRequest:
    """One change asked of the torrents aimed at."""

    action: TuiBulkAction
    hashes: tuple[str, ...]
    category: str | None = None
    tags: tuple[str, ...] = ()
    download_limit: int | None = None
    upload_limit: int | None = None
    #: A category the instance does not have is made first.
    create_category: bool = False


@dataclass(frozen=True)
class FreshActionPlans:
    """What some requests would change, and the client it was read from."""

    plans: tuple[BulkTorrentActionPlan, ...]
    client_identity: int

    def says_the_same(self, other: FreshActionPlans) -> bool:
        """Whether both would change the same, of the same torrents."""
        return [_said(plan) for plan in self.plans] == [
            _said(plan) for plan in other.plans
        ]


def _said(plan: BulkTorrentActionPlan) -> tuple[object, ...]:
    """All a preview says of `plan`, the size of the library aside."""
    return (
        plan.action,
        plan.changes,
        tuple((skip.hash, skip.reason) for skip in plan.skipped),
        plan.category,
        plan.tags,
        plan.download_limit,
        plan.upload_limit,
        plan.moves,
        plan.category_needs_creation,
    )


@dataclass(frozen=True)
class ActionOutcome:
    """What came of confirming a preview."""

    #: The preview as read again.
    fresh: FreshActionPlans
    #: It says something else than what was shown: nothing was sent.
    differs: bool = False
    sent: tuple[BulkTorrentActionPlan, ...] = ()
    #: What was to be sent and was not, a failed call included.
    left: tuple[BulkTorrentActionPlan, ...] = ()
    error: Exception | None = field(default=None, repr=False)
    #: The failed call may still be carried out.
    unanswered: bool = False
    #: Once all was sent, the journal's entry of the last plan, if it kept one.
    recorded: JournalEntry | None = None
    #: Every entry the journal kept of it, in the order sent, even when it
    #: stopped short.
    entries: tuple[JournalEntry, ...] = ()


#: What a delete takes: the torrents alone, their files too, or even the
#: files other torrents use.
type DeleteChoice = Literal["torrents", "files", "shared"]


@dataclass(frozen=True)
class FreshDeletePlans:
    """What each way of deleting some torrents would remove, and the
    client it was read from."""

    asked: tuple[str, ...]
    torrents_only: BulkTorrentActionPlan
    with_files: BulkTorrentActionPlan
    #: Shared files too, `None` while no file is kept.
    shared_too: BulkTorrentActionPlan | None
    client_identity: int

    @property
    def plans(self) -> tuple[BulkTorrentActionPlan, ...]:
        return (self.torrents_only,)

    def plan_for(self, choice: DeleteChoice) -> BulkTorrentActionPlan | None:
        if choice == "torrents":
            return self.torrents_only
        return self.with_files if choice == "files" else self.shared_too

    def says_the_same(self, other: FreshDeletePlans) -> bool:
        """Whether both would remove the same and keep the same files."""
        return _said_of_delete(self) == _said_of_delete(other)


def _said_of_delete(fresh: FreshDeletePlans) -> tuple[object, ...]:
    """All a delete preview says, the byte counts aside: those of a
    torrent still downloading never stand still."""
    plans = (fresh.with_files, fresh.shared_too)
    reports = tuple(plan.files for plan in plans if plan and plan.files)
    return (
        _said(fresh.torrents_only),
        tuple(
            (report.shared, report.freed_bytes is None) for report in reports
        ),
        tuple(report.freed_is_minimum for report in reports),
    )


@dataclass(frozen=True)
class DeleteOutcome:
    """What came of confirming a delete."""

    #: The preview as read again.
    fresh: FreshDeletePlans
    #: It, or the links of its files, says something else than what was
    #: shown: nothing was sent.
    differs: bool = False
    #: The plan as applied, `None` while nothing is known to be.
    applied: BulkTorrentActionPlan | None = None
    error: Exception | None = field(default=None, repr=False)
    #: The failed call may still be carried out.
    unanswered: bool = False


@dataclass(frozen=True)
class RestorePreview:
    """What restoring a backup would write, and the client it was read
    from."""

    plan: BackupRestorePlan
    #: The file as read: it holds tracker keys.
    export: Mapping[str, Any] = field(repr=False)
    client_identity: int
    #: The address the file was made from, when it is another one; empty
    #: when the file does not say it.
    other_address: str | None = None
    #: What undo will not give back, as the commands say it.
    notes: tuple[str, ...] = ()


def _other_address(export: Mapping[str, Any], host: str | None) -> str | None:
    """The address `export` was made from, when it is not `host`; empty
    when it names none that can be read."""
    metadata = export.get("metadata")
    written = (
        metadata.get("qbit_host") if isinstance(metadata, Mapping) else None
    )
    if not isinstance(written, str) or not written.strip():
        return ""
    try:
        theirs = redact_tracker_identity(written)
    except ValueError:
        return ""
    if host is None or theirs == redact_tracker_identity(host):
        return None
    # Whoever made the file chose it: cleaned and bounded here, once. A line
    # separator takes no cell, yet a wrapped line is split on it.
    theirs = " ".join(theirs.split())
    if len(theirs) > 2 * _ADDRESS_END:
        theirs = f"{theirs[:_ADDRESS_END]}…{theirs[-_ADDRESS_END:]}"
    return theirs


class _AbandonedReadError(Exception):
    """A queued read nobody waits for any more: nothing was sent."""


# One count for the process, so that no two controllers share a client's
# identity: a plan read by one is never taken by another.
_CLIENT_IDENTITIES = itertools.count(1)

#: Why nothing is connected or sent once `ConnectionState.HALTED`.
HALTED_REFUSAL = "The TUI stopped after an internal error."

#: What the TUI only reads. Once halted, its client is asked nothing else.
_READS = frozenset(
    {
        "app_default_save_path",
        "app_get_free_space_at_path",
        "app_preferences",
        "app_version",
        "app_web_api_version",
        "rss_rules",
        "sync_maindata",
        "sync_torrent_peers",
        "torrents_categories",
        "torrents_files",
        "torrents_info",
        "torrents_tags",
        "torrents_trackers",
        "transfer_info",
        "transfer_speed_limits_mode",
    }
)


class _WriteRefusedError(QbitConnectionError):
    """A write an internal error stopped: it was not sent."""


class _Haltable:
    """A client which sends no write once `halted`, however many requests a
    change takes. It still reads, for the journal to keep what was sent."""

    _client: Any
    _halted: Callable[[], bool]

    def __init__(self, client: Any, halted: Callable[[], bool]) -> None:
        object.__setattr__(self, "_client", client)
        object.__setattr__(self, "_halted", halted)

    def __setattr__(self, name: str, value: Any) -> None:
        # What patches a client, such as `send_once`, patches this one.
        setattr(self._client, name, value)

    def __getattr__(self, name: str) -> Any:
        found = getattr(self._client, name)
        if name.startswith("_") or name in _READS or not callable(found):
            return found

        def unless_halted(*args: Any, **kwargs: Any) -> Any:
            if self._halted():
                raise _WriteRefusedError(HALTED_REFUSAL)
            return found(*args, **kwargs)

        return unless_halted


def _refused_write(error: BaseException) -> Exception:
    """The refusal behind `error`, else `error` itself."""
    link: BaseException | None = error
    while link is not None:
        if isinstance(link, _WriteRefusedError):
            return link
        link = link.__cause__
    assert isinstance(error, Exception)
    return error


def _refuse_destination(path: Path) -> None:
    """A backup creates its file, it replaces none."""
    problem = export_destination_problem(path)
    if problem is None and os.path.lexists(path):
        problem = "that file exists. Give another name"
    if problem is not None:
        raise BackupExportError(f"Not written, {problem}.")


def _write_to_the_end(path: Path, exported: dict[str, Any]) -> None:
    """Write on a thread the process waits for: quitting must not leave the
    file half written."""
    failed: list[Exception] = []

    def write() -> None:
        try:
            write_export_file(path, exported)
        except Exception as error:
            failed.append(error)

    writer = threading.Thread(target=write, daemon=False)
    writer.start()
    writer.join()
    if failed:
        raise failed[0]


def _take(lock: threading.Lock, waiting: Callable[[], bool] | None) -> None:
    """Acquire `lock`, or raise `TimeoutError` once `waiting` returns False."""
    if waiting is None:
        lock.acquire()
        return
    while not lock.acquire(timeout=0.05):
        if not waiting():
            raise TimeoutError


class TuiController:
    """Own `TuiState` and every state-mutating operation the TUI needs.

    Thread-safety: `_remote_lock` serializes the blocking entry points
    (every `collect_*` method and `apply_bulk_plan`) since
    `qbittorrentapi`'s `requests.Session` is
    not thread-safe -- provable via `max_concurrent_remote_operations`.
    `_client_lock` is a separate, narrower lock guarding only lazy
    client construction; acquisition order is always `_remote_lock`
    then `_client_lock`.

    Every `apply_*` method mutates `self.state` and must only run on
    the UI thread; every `collect_*` method is blocking I/O only and
    safe on a worker thread.
    """

    def __init__(
        self,
        *,
        client_factory: Callable[[], Any] = create_qbit_client,
        host: str | None = None,
        name: str | None = None,
    ) -> None:
        self._client_factory = client_factory
        self._host = host
        #: The instance reached, `None` for the one the command selects.
        self._name = name
        self._client: Any | None = None
        self._client_lock = threading.Lock()
        self._login_refusal: QbitAuthenticationError | None = None
        # Set once a session ended, until a success.
        self._login_spent = False
        self._connection_generation = 0
        # The generation `_client` and `_login_refusal` come from: what
        # an earlier one left behind is ignored when read.
        self._client_generation = 0
        self._refusal_generation = 0
        # A new one for each client built, under `_client_lock`: two
        # instances can share a host label and a connection generation.
        self._client_identity = 0
        # The client that read the listing on screen.
        self._listed_client_identity = 0
        self._listed_server = ""
        self._remote_lock = threading.Lock()
        # Held while waiting for `_remote_lock`, see `_remote_turn`.
        self._next_in_line = threading.Lock()
        self._remote_in_flight = 0
        self._max_concurrent_remote = 0
        self._raw_torrents: list[Any] = []
        # The file lists read for `state.estimate`, replaced with it.
        self._file_lists: FileLists = {}
        self._snapshots: tuple[TorrentSnapshot, ...] = ()
        self._refresh_cache = TuiRefreshCache()
        # Set by a mutation, under `_remote_lock`: a limit change reaches
        # no delta at once, so the next refresh reads the library again.
        self._reread_library = False
        # Set by a tracker change: its own reading is minutes apart.
        self.trackers_owed = False
        # Set by a refresh: a save path came in use since the free space was
        # read.
        self.folders_owed = False
        self.state = TuiState()
        # The recorder is not thread-safe: one write or close at a time.
        self._history_lock = threading.Lock()
        self._recorder: HistoryRecorder | None = None
        # The address the recorder files under.
        self._recorder_host: str | None = None
        # "Keep History" as chosen since the start, on or off.
        self._history_choice: bool | None = None
        # What the last tracker read says, for the next history reading.
        self._tracker_facts: (
            tuple[Mapping[str, bool], frozenset[str] | None] | None
        ) = None

    def reset_connection(self, host: str | None) -> None:
        """Point the controller at a freshly (re)configured instance.

        Called both from the first-run setup form and from a
        reconfigure of an already-running TUI. `_host` feeds the status
        snapshot's redacted host label, and a stale one would mislabel
        every later refresh. `_client` is dropped so the next remote
        call reconnects instead of replaying the old instance's
        session -- the same "force a fresh login" `apply_refresh_
        failure` already does on a recoverable failure; harmless at
        first run, where `_client` is still `None`. `_refresh_cache` is
        reset alongside it: a new instance's version strings,
        `sync_maindata` rid and kept library are never valid for the one
        just left, and reusing them would show the previous instance's
        torrents or feed a delta cursor the new connection never issued.
        The rate-history
        window is replaced rather than kept: its samples carry no
        per-source tag, so appending a new instance's throughput after
        a reconfigure would splice two instances into what reads as one
        continuous trace -- unlike every other authoritative `TuiState`
        field, which the next successful refresh already replaces
        wholesale.

        The state goes back to `CONNECTING`, so a refused or invalid
        configuration is tried again, and the snapshot on screen is stale
        until the new instance answers. `HALTED` is left alone.
        """
        self._host = host
        self._client = None
        self._login_refusal = None
        self._login_spent = False
        self._connection_generation += 1
        self._refresh_cache = TuiRefreshCache()
        self.state.categories_available = ()
        self.state.rate_history = RateHistory()
        self.state.peer_traffic = None
        self.state.peers_unread = False
        self.state.history = Reading()
        self.state.history_write = None
        self.state.history_recording = None
        self.state.history_misread = ()
        self.state.history_seen = None
        self.state.changes = Reading()
        self.state.changes_read_at = None
        self.state.journal_failure = None
        self.state.trackers = Reading()
        self.state.space = Reading()
        self.state.free_space = Reading()
        self.state.freed = Reading()
        self.forget_estimate()
        self.state.load = None
        self.state.queue = None
        self._recorder = None
        self._recorder_host = None
        self._tracker_facts = None
        if self.state.connection is not ConnectionState.HALTED:
            self.state.connection = ConnectionState.CONNECTING
            self.state.stale = self.state.status is not None
            self.state.last_error = None

    @property
    def _current_refusal(self) -> QbitAuthenticationError | None:
        """The login refused to the configuration in use, if one was."""
        if self._refusal_generation != self._connection_generation:
            return None
        return self._login_refusal

    @property
    def name(self) -> str | None:
        """The instance reached, `None` for the one the command selects."""
        return self._name

    @property
    def connection_generation(self) -> int:
        """Changes on every `reset_connection`: a result asked for under
        an earlier value belongs to the configuration just left."""
        return self._connection_generation

    @property
    def client_identity(self) -> int:
        """Changes with every client built, a reconnection's included."""
        return self._client_identity

    @property
    def listed_client_identity(self) -> int:
        """The client that read the listing on screen."""
        return self._listed_client_identity

    @property
    def listed_server(self) -> str:
        """Names the server which gave the listing on screen, empty when its
        address does not tell. Reconnecting reads the settings again, and
        they may lead to another one."""
        return self._listed_server

    @property
    def instance_name(self) -> str | None:
        """The configured instance this controller reaches, when named."""
        return self._name

    def mark_halted(self, error: AppError) -> None:
        """Enter the state only a restart leaves, after an internal error."""
        self.state.connection = ConnectionState.HALTED
        self.state.stale = self.state.status is not None
        self.state.last_error = error

    def _refuse_halted(self) -> None:
        if self.state.connection is ConnectionState.HALTED:
            raise QbitConnectionError(HALTED_REFUSAL)

    def _refuse_unlisted(self, client_identity: int) -> None:
        """Refuse a preview read by another client than the one which listed
        what is on screen."""
        listed = self._listed_client_identity
        if listed and client_identity != listed:
            raise QbitConnectionError("the connection changed")

    def _unless_halted(
        self, still_wanted: Callable[[], bool]
    ) -> Callable[[], bool]:
        """`still_wanted`, no once an internal error stopped the TUI."""
        return lambda: (
            still_wanted()
            and self.state.connection is not ConnectionState.HALTED
        )

    def _record_and_apply(
        self,
        client: QbitClient,
        operation: MutationOperation,
        plan: Any,
        apply_fn: Callable[[], object],
        *,
        still_wanted: Callable[[], bool],
        warn: Callable[[str], None] | None = None,
        incomplete: Callable[[], bool] | None = None,
        unanswered: Callable[[], bool] | None = None,
        recorded: Callable[[JournalEntry], None] = lambda entry: None,
    ) -> bool:
        """`record_and_apply` for a change of the TUI. An internal error
        is asked about last, the journal's own reads done. One met later
        stops the writes still to come (`_Haltable`), and the journal keeps
        what was sent."""
        sent = record_and_apply(
            client,
            operation,
            plan,
            apply_fn,
            warn=warn or self._keep_journal_failure,
            incomplete=incomplete,
            unanswered=unanswered,
            still_wanted=self._unless_halted(still_wanted),
            name=self._name,
            recorded=recorded,
        )
        if not sent:
            self._refuse_halted()
        return sent

    @property
    def max_concurrent_remote_operations(self) -> int:
        """High-water mark of simultaneous remote client operations.

        Regression-test instrumentation: must never exceed `1`.
        Incremented/decremented inside `_remote_operation()`, so it
        measures actual overlap rather than merely asserting the lock
        exists.
        """
        return self._max_concurrent_remote

    def requests_held_back(
        self, waiting: Callable[[], bool] | None = None
    ) -> AbstractContextManager[None]:
        """No request of the controller is under way, nor starts, while
        this lasts.

        Worker threads only: it waits for the one under way, which the
        client's own timeout bounds. With `waiting`, that wait ends in
        `TimeoutError` once it returns False.
        """
        return self._remote_turn(waiting)

    @contextmanager
    def _remote_turn(
        self, waiting: Callable[[], bool] | None = None
    ) -> Iterator[None]:
        """Hold `_remote_lock`, after whoever waited first: a read which
        gives it back between two calls would else take it again at once.
        `waiting` as in `_take`."""
        _take(self._next_in_line, waiting)
        try:
            _take(self._remote_lock, waiting)
        finally:
            self._next_in_line.release()
        try:
            yield
        finally:
            self._remote_lock.release()

    @contextmanager
    def _remote_operation(
        self, still_wanted: Callable[[], bool] | None = None
    ) -> Iterator[QbitClient]:
        """Own the qBittorrent client exclusively for one blocking call.

        Yields the (lazily created) client. Worker threads only. The
        in-flight accounting lives inside the lock, so
        `max_concurrent_remote_operations` is an honest measurement of
        overlap, not a restatement of the lock's existence.
        `still_wanted` is asked once the lock is held, before any call.
        """
        with self._remote_turn():
            self._remote_in_flight += 1
            self._max_concurrent_remote = max(
                self._max_concurrent_remote, self._remote_in_flight
            )
            try:
                if still_wanted is not None and not still_wanted():
                    raise _AbandonedReadError
                client = self._ensure_client()
                haltable = _Haltable(
                    client,
                    lambda: self.state.connection is ConnectionState.HALTED,
                )
                try:
                    yield cast(QbitClient, haltable)
                except QbitAuthenticationError as error:
                    # The library signed in again on the open session and
                    # was refused: nothing is owed a login any more.
                    if is_refused_login(error):
                        self._login_refusal = error
                        self._refusal_generation = self._client_generation
                    raise
            finally:
                self._remote_in_flight -= 1

    def _ensure_client(self) -> QbitClient:
        """Lazily create (or reuse) the qBittorrent client.

        Guarded by `_client_lock` so two callers racing to reconnect
        can never both construct a client at once. A blocking caller
        must go through `_remote_operation()` instead of calling this
        directly -- this method only makes construction safe.
        `_client_factory` itself stays `Any`-typed (the third-party
        `qbittorrentapi.Client` carries no usable stubs); `QbitClient`
        is the honest boundary where that external `Any` becomes a
        typed structural contract for every caller inside the TUI.
        """
        with self._client_lock:
            # A login that finishes after `reset_connection` belongs to
            # the old configuration: this call may use it, none after.
            generation = self._connection_generation
            client = (
                self._client if self._client_generation == generation else None
            )
            if client is None:
                refusal = self._current_refusal
                if refusal is not None:
                    raise refusal.with_traceback(None)
                self._refuse_halted()
                try:
                    client = self._client_factory()
                except QbitAuthenticationError as error:
                    # Every path that logs in goes through here: a refused
                    # login (wrong credentials, banned address) is never
                    # sent again until `reset_connection`.
                    self._login_refusal = error
                    self._refusal_generation = generation
                    raise
                self._client, self._client_generation = client, generation
                self._client_identity = next(_CLIENT_IDENTITIES)
            return client

    # -- periodic refresh -------------------------------------------------

    def collect_refresh(self) -> TuiRefreshResult:
        """Perform one periodic refresh's blocking network work only.

        No state mutation -- safe on a background thread: `_refresh_
        cache` is only read here, never written (that happens in
        `apply_refresh_success`, UI-thread only, after this call has
        already returned). Raises unchanged; the caller applies the
        outcome via `apply_refresh_success`/`apply_refresh_failure` on
        the UI thread. Has no opinion on when it's appropriate to call
        (mirrors `refresh()`'s terminal-state guard, but doesn't
        enforce it itself).
        """
        with self._remote_operation() as client:
            # The label is the host of the configuration that built this
            # client: a reconnection may have read another one.
            host = getattr(client, "host", None) or self._host
            cache = self._refresh_cache
            if self._reread_library:
                stale = replace(cache.library, read_at=None)
                cache = replace(cache, library=stale)
            result = collect_tui_refresh(client, host=host, cache=cache)
            self._reread_library = False
            return replace(
                result, client_identity=self._client_identity, host=host
            )

    def apply_refresh_success(self, result: TuiRefreshResult) -> None:
        """Apply a successful periodic refresh. UI-thread only."""
        if self.state.connection is ConnectionState.HALTED:
            return
        self._login_spent = False
        self._raw_torrents = result.raw_torrents
        self._snapshots = result.snapshots
        self._listed_client_identity = result.client_identity
        self._listed_server = address_keys(result.host or "")[0]
        self._refresh_cache = result.cache
        self.state.status = result.status
        self.state.instance_stats = result.instance_stats
        self.state.total_torrents = result.total_torrents
        self.state.connection = ConnectionState.CONNECTED
        self.state.stale = False
        self.state.last_error = None
        self.state.last_successful_refresh = result.status.generated_at
        self.state.load = read_engine_load(
            result.cache.library.server.server_state
        )
        read = self.state.free_space.current
        self.folders_owed = read is not None and bool(
            unread_paths(self._raw_torrents, read)
        )
        self._recompute_visible()
        self.reconcile_selection()

    def collect_instance_lists(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Read the instance-wide category and tag sets. Worker threads
        only, two calls (`torrents_categories()`, `torrents_tags()`).

        Called once per connection and again after a mutation that can
        widen either set (`category_set` with creation, `tag_add`) --
        never on a timer.
        """
        with self._remote_operation() as client:
            categories = known_categories(client)
            tags = known_tags(client)
        return categories, tags

    def apply_instance_lists_success(self, categories: tuple[str, ...]) -> None:
        """Keep the categories of `collect_instance_lists()`. UI thread
        only."""
        self.state.categories_available = categories

    def has_client(self) -> bool:
        """Whether a session is open on the current configuration."""
        return (
            self._client is not None
            and self._client_generation == self._connection_generation
        )

    def switch_alternative_limits(
        self, enabled: bool, still_wanted: Callable[[], bool] | None = None
    ) -> bool | None:
        """Ask for the alternative limits on or off, and return the mode
        read back afterwards. Worker threads only. `None`: nothing was
        sent."""
        self._refuse_halted()

        def wanted() -> bool:
            if still_wanted is not None and not still_wanted():
                raise _AbandonedReadError
            self._refuse_halted()
            return True

        try:
            with self._remote_operation(still_wanted) as client:
                # A limit change reaches no delta at once.
                self._reread_library = True
                set_alternative_mode(client, enabled, still_wanted=wanted)
                return read_transfer_settings(client).alternative_mode
        except _AbandonedReadError:
            return None

    def collect_queue(
        self, still_wanted: Callable[[], bool] | None = None
    ) -> QueueSettings | None:
        """The queue as the preferences have it. Worker threads only.
        `None`: nothing was asked."""
        try:
            with self._remote_operation(still_wanted) as client:
                return read_queue_settings(client)
        except _AbandonedReadError:
            return None

    def apply_queue(self, queue: QueueSettings) -> None:
        self.state.queue = queue

    def read_rss_rule_count(
        self, still_wanted: Callable[[], bool] | None = None
    ) -> int | None:
        """How many RSS rules a backup would hold, `None` if unknown.
        Worker threads only."""
        try:
            with self._remote_operation(still_wanted) as client:
                return count_rss_rules(client)
        except _AbandonedReadError:
            return None

    def write_backup(
        self,
        path: Path,
        still_wanted: Callable[[], bool] = lambda: True,
        *,
        shown_by: int | None = None,
    ) -> Mapping[str, Any] | None:
        """Export the instance to `path`, which must not exist, and return
        the summary of what it holds. Worker threads only. `None`: nothing
        was written.

        With `shown_by`, the `client_identity` of the listing that was on
        screen, a client built since is not read.
        """
        _refuse_destination(path)
        config = (
            load_qbit_config(apply_settings=False)
            if self._name is None
            else load_instance_config(self._name)
        )

        def keep_on(completed: int, total: int) -> None:
            if not still_wanted():
                raise _AbandonedReadError

        try:
            with self._remote_operation(still_wanted) as client:
                if shown_by not in (None, self._client_identity):
                    raise BackupExportError(
                        "The instance reconnected: close this, then reopen."
                    )
                version, api = read_server_versions(client)
                # The file names the instance it was read from, which the
                # configuration may no longer do.
                host = getattr(client, "host", None) or config.host
                exported = export_instance_state(
                    client,
                    replace(config, host=host),
                    qbit_ops_version=__version__,
                    qbittorrent_version=version or "unknown",
                    web_api_version=api or "unknown",
                    on_progress=keep_on,
                )
        except _AbandonedReadError:
            return None
        if not still_wanted():
            return None
        # Asked again: reading a large library takes a while.
        _refuse_destination(path)
        _write_to_the_end(path, exported)
        return exported["summary"]

    def read_restore_preview(
        self, path: Path, still_wanted: Callable[[], bool] = lambda: True
    ) -> RestorePreview | None:
        """What restoring `path` would write. Reads only, on worker threads.
        `None`: no longer wanted."""
        if not os.access(path, os.R_OK):
            raise BackupExportError("The file cannot be read.")
        try:
            export = load_export_file(path)
        except BackupExportError as error:
            # A read that fails may pass: only what was read says what it is.
            raise BackupExportError(
                "The file cannot be read."
                if isinstance(error.__cause__, OSError)
                else "This is not a qbit-ops backup."
            ) from None
        try:
            with self._remote_operation(still_wanted) as client:
                return self._restore_preview(client, export, still_wanted)
        except _AbandonedReadError:
            return None

    def _restore_preview(
        self,
        client: QbitClient,
        export: Mapping[str, Any],
        still_wanted: Callable[[], bool],
    ) -> RestorePreview:
        def keep_on(completed: int, total: int) -> None:
            if not still_wanted():
                raise _AbandonedReadError

        plan = plan_backup_restore(client, dict(export), on_progress=keep_on)
        notes = (
            foretold(MutationOperation.BACKUP_RESTORE, plan)
            if plan.has_changes
            else ()
        )
        return RestorePreview(
            plan,
            export,
            self._client_identity,
            # The address of this client, as the backup was written with its.
            _other_address(export, getattr(client, "host", None) or self._host),
            notes,
        )

    def apply_restore(
        self,
        shown: RestorePreview,
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> RestorePreview | BackupRestoreResult | None:
        """Write what `shown` says, if a new read still says it. Blocking,
        worker threads only.

        A preview: nothing sent, and it is what would be written now.
        `None`: nothing sent, `still_wanted` said no.
        """
        self._refuse_halted()
        try:
            with self._remote_operation(still_wanted) as client:
                fresh = self._restore_preview(
                    client, shown.export, still_wanted
                )
                # A connection opened since is a difference too.
                if fresh != shown:
                    return fresh
                if not still_wanted():
                    return None
                # Set first: a restore failing halfway has still changed
                # things.
                self._reread_library = True
                if fresh.plan.tracker_changes:
                    self.trackers_owed = True
                self.state.journal_failure = None
                done: list[BackupRestoreResult] = []

                def restore() -> None:
                    done.append(
                        apply_backup_restore(
                            client,
                            fresh.plan,
                            still_wanted=self._unless_halted(still_wanted),
                        )
                    )

                self._record_and_apply(
                    client,
                    MutationOperation.BACKUP_RESTORE,
                    fresh.plan,
                    restore,
                    incomplete=lambda: any(
                        bool(result.failures) or result.stopped
                        for result in done
                    ),
                    unanswered=lambda: any(
                        failure.unanswered
                        for result in done
                        for failure in result.failures
                    ),
                    still_wanted=still_wanted,
                )
                return done[0] if done else None
        except _AbandonedReadError:
            return None

    def collect_transfer_rates(
        self, still_wanted: Callable[[], bool] | None = None
    ) -> TransferRates | None:
        """One `transfer_info()` call, and nothing else. Worker threads only.

        The graph's own second-by-second sample. Deliberately *not* the
        periodic refresh: a library read per second to move a trace
        would be an absurd price, and the two numbers this needs are the
        cheapest call qBittorrent offers. `None` when `still_wanted` says
        no: nothing was asked, which is not a failed read.
        """
        try:
            with self._remote_operation(still_wanted) as client:
                return read_transfer_rates(client)
        except _AbandonedReadError:
            return None

    def collect_peer_traffic(
        self, still_wanted: Callable[[], bool] = lambda: True
    ) -> PeerTraffic:
        """Read the peers of the torrents listed last. Worker threads only.

        One `sync_torrent_peers()` call per torrent worth reading, the
        fastest first, each on its own so that a refresh or a sample goes
        out between two. It opens no session, and starts no call after
        `PEER_READ_SECONDS` or once `still_wanted` says no. A torrent that
        cannot be read is left out; it raises when none could.
        """
        readings: list[TorrentTraffic] = []
        failure: Exception | None = None
        answered = False
        deadline = time.monotonic() + PEER_READ_SECONDS
        for torrent_hash in torrents_worth_reading(self._snapshots):
            if time.monotonic() >= deadline:
                break
            try:
                with self._remote_operation(
                    lambda: self.has_client() and still_wanted()
                ) as client:
                    readings += read_torrent_traffic(client, torrent_hash)
            except _AbandonedReadError:
                break
            except Exception as error:
                failure = error
            else:
                answered = True
        if failure is not None and not answered:
            raise failure
        return merge_peer_traffic(readings)

    def apply_peer_traffic(self, traffic: PeerTraffic) -> None:
        """Apply a successful `collect_peer_traffic()`. UI thread only."""
        self.state.peer_traffic, self.state.peers_unread = traffic, False

    def apply_peer_failure(self) -> None:
        """Forget the last countries: their rates are not the current ones.
        UI thread only."""
        self.state.peer_traffic, self.state.peers_unread = None, True

    def forget_peers(self) -> None:
        """Forget the last countries: the peers are no longer read. UI
        thread only."""
        self.state.peer_traffic, self.state.peers_unread = None, False

    # -- what the canvas reads besides the library ----------------------------
    #
    # Each `collect_*` is blocking and safe on a worker thread; its result
    # goes to the `apply_*` of the same name, its failure to
    # `apply_read_failure`, both on the UI thread. None of them logs in.

    def may_read_data(self) -> bool:
        """Whether a session is open, not refused, and listed the library
        on screen."""
        return (
            self.has_client()
            and self._current_refusal is None
            and self._listed_client_identity == self._client_identity
        )

    def collect_trackers(
        self, still_wanted: Callable[[], bool] = lambda: True
    ) -> TrackerReading | None:
        """Every torrent's trackers, each call on its own so that a refresh
        or a sample goes out between two. `None` once `still_wanted` says
        no, and no call starts after that."""

        def wanted() -> bool:
            return self.may_read_data() and still_wanted()

        try:
            reading = read_trackers(partial(self._remote_operation, wanted))
        except _AbandonedReadError:
            return None
        # A lookup abandoned halfway is counted as a failure: that report
        # is nobody's.
        return reading if wanted() else None

    def apply_trackers(self, reading: TrackerReading | None) -> None:
        if reading is None:
            return
        self.state.trackers = Reading(reading)
        self._tracker_facts = (
            reading.answers,
            None if reading.partial else reading.unregistered,
        )

    def collect_free_space(
        self,
        still_wanted: Callable[[], bool] = lambda: True,
        *,
        only_new: bool = False,
    ) -> tuple[DiskFreeSpace, ...] | None:
        """The free space of each save path, as `status` reads it, each path
        on its own. `None` once `still_wanted` says no. `only_new`: the
        figures there are stay, and the paths without one are read."""
        stats = self.state.instance_stats
        kept = self.state.free_space.current if only_new else None

        def wanted() -> bool:
            return self.may_read_data() and still_wanted()

        try:
            disks = read_free_space_lent(
                partial(self._remote_operation, wanted),
                self._raw_torrents,
                api_version=self._refresh_cache.api_version,
                default_path_free=(
                    None if stats is None else stats.free_space_bytes
                ),
                kept=kept or (),
            )
        except _AbandonedReadError:
            return None
        return disks if wanted() else None

    def apply_free_space(self, disks: tuple[DiskFreeSpace, ...] | None) -> None:
        if disks is not None:
            self.state.free_space = Reading(disks)

    def collect_space(self) -> SpaceUsage:
        """The listing on screen by save path: no API call."""
        return build_space_usage(self._raw_torrents)

    def apply_space(self, usage: SpaceUsage) -> None:
        self.state.space = Reading(usage)

    def collect_freed(
        self,
        hashes: tuple[str, ...],
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> tuple[tuple[str, ...], DeleteFilesReport] | None:
        """What deleting `hashes` with their files would free, judged against
        the listing on screen. Reads file lists only, each on its own, and
        deletes nothing. `None` once `still_wanted` says no; the failure that
        stopped the lists is raised."""

        def wanted() -> bool:
            return self.may_read_data() and still_wanted()

        if not wanted():
            return None
        try:
            report = judge_delete_files_lent(
                partial(self._remote_operation, wanted),
                self._raw_torrents,
                hashes,
            )
        except _AbandonedReadError:
            return None
        return (hashes, report) if wanted() else None

    def freed_basis(self, hashes: tuple[str, ...]) -> object:
        """What of the listing a `collect_freed` of `hashes` rests on."""
        return judgement_basis(self._raw_torrents, hashes)

    def apply_freed(
        self, freed: tuple[tuple[str, ...], DeleteFilesReport] | None
    ) -> None:
        if freed is not None:
            self.state.freed = Reading(freed)

    def apply_freed_failure(
        self, hashes: tuple[str, ...], error: Exception
    ) -> None:
        """The failure is about `hashes` alone: others are still to be read."""
        self.apply_read_failure("freed", error)
        self.state.freed_failed = hashes

    def collect_estimate(
        self, now: float, still_wanted: Callable[[], bool] = lambda: True
    ) -> FreedEstimate | None:
        """What a delete of each torrent on screen would free, at `now`, a
        monotonic time. Reads a file list again only once it is old, and
        deletes nothing. `None` once `still_wanted` says no."""

        def wanted() -> bool:
            return self.may_read_data() and still_wanted()

        if not wanted():
            return None
        try:
            estimate = estimate_freed_bytes_lent(
                partial(self._remote_operation, wanted),
                self._raw_torrents,
                self._file_lists,
                now=now,
                keep_for=TRACKERS_SECONDS,
            )
        except _AbandonedReadError:
            return None
        return estimate if wanted() else None

    def apply_estimate(self, estimate: FreedEstimate | None) -> None:
        if estimate is not None:
            self.state.estimate = Reading(estimate)

    def forget_estimate(self) -> None:
        self.state.estimate = Reading()
        self._file_lists = {}

    def collect_changes(self) -> ChangesRead | None:
        """The undo journal of this instance: no API call."""
        client = self._client
        if client is None:
            return None
        # Timed before the read: a change written during it is then later.
        return ChangesRead(time.time(), read_changes(instance_keys(client)))

    def apply_changes(self, read: ChangesRead | None) -> None:
        if read is not None:
            self.state.changes = Reading(read.entries)
            self.state.changes_read_at = read.at

    def collect_history(
        self,
    ) -> tuple[Reading[RecordedHistory], bool, tuple[str, ...], Visit | None]:
        """The history file as it is, whether it is being recorded, the
        settings that are not understood and the last visit of the History
        page: no API call."""
        history: Reading[RecordedHistory] = Reading()
        seen = None
        host = self._recorder_host or self._host
        if host is not None:
            seen = read_visit(host)
            try:
                history = Reading(load_history(history_path(host)))
            except HistoryFileError as error:
                history = history.failed(read_failure(error))
        return (
            history,
            chosen_keep_history() != "off",
            misread_history_choices(),
            seen,
        )

    def apply_history(
        self,
        read: tuple[
            Reading[RecordedHistory], bool, tuple[str, ...], Visit | None
        ],
    ) -> None:
        history, recording, misread, seen = read
        # A write may have landed first, with a newer history.
        if self.state.history.value is None:
            self.state.history = history
        # A choice made while the file was read is newer than what was read.
        chosen = self._history_choice
        self.state.history_recording = recording if chosen is None else chosen
        self.state.history_misread = misread
        if self.state.history_seen is None:
            self.state.history_seen = seen

    def note_history_visit(self, read: Visit) -> None:
        """The History page is left, having shown what was `read`. A source
        it did not read keeps the mark it had."""
        before = self.state.history_seen or Visit()
        visit = Visit(
            *(
                old if new is None else new
                for new, old in zip(read, before, strict=True)
            )
        )
        self.state.history_seen = visit
        host = self._recorder_host or self._host
        if host is not None:
            note_visit(host, visit)

    def choose_history(self, recording: bool) -> None:
        """Take "Keep History" as just saved. A recorder holds the settings
        it was made with: the next reading gets a new one, and the old one
        is dropped unwritten, so turning the history off erases nothing."""
        self._history_choice = recording
        self.state.history_recording = recording
        self.state.history_misread = misread_history_choices()
        self._recorder = None

    def history_job(
        self, result: TuiRefreshResult | None = None
    ) -> Callable[[], tuple[HistoryWrite | None, RecordedHistory | None]]:
        """Show the recorder one reading, on a worker thread: the listing of
        `result`, or an instance that did not answer for `None`.

        A listing read from another address changes the recorder; no
        answer is filed under the address that last gave one.
        """
        address = None if result is None else result.host
        at = datetime.now(UTC) if result is None else result.status.generated_at
        facts = None
        if result is not None:
            facts, self._tracker_facts = self._tracker_facts, None

        def record() -> tuple[HistoryWrite | None, RecordedHistory | None]:
            answers, unregistered = facts if facts else ({}, None)
            reading = library_reading(
                None if result is None else result.raw_torrents,
                at=at,
                tracker_answers=answers,
                snapshots=None if result is None else result.snapshots,
            )
            if unregistered is not None:
                reading = replace(reading, unregistered=unregistered)
            with self._history_lock:
                # `choose_history` may drop it meanwhile, without the lock.
                recorder = self._recorder
                moved = address not in (None, self._recorder_host)
                if moved and recorder is not None:
                    recorder.close()
                    recorder = self._recorder = None
                if recorder is None:
                    # No answer after a new "Keep History" stays filed
                    # under the address that last gave one.
                    self._recorder_host = (
                        address or self._recorder_host or self._host
                    )
                    assert self._recorder_host is not None
                    recorder = self._recorder = recorder_for(
                        self._recorder_host
                    )
                recorder.observe(reading)
                return recorder.outcome, recorder.history

        return record

    @property
    def records_history(self) -> bool:
        """Whether there is an address to keep a history for."""
        return self._host is not None

    def apply_recorded(
        self,
        written: tuple[HistoryWrite | None, RecordedHistory | None],
    ) -> None:
        outcome, history = written
        self.state.history_write = outcome
        if history is not None:
            self.state.history = Reading(history)

    def close_history(self) -> None:
        """Write what the recorder still holds. Worker threads only."""
        with self._history_lock:
            recorder = self._recorder
            if recorder is not None:
                recorder.close()

    def apply_read_failure(self, name: str, error: Exception) -> None:
        """Say why the `name` of the state could not be read."""
        reading: Reading[Any] = getattr(self.state, name)
        setattr(self.state, name, reading.failed(read_failure(error)))

    def open_rate_slot(self) -> int:
        """Advance the graph one second. UI-thread only, zero API calls.

        Called on the timer tick itself, so the column belongs to the
        second that asked for it however long the answer takes.
        """
        return self.state.rate_history.open_slot()

    def settle_rate_sample(self, tick: int, rates: TransferRates) -> bool:
        """Fill the slot `tick` owns. UI-thread only, zero API calls."""
        return self.state.rate_history.settle(
            tick,
            download=rates.download_bytes_per_second,
            upload=rates.upload_bytes_per_second,
        )

    def apply_refresh_failure(self, error: Exception) -> None:
        """Classify and apply a failed periodic refresh. UI-thread only.

        Re-raises unrecognized exceptions for the caller to treat as an
        unexpected internal error -- never silently degraded to
        "unavailable" forever, per
        `qbit_ops.app_services.classify_recoverable_qbit_failure`'s contract.
        """
        if self.state.connection is ConnectionState.HALTED:
            return
        # Read before the failure: not to be dated at a later reading.
        self._tracker_facts = None
        if isinstance(error, ConfigError):
            self.mark_config_failed(
                AppError(
                    category=ErrorCategory.CONFIGURATION,
                    code="configuration_invalid",
                    message=sanitize_tracker_text(describe_config_error(error)),
                )
            )
            return

        failure = classify_recoverable_qbit_failure(error)
        if failure is None:
            raise error
        # Force reconnect (a fresh login) on the next attempt rather than
        # reusing a client that may be in a bad session state. The next
        # connection may not even be the same instance, so the cached
        # version strings, sync_maindata rid and kept library must not
        # survive either -- see `reset_connection`.
        self._client = None
        self._refresh_cache = TuiRefreshCache()
        # A request refused on an open session has not had its login
        # refused yet: one more login decides. Refused again after it,
        # without a success between, it counts as a refused login.
        refused = failure.code == "authentication_failed"
        if refused and self._login_spent:
            self._login_refusal = QbitAuthenticationError(failure.message)
            self._refusal_generation = self._connection_generation
        if not refused:
            self.state.connection = ConnectionState.RECONNECTING
        elif self._current_refusal is None:
            self.state.connection = ConnectionState.SESSION_ENDED
            self._login_spent = True
        else:
            self.state.connection = ConnectionState.AUTH_FAILED
        self.state.stale = self.state.status is not None
        self.state.last_error = AppError(
            category=(
                ErrorCategory.AUTHENTICATION
                if failure.code == "authentication_failed"
                else ErrorCategory.UNAVAILABLE
            ),
            code=failure.code,
            message=failure.message,
        )

    def refresh(self) -> None:
        """Perform one periodic refresh tick synchronously.

        A no-op in a state whose `connection_policy` does not log in. A
        synchronous convenience composing
        `collect_refresh()` and `apply_refresh_success()`/`_failure()`;
        the real TUI never calls this directly, instead running
        `collect_refresh()` on a thread worker and applying the result
        on the UI thread so I/O never blocks the event loop.
        """
        if not connection_policy(self.state.connection).logs_in:
            return

        try:
            result = self.collect_refresh()
        except Exception as error:
            self.apply_refresh_failure(error)
            return

        self.apply_refresh_success(result)

    def mark_config_failed(self, error: AppError) -> None:
        """Enter the configuration-failure state.

        Nothing is sent from it. Each refresh reads the settings again,
        whatever ended the connection, until they can be used.
        """
        self.state.connection = ConnectionState.CONFIG_FAILED
        self.state.last_error = error

    # -- search (always local, no I/O) --------------------------------------

    def set_search(self, text: str) -> int:
        """Apply the shared search engine's `tokens` ladder (tiers 0-5).

        `hash_min_length=1`, `limit=0`. Zero API calls. Returns the number
        of selected hashes hidden and dropped. The selection is
        reconciled live on every keystroke: the invariant holds because
        *every* active tier is monotonic under a forward-typed prefix --
        tier 0 (hash) included, at threshold 1. An empty search skips the
        engine entirely (see `_recompute_visible`): it must show the whole
        corpus, not the empty result the engine itself would return for a
        blank query.

        **`fuzzy` stays out for that reason, not by oversight.** Typing
        `xbuntu` matches nothing until the last character, where fuzzy
        makes a torrent appear -- so a selection dropped at `x` never
        comes back. Measured, and pinned by
        `test_adding_fuzzy_breaks_forward_typing_monotonicity`, which
        also fails the day fuzzy becomes monotone and the ban stops
        being warranted.
        """
        self.state.search = text
        self._recompute_visible()
        return self.reconcile_selection()

    def torrents_matching(self, query: Query) -> frozenset[str]:
        """The torrents of the last refresh every filter of `query` keeps.
        Zero API calls; nothing is assumed of trackers not read."""
        return frozenset(
            key
            for key, matches in self._judged(query.needs_trackers)
            if matches(query)
        )

    def torrents_counts(self, queries: Sequence[Query]) -> list[int]:
        """How many torrents each query keeps, in one pass of the library."""
        counts = [0] * len(queries)
        trackers = any(query.needs_trackers for query in queries)
        for _, matches in self._judged(trackers):
            for number, query in enumerate(queries):
                counts[number] += matches(query)
        return counts

    def _judged(
        self, trackers: bool
    ) -> Iterator[tuple[str, Callable[[Query], bool]]]:
        """Each torrent of the last refresh, and whether a query keeps it.
        Its trackers are left out when no query reads them."""
        reading = self.state.trackers.current
        active = {} if reading is None or not trackers else reading.active
        lost = frozenset() if reading is None else reading.unregistered
        counted = frozenset() if reading is None else reading.counted
        listed = zip(self._raw_torrents, self._snapshots, strict=True)
        # The command's rule, asked once for each list of addresses:
        # the torrents of one tracker mostly announce the same.
        judge = cache(
            lambda urls, host: has_tracker_host(list(urls), host),
        )
        for raw, torrent in listed:
            urls = active.get(torrent.hash)
            has_host = None if urls is None else partial(judge, tuple(urls))
            yield torrent.hash, partial(
                Query.matches,
                torrent=raw,
                has_host=has_host,
                unregistered=torrent.hash in lost,
                seeds_counted=torrent.hash in counted,
            )

    @property
    def library(self) -> tuple[TorrentSnapshot, ...]:
        """Every torrent of the last refresh, no filter applied."""
        return self._snapshots

    # -- multi-selection (always local, no I/O) -----------------------------

    def visible_hashes(self) -> frozenset[str]:
        """The set of full hashes currently visible (post filter/search)."""
        if self.state.visible is None:
            return frozenset()
        return frozenset(torrent.hash for torrent in self.state.visible.matched)

    def toggle_selection(self, torrent_hash: str) -> None:
        """Toggle one torrent's membership in the selection.

        This is the only way a torrent enters `selected_hashes`. Doesn't
        check visibility; the caller must pass an already-known, currently
        visible hash.
        """
        if torrent_hash in self.state.selected_hashes:
            self.state.selected_hashes.discard(torrent_hash)
        else:
            self.state.selected_hashes.add(torrent_hash)

    def clear_selection(self) -> None:
        """Clear the selection entirely. Zero qBittorrent API calls."""
        self.state.selected_hashes = set()

    def reconcile_selection(self) -> int:
        """Drop any selected hash no longer visible. UI-thread only.

        Enforces "selection ⊆ visible". Called after every filter/
        search change and every successful refresh. Returns the number
        of hashes removed, so the caller can notify; `0` (the common
        case) is never itself a reason to.
        """
        visible = self.visible_hashes()
        hidden = self.state.selected_hashes - visible
        if not hidden:
            return 0
        self.state.selected_hashes -= hidden
        return len(hidden)

    def clear_selection_for(self, hashes: Iterable[str]) -> None:
        """Remove exactly `hashes` from the selection.

        Used once a change is done, to clear only the torrents its plan
        actually acted on -- a skipped one is left selected so the
        operator can reconsider it.
        """
        self.state.selected_hashes -= set(hashes)

    # -- bulk actions ---------------------------------------------------

    def collect_aim_read(
        self, *, still_wanted: Callable[[], bool] | None = None
    ) -> FreshTorrentRead:
        """Read the whole library for one preview. Blocking, no mutation.

        Raises unchanged, and without a request when `still_wanted` says
        no once its turn comes.
        """
        with self._remote_operation(still_wanted) as client:
            return FreshTorrentRead(
                torrents=read_torrent_items(client),
                client_identity=self._client_identity,
            )

    def add_category_moves(
        self,
        plan: BulkTorrentActionPlan,
        read: FreshTorrentRead,
        *,
        still_wanted: Callable[[], bool] | None = None,
    ) -> BulkTorrentActionPlan:
        """`plan` with the files a category action moves. Blocking, no
        mutation; no request for any other action.

        Raises as `collect_aim_read` does.
        """
        if plan.action not in ("category_set", "category_clear"):
            return plan
        with self._remote_operation(still_wanted) as client:
            return with_category_moves(client, plan, read.torrents)

    def build_bulk_plan(
        self,
        action: TuiBulkAction,
        torrent_hashes: tuple[str, ...],
        *,
        read: FreshTorrentRead,
        category: str | None = None,
        tags: Sequence[str] = (),
        category_needs_creation: bool = False,
        download_limit: int | None = None,
        upload_limit: int | None = None,
    ) -> BulkTorrentActionPlan:
        """Build a frozen bulk-action plan from a fresh read -- pure.

        `torrent_hashes` must already be an immutable snapshot; this
        method never reads `self.state.selected_hashes` itself, so a
        later selection change can't affect an already-built plan.
        Delegates all skip-reason logic to
        `build_bulk_action_plan_from_snapshot` (the same rule the CLI
        uses) against `read`, never against the listing kept between
        refreshes. The other keyword arguments are the value-action's input
        (`category_set`/`tag_add`/`tag_remove`/`throttle`); every other
        action ignores them.

        `action` is typed `TuiBulkAction`, not the wider
        `TorrentBulkAction` `build_bulk_action_plan_from_snapshot`
        itself accepts (the CLI's engine, which does reach `"delete"`)
        -- so passing `"delete"` here is a Pyright error at every real
        call site. The `_TUI_BULK_ACTIONS` check below is not
        redundant with that: nothing in Python enforces a parameter's
        static type at runtime, so a caller that defeats the checker
        (a `cast`, a future refactor that widens this parameter back)
        would otherwise reach `apply_bulk_torrent_action` ->
        `client.torrents_delete` with no further gate in between --
        the import-only scan in `tests/test_tui_security.py` cannot
        see it, since no import changes when the *value* passed here
        does.
        """
        if action not in _TUI_BULK_ACTIONS:
            raise ValueError(
                f"{action!r} is not a TUI-reachable bulk action -- the "
                "TUI never requests 'delete'."
            )
        return build_bulk_action_plan_from_snapshot(
            read.torrents,
            action,
            torrent_hashes,
            category=category,
            tags=tags,
            category_needs_creation=category_needs_creation,
            download_limit=download_limit,
            upload_limit=upload_limit,
        )

    def apply_bulk_plan(
        self,
        plan: BulkTorrentActionPlan,
        *,
        should_proceed: Callable[[], bool] | None = None,
        recorded: Callable[[JournalEntry], None] = lambda entry: None,
    ) -> bool:
        """Apply an already-frozen plan. Blocking I/O -- safe on a
        background worker thread, never the UI thread.

        Mutates exactly `plan.changes`; never rescans or re-reads
        `selected_hashes`. Returns whether the mutation was actually
        dispatched. `should_proceed` is checked *inside*
        `_remote_operation()`, since a mutation can sit queued behind a
        blocked read for an unbounded time, and asked again right before
        the qBittorrent call, the journal's own reads done. When false:
        nothing is sent, and `False` signals a cancelled-before-dispatch
        outcome.

        Raises `ValueError`, before any call, for a plan whose action
        the TUI never builds (`delete`): the LOW-only boundary holds on
        APPLY too, not only on `build_bulk_plan`.
        """
        if plan.action not in _TUI_BULK_ACTIONS:
            raise ValueError(
                f"{plan.action!r} is not a TUI-reachable bulk action -- the "
                "TUI never applies 'delete'."
            )
        self._refuse_halted()
        with self._remote_operation() as client:
            if should_proceed is not None and not should_proceed():
                return False
            # Set first: a call failing halfway has still changed things.
            self._reread_library = True
            self.state.journal_failure = None
            return self._record_and_apply(
                client,
                MutationOperation(f"torrents_{plan.action}"),
                plan,
                lambda: apply_bulk_torrent_action(client, plan),
                still_wanted=should_proceed or (lambda: True),
                recorded=recorded,
            )

    def collect_action_plans(
        self,
        requests: Sequence[TorrentRequest],
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> FreshActionPlans | None:
        """What `requests` would change, from the library as it is now.
        Blocking, no mutation. `None` once `still_wanted` says no."""
        try:
            read = self.collect_aim_read(still_wanted=still_wanted)
            declared: tuple[str, ...] = ()
            if any(one.create_category for one in requests):
                with self._remote_operation(still_wanted) as client:
                    declared = known_categories(client)
            self._refuse_unlisted(read.client_identity)
            plans = tuple(
                self.add_category_moves(
                    self.build_bulk_plan(
                        one.action,
                        one.hashes,
                        read=read,
                        category=one.category,
                        tags=one.tags,
                        download_limit=one.download_limit,
                        upload_limit=one.upload_limit,
                        category_needs_creation=one.create_category
                        and one.category not in declared,
                    ),
                    read,
                    still_wanted=still_wanted,
                )
                for one in requests
            )
        except _AbandonedReadError:
            return None
        return FreshActionPlans(plans, read.client_identity)

    def apply_action_plans(
        self,
        shown: FreshActionPlans,
        requests: Sequence[TorrentRequest],
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> ActionOutcome | None:
        """Send what `shown` says, if a new read still says it. Blocking,
        worker threads only.

        `None`: nothing sent, `still_wanted` said no, or the preview, the
        listing on screen and this call do not share one client. Raises as
        the read does, with nothing sent.
        """
        self._refuse_halted()

        def proceed() -> bool:
            return still_wanted() and (
                self._client_identity
                == shown.client_identity
                == self._listed_client_identity
            )

        fresh = self.collect_action_plans(requests, proceed)
        if fresh is None or not proceed():
            return None
        if not fresh.says_the_same(shown):
            return ActionOutcome(fresh, differs=True)
        wanted = tuple(plan for plan in fresh.plans if plan.changes)
        entries: list[JournalEntry] = []
        before = 0
        for number, plan in enumerate(wanted):
            try:
                before = len(entries)
                if not self.apply_bulk_plan(
                    plan, should_proceed=proceed, recorded=entries.append
                ):
                    if not number:
                        return None
                    return ActionOutcome(
                        fresh,
                        sent=wanted[:number],
                        left=wanted[number:],
                        entries=tuple(entries),
                    )
            except Exception as error:
                return ActionOutcome(
                    fresh,
                    sent=wanted[:number],
                    left=wanted[number:],
                    error=error,
                    unanswered=went_unanswered(error),
                    entries=tuple(entries),
                )
        last = entries[-1] if len(entries) > before else None
        return ActionOutcome(
            fresh, sent=wanted, recorded=last, entries=tuple(entries)
        )

    def _delete_plan(
        self, torrent_hashes: Sequence[str], *, read: FreshTorrentRead
    ) -> BulkTorrentActionPlan:
        """Pure, as `build_bulk_plan`. Only `apply_delete_plan` may send
        what comes of it."""
        return build_bulk_action_plan_from_snapshot(
            read.torrents, "delete", torrent_hashes
        )

    def collect_delete_plans(
        self,
        torrent_hashes: tuple[str, ...],
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> FreshDeletePlans | None:
        """What deleting `torrent_hashes` would remove, and which of their
        files stay. Blocking, no mutation. `None` once `still_wanted` says
        no, or the client that listed the library is replaced."""
        try:
            read = self.collect_aim_read(still_wanted=still_wanted)
            self._refuse_unlisted(read.client_identity)
            only = self._delete_plan(torrent_hashes, read=read)
            judged = [change.hash for change in only.changes]
            with self._remote_operation(still_wanted) as client:
                if self._client_identity != read.client_identity:
                    return None
                judge = partial(
                    judge_delete_files, client, read.torrents, judged
                )
                kept = judge()
                everything = (
                    judge(delete_shared_files=True) if kept.shared else None
                )
        except _AbandonedReadError:
            return None
        with_files = replace(only, delete_files=True, files=kept)
        shared_too = None
        if everything is not None:
            shared_too = replace(
                with_files, delete_shared_files=True, files=everything
            )
        return FreshDeletePlans(
            torrent_hashes,
            only,
            with_files,
            shared_too,
            read.client_identity,
        )

    def apply_delete_plan(
        self,
        shown: FreshDeletePlans,
        choice: DeleteChoice,
        still_wanted: Callable[[], bool] = lambda: True,
        links_hold: Callable[[], bool] = lambda: True,
    ) -> DeleteOutcome | None:
        """Delete what `shown` says for `choice`, if a new read still says
        it and `links_hold`, asked last, says the same of the links of its
        files. Blocking, worker threads only; `None` as `apply_action_plans`.

        The one path of the TUI that sends a delete.
        """
        self._refuse_halted()

        def proceed() -> bool:
            return still_wanted() and (
                self._client_identity
                == shown.client_identity
                == self._listed_client_identity
            )

        fresh = self.collect_delete_plans(shown.asked, proceed)
        if fresh is None or not proceed():
            return None
        if not fresh.says_the_same(shown):
            return DeleteOutcome(fresh, differs=True)
        plan = fresh.plan_for(choice)
        if plan is None or not plan.changes:
            return None
        if not links_hold():
            return DeleteOutcome(fresh, differs=True)
        applied: list[BulkTorrentActionPlan] = []
        try:
            with self._remote_operation() as client:
                if not proceed():
                    return None

                def send() -> BulkTorrentActionPlan:
                    applied.append(apply_bulk_torrent_action(client, plan))
                    return applied[0]

                # Set first: a call failing halfway has still changed things.
                self._reread_library = True
                self.state.journal_failure = None
                if not self._record_and_apply(
                    client,
                    MutationOperation.TORRENTS_DELETE,
                    plan,
                    send,
                    still_wanted=proceed,
                ):
                    return None
        except Exception as error:
            # Refused before its first call, a delete removed nothing: the
            # refusal is all there is to say of it.
            if not isinstance(error, PartialDeleteError):
                error = _refused_write(error)
            return DeleteOutcome(
                fresh, error=error, unanswered=went_unanswered(error)
            )
        return DeleteOutcome(fresh, applied=applied[0])

    def _keep_journal_failure(self, message: str) -> None:
        self.state.journal_failure = message

    @property
    def journal_failure(self) -> str | None:
        """`state.journal_failure`."""
        return self.state.journal_failure

    # -- adding a torrent -----------------------------------------------------

    def collect_add_plan(
        self, source: str, category: str | None, save_path: str | None
    ) -> FreshAddPlan:
        """What `source` would add, and where. Blocking, no mutation.

        Raises `TorrentImportError` on a bad source, before any request.
        """
        checked = parse_add_source(source)
        with self._remote_operation() as client:
            plan = plan_torrent_add(
                client, (checked,), category=category, save_path=save_path
            )
            return FreshAddPlan(plan, self._client_identity)

    def apply_add_plan(
        self,
        fresh: FreshAddPlan,
        *,
        category: str | None,
        save_path: str | None,
        tags: Sequence[str],
        stopped: bool,
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> AddOutcome | None:
        """Send the one torrent of `fresh`, as `torrents add` does.
        Blocking, worker threads only.

        `None`, and nothing sent, once `still_wanted` says no, or when the
        plan, the listing on screen and this call do not share one client.
        """
        self._refuse_halted()
        outcome: AddOutcome | None = None
        try:
            with self._remote_operation(still_wanted) as client:
                if (
                    self._client_identity != fresh.client_identity
                    or not self.lists_client_of(fresh)
                ):
                    return None

                def apply() -> AddOutcome:
                    nonlocal outcome
                    (outcome,) = apply_torrent_add(
                        client,
                        fresh.plan,
                        category=category,
                        save_path=save_path,
                        tags=tags,
                        stopped=stopped,
                    )
                    return outcome

                self.state.journal_failure = None
                self._record_and_apply(
                    client,
                    MutationOperation.TORRENTS_ADD,
                    fresh.plan,
                    apply,
                    incomplete=lambda: (
                        outcome is not None
                        and outcome.status in ("failed", "pending")
                    ),
                    still_wanted=still_wanted,
                )
                return outcome
        except _AbandonedReadError:
            return None

    def collect_import_plan(
        self,
        source: str,
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> FreshImportPlan | None:
        """What the folder or `.zip` at `source` would add. Blocking, no
        mutation, the disk read before any request. `None` once
        `still_wanted` says no.

        Raises `TorrentImportError` on a source it refuses.
        """

        def between_files() -> None:
            if not still_wanted():
                raise _AbandonedReadError

        try:
            read = read_torrent_import(
                Path(source), between_files=between_files
            )
            with self._remote_operation(still_wanted) as client:
                plan = classify_torrent_import(client, read)
                return FreshImportPlan(plan, self._client_identity)
        except _AbandonedReadError:
            return None

    def apply_import_plan(
        self,
        fresh: FreshImportPlan,
        *,
        category: str | None,
        save_path: str | None,
        tags: Sequence[str],
        stopped: bool,
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> TorrentImportResult | None:
        """Send what `fresh` holds, as `torrents import` does. Blocking,
        worker threads only.

        `None`, and nothing sent, once `still_wanted` says no, or when the
        plan, the listing on screen and this call do not share one client.
        It is asked again before each batch: the result says what was not
        sent.
        """
        self._refuse_halted()
        result: TorrentImportResult | None = None
        try:
            with self._remote_operation(still_wanted) as client:
                if (
                    self._client_identity != fresh.client_identity
                    or not self.lists_client_of(fresh)
                ):
                    return None

                def apply() -> TorrentImportResult:
                    nonlocal result
                    result = apply_torrent_import(
                        client,
                        fresh.plan,
                        category=category,
                        save_path=save_path,
                        tags=tags,
                        paused=stopped,
                        still_wanted=self._unless_halted(still_wanted),
                    )
                    return result

                # Set first: a call failing halfway has still added things.
                self._reread_library = True
                self.state.journal_failure = None
                self._record_and_apply(
                    client,
                    MutationOperation.TORRENTS_IMPORT,
                    fresh.plan,
                    apply,
                    incomplete=lambda: (
                        result is not None
                        and bool(result.failed or result.pending_hashes)
                    ),
                    still_wanted=still_wanted,
                )
                return result
        except _AbandonedReadError:
            return None

    def lists_client_of(
        self,
        fresh: (
            FreshAddPlan | FreshImportPlan | FreshTrackerPlan | FreshUndoPlan
        ),
    ) -> bool:
        """Whether the listing on screen and `fresh` share one client."""
        return fresh.client_identity == self._listed_client_identity

    # -- changing a tracker ---------------------------------------------------

    def collect_tracker_plan(
        self,
        change: TrackerChange,
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> FreshTrackerPlan | None:
        """What `change` would write, from the library as it is now.
        Blocking, no mutation. `None` once `still_wanted` says no.

        Raises as the planner does, on a change it refuses.
        """
        try:
            with self._remote_operation(still_wanted) as client:
                fresh = self._tracker_plan(client, change)
        except _AbandonedReadError:
            return None
        self._refuse_unlisted(fresh.client_identity)
        return fresh

    def _tracker_plan(
        self, client: QbitClient, change: TrackerChange
    ) -> FreshTrackerPlan:
        inspection = select_and_inspect(
            client, SelectionRequest(filters=TorrentFilter())
        )
        bare, elsewhere = 0, 0
        if change.kind == "passkey":
            everywhere = _plan_tracker_change(inspection, change)
            assert isinstance(everywhere, PasskeyReplacementPlan)
            hosts = {
                both[0]
                for one in everywhere.changes
                # An old address is removed where the new one is there.
                for url in (
                    *(old for old, _ in one.stale_urls),
                    *one.remove_urls,
                )
                if (both := compared_and_shown_host(url))
            }
            elsewhere = len(hosts - {change.tracker})
            inspection = _announcing_to(inspection, change.tracker)
        plan = _plan_tracker_change(inspection, change)
        if isinstance(plan, TrackerRemovalPlan):
            announced = {
                one.snapshot.hash: set(one.active_tracker_urls)
                for one in inspection.torrents
            }
            bare = sum(
                announced[one.hash] <= set(one.urls) for one in plan.changes
            )
        notes: tuple[str, ...] = ()
        if plan.changes:
            notes = foretold(_TRACKER_OPERATIONS[type(plan)], plan)
        return FreshTrackerPlan(
            plan, self._client_identity, bare, elsewhere, notes
        )

    def apply_tracker_plan(
        self,
        shown: FreshTrackerPlan,
        change: TrackerChange,
        still_wanted: Callable[[], bool] = lambda: True,
        recorded: Callable[[JournalEntry], None] = lambda entry: None,
    ) -> tuple[bool, FreshTrackerPlan] | None:
        """Write what `shown` says, if a new read still says it. Blocking,
        worker threads only.

        `(False, plan)`: nothing sent, `plan` is what would be written now.
        `None`: nothing sent, `still_wanted` said no, or the preview, the
        listing on screen and this call do not share one client.
        """
        self._refuse_halted()
        try:
            with self._remote_operation(still_wanted) as client:
                if not (
                    self._client_identity
                    == shown.client_identity
                    == self._listed_client_identity
                ):
                    return None
                fresh = self._tracker_plan(client, change)
                if not fresh.says_the_same(shown):
                    return False, fresh
                if not still_wanted():
                    return None
                # Set first: a change failing halfway has still changed
                # things.
                self._reread_library = True
                self.trackers_owed = True
                self.state.journal_failure = None
                sent = self._record_and_apply(
                    client,
                    _TRACKER_OPERATIONS[type(fresh.plan)],
                    fresh.plan,
                    _tracker_apply(client, fresh.plan),
                    still_wanted=still_wanted,
                    recorded=recorded,
                )
                return (True, fresh) if sent else None
        except _AbandonedReadError:
            return None

    # -- undoing a change -----------------------------------------------------

    def collect_undo_plan(self, entry: JournalEntry) -> FreshUndoPlan | str:
        """What undoing `entry` would put back now, or why it cannot be
        undone from this instance. Blocking, nothing sent: an entry with
        nothing left to put back is marked undone in the journal."""
        with self._remote_operation() as client:
            current = reread(entry)
            reason = refusal(current, instance_keys(client))
            if reason is None and current.undone_at is not None:
                reason = ALREADY_UNDONE
            if reason is not None:
                return reason
            assert current.record is not None
            plan = plan_undo(client, current.record)
            # Not written, it is offered again: nothing more is lost.
            mark_if_back(current, plan, lambda _: None)
            return FreshUndoPlan(current, plan, self._client_identity)

    def apply_undo_plan(
        self,
        fresh: FreshUndoPlan,
        *,
        still_wanted: Callable[[], bool] = lambda: True,
    ) -> UndoOutcome | None:
        """Put back what `fresh` shows. Blocking, worker threads only.

        `None`, and nothing sent, once `still_wanted` says no, or when the
        plan, the listing on screen and this call do not share one client.
        """
        self._refuse_halted()
        entry, record = fresh.entry, fresh.entry.record
        assert record is not None
        warnings: list[str] = []
        try:
            with self._remote_operation(still_wanted) as client:
                if (
                    self._client_identity != fresh.client_identity
                    or not self.lists_client_of(fresh)
                ):
                    return None
                current = reread(entry)
                if (
                    current.record != record
                    or current.undone_at is not None
                    or plan_undo(client, record) != fresh.plan
                ):
                    return UndoOutcome(changed=True)
                # Set first: a call failing halfway has still changed things.
                self._reread_library = True
                if any(
                    change.kind in ("run", "tracker")
                    for torrent in fresh.plan.changes
                    for change in torrent.changes
                ):
                    self.trackers_owed = True
                # Asked again there: the reading took time.
                if not self._record_and_apply(
                    client,
                    MutationOperation.UNDO,
                    fresh.plan,
                    partial(apply_undo, client, fresh.plan),
                    warn=warnings.append,
                    still_wanted=still_wanted,
                ):
                    return None
                mark_undone(
                    entry,
                    warnings.append,
                    some_left=bool(fresh.plan.left or fresh.plan.gone),
                )
                return UndoOutcome(
                    warnings=tuple(warnings),
                    changes=ChangesRead(
                        time.time(), read_changes(instance_keys(client))
                    ),
                )
        except _AbandonedReadError:
            return None

    # -- one torrent's detail ----------------------------------------------

    @property
    def listed_torrents(self) -> tuple[Any, ...]:
        """The raw torrents of the kept library, as last listed."""
        return tuple(self._raw_torrents)

    def collect_tracker_details(self, torrent_hash: str) -> Any:
        """Perform the blocking `torrents_trackers()` call only.

        No state mutation -- safe to call from a background thread.
        Returns the raw qBittorrent tracker payload.
        """
        with self._remote_operation() as client:
            return read_torrent_trackers(client, torrent_hash)

    def collect_torrent_detail(
        self, torrent_hash: str
    ) -> tuple[list[dict[str, Any]], tuple[SharedFiles, ...]]:
        """One torrent's trackers, safe to show, and whether other
        torrents use its files. Blocking, no state mutation."""
        listed = self._raw_torrents
        trackers = self.collect_tracker_details(torrent_hash)
        with self._remote_operation() as client:
            files = judge_delete_files(client, listed, (torrent_hash,))
        return get_safe_tracker_details(trackers), files.shared

    # -- internal -----------------------------------------------------------

    def _recompute_visible(self) -> None:
        if self.state.total_torrents is None:
            self.state.visible = None
            return

        filtered = select_torrents_from_items(
            self._raw_torrents,
            TorrentFilter(),
            snapshots=self._snapshots,
        )
        if self.state.search:
            # The moment a query normalizes to blank, the engine itself
            # returns zero hits (correct in the CLI, where that case is
            # refused before any API call) -- so this branch is gated on
            # the raw text, not called unconditionally and trusted to
            # degrade gracefully. See `set_search`'s docstring.
            results = search_snapshots(
                filtered.matched,
                self.state.search,
                mode="tokens",
                hash_min_length=1,
                limit=0,
            )
            matched = tuple(hit.torrent for hit in results.hits)
        else:
            matched = filtered.matched

        # The search engine's own ranking never reaches the table: the
        # operator's chosen sort always wins, applied here regardless of
        # where `matched` came from.
        order = SortOrder()
        matched = sort_torrent_snapshots(matched, order.field, order.direction)
        self.state.visible = replace(filtered, matched=matched)


def _announcing_to(inspection: Inspection, host: str) -> Inspection:
    """`inspection` with the addresses of the tracker `host` only, so that
    a plan made from it writes no other."""
    return replace(
        inspection,
        torrents=tuple(
            replace(
                one,
                raw_trackers=tuple(
                    entry
                    for entry in one.raw_trackers
                    if has_tracker_host(
                        [get_field_as_string(entry, "url")], host
                    )
                ),
            )
            for one in inspection.torrents
        ),
    )


def _plan_tracker_change(
    inspection: Inspection, change: TrackerChange
) -> TrackerPlan:
    """The command's own plan for `change`."""
    if change.kind == "remove":
        return plan_tracker_removal(inspection, change.tracker)
    if change.kind == "passkey":
        return plan_passkey_rotation(
            inspection, change.old_passkey, change.passkey
        )
    target, templated = change.target, PASSKEY_PLACEHOLDER in change.target
    if templated:
        passkey = require_non_blank(
            change.passkey, field_name="the target passkey"
        )
        target = fill_passkey_template(target, passkey)
    if change.kind == "add":
        return plan_tracker_addition(inspection, change.tracker, target)
    return plan_tracker_replacement(
        inspection, change.tracker, target, target_templated=templated
    )


#: The operation the journal and the commands know a tracker plan by.
_TRACKER_OPERATIONS: dict[type[TrackerPlan], MutationOperation] = {
    TrackerReplacementPlan: MutationOperation.TRACKERS_REPLACE,
    TrackerAdditionPlan: MutationOperation.TRACKERS_ADD_IF_PRESENT,
    TrackerRemovalPlan: MutationOperation.TRACKERS_REMOVE,
    PasskeyReplacementPlan: MutationOperation.TRACKERS_REPLACE_PASSKEY,
}


def _tracker_apply(client: QbitClient, plan: TrackerPlan) -> Callable[[], None]:
    """How `plan` is written."""
    match plan:
        case TrackerReplacementPlan():
            return partial(_counted, apply_tracker_replacement, client, plan)
        case TrackerAdditionPlan():
            return partial(_counted, apply_tracker_addition, client, plan)
        case TrackerRemovalPlan():
            return partial(_counted, apply_tracker_removal, client, plan)
        case PasskeyReplacementPlan():
            # Its own failure says how far it went.
            return partial(apply_tracker_passkey_replacement, client, plan)
    assert_never(plan)


def _counted[
    Plan: (TrackerReplacementPlan, TrackerAdditionPlan, TrackerRemovalPlan)
](
    apply: Callable[[QbitClient, Plan], None],
    client: QbitClient,
    plan: Plan,
) -> None:
    """Write `plan` one torrent at a time, so a failure says how many are
    done."""
    for done, change in enumerate(plan.changes):
        try:
            apply(client, replace(plan, changes=(change,)))
        except RuntimeError as error:
            total = len(plan.changes)
            said = f"{done} of {total} torrent(s) done before this one."
            # The same cause: it tells whether the call may still be done.
            raise RuntimeError(f"{said} {error}") from error.__cause__


def note_last_backup(controller: TuiController) -> None:
    """Keep that this instance was just backed up, filed as its history is."""
    host = controller._recorder_host or controller._host
    if host is not None:
        note_backup(host, int(time.time()))


def last_backup(controller: TuiController) -> datetime | None:
    """When this instance was last backed up, `None` when not known."""
    host = controller._recorder_host or controller._host
    at = None if host is None else read_backup(host)
    return None if at is None else datetime.fromtimestamp(at, UTC)

"""Interface-independent application services shared by the CLI and TUI.

Kept free of Typer, Rich, and Textual so both interfaces can create a
qBittorrent client, classify its failures, and collect a one-fetch
refresh snapshot without importing each other's presentation layer.
See docs/ARCHITECTURE.md for why this stays at the package root
instead of moving into `features/` or `shared/`.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from typing import Any

from qbit_core.config import QbitConfig
from qbit_core.features.history import LibraryReading, library_reading
from qbit_core.features.status import (
    LIBRARY_REREAD_SECONDS,
    InstanceStats,
    LibraryCache,
    StatusSnapshot,
    build_status_snapshot_from_data,
    collect_library_delta,
    redact_host,
)
from qbit_core.features.tracker_status import (
    LentTrackerReads,
    TrackerStatusReport,
    collect_tracker_status,
)
from qbit_core.qbit.client import (
    RecoverableFailure,
    classify_recoverable_qbit_failure,
    keep_answers_plain,
)
from qbit_core.qbit.client import create_qbit_client as _create_qbit_client
from qbit_core.qbit.fields import get_optional_int
from qbit_core.shared.selection import TorrentFilter
from qbit_core.shared.torrent_states import (
    TorrentSnapshot,
    build_torrent_snapshot,
)
from qbit_ops.config import load_qbit_config, with_password

__all__ = [
    "bounded_clients",
    "create_qbit_client",
    "RecoverableFailure",
    "classify_recoverable_qbit_failure",
    "TuiRefreshCache",
    "TuiRefreshResult",
    "collect_tui_refresh",
    "read_for_history",
    "tracker_answers",
]


_bounds = threading.local()


@contextmanager
def bounded_clients(
    *, send_while: Callable[[], bool], sign_in_timeout: float | None
) -> Iterator[None]:
    """Within the block, the clients this thread creates keep to these, as
    `qbit_core.qbit.client.create_qbit_client` takes them."""
    _bounds.given = {
        "send_while": send_while,
        "sign_in_timeout": sign_in_timeout,
    }
    try:
        yield
    finally:
        del _bounds.given


def create_qbit_client(
    config: QbitConfig | None = None, *, request_timeout: float | None = None
) -> Any:
    """CLI/TUI entry point: load `.env` config, then delegate to
    `qbit_core.qbit.client.create_qbit_client(config)`.

    A caller that shows the host passes the `config` it read it from.
    """
    bound: dict[str, Any] = dict(getattr(_bounds, "given", {}))
    if request_timeout is not None:
        bound["request_timeout"] = request_timeout
    client = _create_qbit_client(
        with_password(config or load_qbit_config()), **bound
    )
    keep_answers_plain(client)
    return client


def tracker_answers(
    report: TrackerStatusReport, listed: LibraryReading
) -> dict[str, bool]:
    """Whether each tracker host of `listed` answers, for its history. A
    `False` is kept only when every torrent was read: one left unread may
    have had a reply."""
    hosts = {host for each in listed.torrents or () for host in each.trackers}
    partial = bool(report.unread_torrents or report.collection_errors)
    return {
        tracker.identity: tracker.answering
        for tracker in report.trackers
        if tracker.answering is not None
        and tracker.identity in hosts
        and (tracker.answering or not partial)
    }


def read_for_history(client: Any) -> LibraryReading:
    """The library as its history keeps it, in one `torrents_info()`.

    A server that does not list the trackers with the library is not asked
    torrent by torrent: which of them answer stays unknown.
    """
    reads = LentTrackerReads(lambda: nullcontext(client))
    report = collect_tracker_status(reads, TorrentFilter(), max_lookups=0)
    listed = library_reading(reads.listed, at=report.generated_at)
    return replace(
        listed,
        tracker_answers=tracker_answers(report, listed),
        unregistered=None if report.unread_torrents else listed.unregistered,
    )


@dataclass(frozen=True)
class TuiRefreshCache:
    """Cross-cycle state `collect_tui_refresh` reuses on the same
    connection instead of re-fetching it every cycle.

    `qbittorrent_version`/`api_version` are asked again every
    `LIBRARY_REREAD_SECONDS`: a server updated between two cycles breaks
    no request. `library` is the kept torrent list and its
    `sync_maindata` cursor -- see `LibraryCache`.

    Empty (`TuiRefreshCache()`, the default) is the only correct value
    on the first refresh after a (re)connection: `None` versions force a
    real fetch, and an empty `library` a complete read. A caller must
    throw this away -- not reuse it -- across a reconnection, since it
    may target a different instance; see
    `qbit_ops.tui.state.TuiController.reset_connection` and
    `.apply_refresh_failure`.

    `snapshots` holds the one built from each torrent of `library`.
    """

    qbittorrent_version: str | None = None
    api_version: str | None = None
    versions_read_at: float | None = None
    library: LibraryCache = field(default_factory=LibraryCache)
    snapshots: dict[str, TorrentSnapshot] = field(default_factory=dict)


@dataclass(frozen=True)
class TuiRefreshResult:
    """One TUI periodic refresh's collected data.

    `raw_torrents` is the library as `LibraryCache` holds it, carried
    raw on purpose: the controller re-applies a `TorrentFilter` in
    memory without a second API call, and the composable filters read
    raw fields (`save_path`, `private`, and the raw-named `added_on`)
    that `TorrentSnapshot` does not expose under that name or type. It
    is for display only: a mutation preview reads the library again.

    `snapshots` is `raw_torrents` built once, in the same order, for
    every reader of the cycle.

    `total_torrents` is the instance-wide count the Overview shows --
    kept as a plain integer rather than an unfiltered `Selection`, for
    a number and a null check.

    `cache` is this cycle's `TuiRefreshCache`, to pass into the next
    `collect_tui_refresh` call on the same connection.
    """

    status: StatusSnapshot
    instance_stats: InstanceStats
    total_torrents: int
    raw_torrents: list[Any]
    snapshots: tuple[TorrentSnapshot, ...]
    cache: TuiRefreshCache
    client_identity: int = 0
    """Which of the controller's clients read this."""

    host: str | None = field(default=None, repr=False)
    """The configured address its client reads, which may carry
    credentials: what its history is filed under."""


def _read_version(client: Any, name: str) -> str | None:
    """A version, unknown when the server writes it in another form.

    A page in its place, a refusal or a lost connection raises.
    """
    try:
        raw = getattr(client, name, lambda: None)()
    except Exception as error:
        # Set by the client on such a text alone.
        if not getattr(error, "unexpected_version", False):
            raise
        return None
    return None if raw is None else str(raw)


def _library_snapshots(
    library: LibraryCache, cache: TuiRefreshCache
) -> dict[str, TorrentSnapshot]:
    """The snapshot of each torrent of `library`, by hash and in its order.

    One is built again only for a new object: a delta never writes into a
    torrent, it replaces the ones it changes.
    """
    before, built = cache.library.torrents, cache.snapshots
    return {
        torrent_hash: (
            built[torrent_hash]
            if torrent_hash in built and before.get(torrent_hash) is torrent
            else build_torrent_snapshot(torrent)
        )
        for torrent_hash, torrent in library.torrents.items()
    }


def collect_tui_refresh(
    client: Any,
    *,
    host: str | None = None,
    cache: TuiRefreshCache | None = None,
) -> TuiRefreshResult:
    """Collect one refresh cycle.

    Five API calls (`app_version`, `app_web_api_version`,
    `transfer_info`, `sync_maindata`, `torrents_info`, each once) on the
    first call after a (re)connection -- i.e. when `cache` is `None` or
    empty. Two calls on a later cycle on the same connection,
    `transfer_info` and a `sync_maindata` delta, plus `torrents_info`
    when `collect_library_delta` reads the library again, both version
    calls once their answers are `LIBRARY_REREAD_SECONDS` old, and each
    that has not yet returned a readable version. The one kept library
    feeds both the status counters and the unfiltered selection. Raises
    unchanged; callers classify via `classify_recoverable_qbit_failure`.
    """
    cache = cache if cache is not None else TuiRefreshCache()
    now, asked_at = time.monotonic(), cache.versions_read_at
    if asked_at is None or now - asked_at >= LIBRARY_REREAD_SECONDS:
        cache = replace(
            cache,
            qbittorrent_version=None,
            api_version=None,
            versions_read_at=now,
        )

    qbittorrent_version = cache.qbittorrent_version
    if qbittorrent_version is None:
        qbittorrent_version = _read_version(client, "app_version")

    api_version = cache.api_version
    if api_version is None:
        api_version = _read_version(client, "app_web_api_version")

    transfer_info_data = client.transfer_info()
    # Never the raw host: it may carry credentials.
    instance_stats, library = collect_library_delta(
        client,
        instance_id=redact_host(host) if host else None,
        cache=cache.library,
    )
    torrents = list(library.torrents.values())
    kept_snapshots = _library_snapshots(library, cache)
    snapshots = tuple(kept_snapshots.values())

    status = build_status_snapshot_from_data(
        qbittorrent_version=qbittorrent_version,
        api_version=api_version,
        transfer_info_data=transfer_info_data,
        torrents=torrents,
        host=host,
        snapshots=snapshots,
    )
    wasted = get_optional_int(
        library.server.server_state, "total_wasted_session"
    )
    if wasted is not None and wasted >= 0:
        status = replace(status, total_wasted_session=wasted)

    return TuiRefreshResult(
        status=status,
        instance_stats=instance_stats,
        total_torrents=len(torrents),
        raw_torrents=torrents,
        snapshots=snapshots,
        cache=TuiRefreshCache(
            qbittorrent_version=qbittorrent_version,
            api_version=api_version,
            versions_read_at=cache.versions_read_at,
            library=library,
            snapshots=kept_snapshots,
        ),
    )

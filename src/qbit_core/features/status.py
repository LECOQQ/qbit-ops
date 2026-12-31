"""Collect and represent a qBittorrent instance status snapshot.

This module is the status "service": callable without Typer and
without Rich so the CLI's `--watch` loop and the TUI can both reuse it
without pulling in presentation concerns.
"""

from __future__ import annotations

import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

from qbit_core.config import HOST_VARIABLE
from qbit_core.errors import QbitCoreError
from qbit_core.features.space import (
    FREE_SPACE_SECONDS,
    DiskFreeSpace,
    disk_path,
    read_free_space,
    reads_any_path,
)
from qbit_core.qbit.address import AT_SIGN, split_host
from qbit_core.qbit.fields import (
    get_field,
    get_field_as_int,
    get_field_as_string,
    get_optional_bool,
    get_optional_float,
    get_optional_int,
    get_transfer_rates,
)
from qbit_core.shared.torrent_states import (
    TorrentSnapshot,
    TorrentStateGroup,
    build_torrent_snapshot,
    classify_torrent_direction,
    classify_torrent_state,
    is_completed_torrent,
    is_stalled_up_without_network_load,
)

__all__ = [
    "EngineLoad",
    "Health",
    "InstanceStats",
    "LIBRARY_REREAD_SECONDS",
    "LibraryCache",
    "QueueSettings",
    "ServerStateCache",
    "StatusGlance",
    "StatusSnapshot",
    "TransferRates",
    "UnreadableStatusError",
    "build_status_snapshot_from_data",
    "build_unavailable_snapshot",
    "collect_instance_stats",
    "collect_instance_stats_delta",
    "collect_library_delta",
    "collect_status_snapshot",
    "collect_watched_status",
    "read_engine_load",
    "read_queue_settings",
    "read_server_versions",
    "read_status_glance",
    "read_transfer_rates",
    "redact_host",
    "shown_host",
    "snapshot_to_csv_rows",
    "snapshot_to_json_dict",
    "status_exit_code",
    "watch_status",
]

SCHEMA_VERSION = "1"


class Health(StrEnum):
    """Represent the overall operational health of a status snapshot."""

    HEALTHY = "healthy"
    WARNING = "warning"
    CRITICAL = "critical"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class TransferCounts:
    """Count torrents grouped by activity state."""

    total: int
    downloading: int
    seeding: int
    completed: int
    stalled: int
    checking: int
    errored: int
    unknown: int


@dataclass(frozen=True)
class TransferRates:
    """Report current global transfer speeds."""

    download_bytes_per_second: int
    upload_bytes_per_second: int


@dataclass(frozen=True)
class InstanceStats:
    """One `sync_maindata()['server_state']` reduced to the values a
    dashboard shows, distinct from `TransferRates` (current speed) --
    not derived from `transfer_info()`. `instance_id` is whatever the
    caller passes; this module only carries it.

    Three fields carry a value qBittorrent encodes as a marker rather
    than a measure, and each keeps `None` for "unknown" instead of a
    fabricated number a formatter would happily print:

    - `all_time_ratio`: `None`, never a fabricated `0.0`/`-1`.
    - `free_space_bytes`: `None` for any negative value. `-1` is a
      plain `int` on the wire, so an ordinary byte formatter renders
      it as "-1 B" without complaint.
    - `connection_status`: `None` when unreported. `firewalled` is a
      degraded success, not a failure, and must not read as connected.

    `download_rate_limit`/`upload_rate_limit` stay plain `int`: `0` is
    qBittorrent's encoding for "no limit", a real value rather than a
    missing one.
    """

    instance_id: str | None
    all_time_downloaded_bytes: int
    all_time_uploaded_bytes: int
    all_time_ratio: float | None
    connected_peers: int
    session_downloaded_bytes: int = 0
    session_uploaded_bytes: int = 0
    dht_nodes: int = 0
    download_rate_limit: int = 0
    upload_rate_limit: int = 0
    alternative_limits_enabled: bool = False
    free_space_bytes: int | None = None
    queueing_enabled: bool = False
    connection_status: str | None = None


# The only keys a kept `server_state` holds, whatever else a server sends:
# the instance stats' and the status's session and load figures.
_SERVER_STATE_KEYS = (
    "alltime_dl",
    "alltime_ul",
    "connection_status",
    "dht_nodes",
    "dl_info_data",
    "dl_rate_limit",
    "free_space_on_disk",
    "global_ratio",
    "queued_tracker_announces",
    "queueing",
    "request_latency",
    "total_peer_connections",
    "total_wasted_session",
    "up_info_data",
    "up_rate_limit",
    "use_alt_speed_limits",
)


@dataclass(frozen=True)
class EngineLoad:
    """What waits on qBittorrent's trackers and disks, from Web API 2.16.0.

    `None` when unreported.
    - `queued_tracker_announces`: HTTP tracker announces waiting for a
      connection slot.
    - `request_latency_microseconds`: libtorrent's moving average of the
      time to read from disk a block a peer asked for.
    """

    queued_tracker_announces: int | None = None
    request_latency_microseconds: int | None = None


def read_engine_load(server_state: Any) -> EngineLoad:
    """`EngineLoad` from `sync_maindata()`'s `server_state`, zero API calls
    itself. A negative value is unknown."""
    queued = get_optional_int(server_state, "queued_tracker_announces")
    latency = get_optional_int(server_state, "request_latency")
    return EngineLoad(
        queued_tracker_announces=(
            None if queued is None or queued < 0 else queued
        ),
        request_latency_microseconds=(
            None if latency is None or latency < 0 else latency
        ),
    )


@dataclass(frozen=True)
class QueueSettings:
    """What the preferences say of the queue, `None` when unreported. A
    negative limit is no limit."""

    enabled: bool | None = None
    active_downloads: int | None = None
    active_uploads: int | None = None


def read_queue_settings(client: Any) -> QueueSettings:
    """The queue as the preferences have it. One `app_preferences()` call."""
    preferences = client.app_preferences()
    return QueueSettings(
        enabled=get_optional_bool(preferences, "queueing_enabled"),
        active_downloads=get_optional_int(preferences, "max_active_downloads"),
        active_uploads=get_optional_int(preferences, "max_active_uploads"),
    )


def build_instance_stats_from_server_state(
    server_state: Mapping[str, Any],
    *,
    instance_id: str | None = None,
) -> InstanceStats:
    """Build `InstanceStats` from `sync_maindata()`'s `server_state`, zero
    API calls itself. `global_ratio` (`-1`/unparsable) normalizes to
    `None`."""
    ratio = get_optional_float(server_state, "global_ratio")
    if ratio is not None and ratio < 0:
        ratio = None

    return InstanceStats(
        instance_id=instance_id,
        all_time_downloaded_bytes=get_field_as_int(server_state, "alltime_dl"),
        all_time_uploaded_bytes=get_field_as_int(server_state, "alltime_ul"),
        all_time_ratio=ratio,
        connected_peers=get_field_as_int(
            server_state, "total_peer_connections"
        ),
        session_downloaded_bytes=get_field_as_int(server_state, "dl_info_data"),
        session_uploaded_bytes=get_field_as_int(server_state, "up_info_data"),
        dht_nodes=get_field_as_int(server_state, "dht_nodes"),
        download_rate_limit=get_field_as_int(server_state, "dl_rate_limit"),
        upload_rate_limit=get_field_as_int(server_state, "up_rate_limit"),
        alternative_limits_enabled=bool(
            get_optional_bool(server_state, "use_alt_speed_limits")
        ),
        free_space_bytes=_free_space_or_none(server_state),
        queueing_enabled=bool(get_optional_bool(server_state, "queueing")),
        connection_status=(
            get_field_as_string(server_state, "connection_status") or None
        ),
    )


def _free_space_or_none(server_state: Mapping[str, Any]) -> int | None:
    """`free_space_on_disk` as a real byte count, or `None` when unknown.

    Negative is qBittorrent's "could not determine" marker, and it is an
    ordinary `int` on the wire -- so it has to be rejected here rather
    than left for a byte formatter that would print "-1 B".
    """
    free_space = get_optional_int(server_state, "free_space_on_disk")
    if free_space is None or free_space < 0:
        return None
    return free_space


def collect_instance_stats(
    client: Any,
    *,
    instance_id: str | None = None,
) -> InstanceStats:
    """One `sync_maindata()` call; only its `server_state` is used."""
    maindata = client.sync_maindata()
    server_state = get_field(maindata, "server_state", {})
    return build_instance_stats_from_server_state(
        server_state, instance_id=instance_id
    )


@dataclass(frozen=True)
class ServerStateCache:
    """Carries a `sync_maindata()` delta cursor across refresh cycles on
    the same connection.

    `rid=0` (the default) means "no prior cursor": qBittorrent always
    answers a `rid=0` request with a full `server_state`, which is the
    correct request on the first cycle after a (re)connection. Once a
    nonzero `rid` has been echoed back, requesting it again returns only
    the `server_state` keys that changed since -- so `server_state` here
    holds every key the stats read, as merged so far, and must be threaded
    back into the next call via `collect_instance_stats_delta`.
    """

    rid: int = 0
    server_state: Mapping[str, Any] = field(default_factory=dict)


def collect_instance_stats_delta(
    client: Any,
    *,
    instance_id: str | None = None,
    cache: ServerStateCache | None = None,
) -> tuple[InstanceStats, ServerStateCache]:
    """One `sync_maindata(rid=cache.rid)` call, merged onto
    `cache.server_state`.

    Built for a caller that repeats this every cycle on the same
    connection: once `cache` carries a real `rid`, qBittorrent answers
    with only the `server_state` keys that changed, not the whole payload
    -- see `ServerStateCache`. A missing/default `cache` behaves exactly
    like `collect_instance_stats`. Returns the stats plus the cache to
    pass into the next cycle.
    """
    cache = cache if cache is not None else ServerStateCache()
    maindata = client.sync_maindata(rid=cache.rid)
    return _merge_server_state(maindata, cache, instance_id=instance_id)


def _merge_server_state(
    maindata: Any, cache: ServerStateCache, *, instance_id: str | None
) -> tuple[InstanceStats, ServerStateCache]:
    delta_state = get_field(maindata, "server_state", {})
    if not isinstance(delta_state, Mapping):
        delta_state = {}
    merged_state: dict[str, Any] = {
        **cache.server_state,
        **{k: delta_state[k] for k in _SERVER_STATE_KEYS if k in delta_state},
    }
    new_rid = get_field_as_int(maindata, "rid")
    stats = build_instance_stats_from_server_state(
        merged_state, instance_id=instance_id
    )
    return stats, ServerStateCache(rid=new_rid, server_state=merged_state)


# A removal can be lost on a shared session, and a rename, a speed limit or
# a tracker edit can reach no delta: this bounds how long the kept library
# shows it.
LIBRARY_REREAD_SECONDS = 60.0


@dataclass(frozen=True)
class LibraryCache:
    """One connection's library, kept from its `sync_maindata` deltas.

    For display only: a removed torrent or an old state may linger, so a
    mutation is never planned from it. A caller drops it with the
    connection, and after a failed refresh.
    """

    server: ServerStateCache = field(default_factory=ServerStateCache)
    torrents: Mapping[str, Any] = field(default_factory=dict)
    read_at: float | None = None
    # Set by `collect_watched_status` once its session proved shared.
    shared: bool = False
    # What it last read of the disks, and when.
    disks: tuple[DiskFreeSpace, ...] = ()
    disks_read_at: float | None = None


def collect_library_delta(
    client: Any,
    *,
    instance_id: str | None = None,
    cache: LibraryCache | None = None,
    now: float | None = None,
) -> tuple[InstanceStats, LibraryCache]:
    """Bring the kept library up to date with one `sync_maindata` call.

    `torrents_info()` replaces the whole library instead when there is
    none yet, when the server answers `full_update` (first cycle, another
    client on the same session, restart) or a delta of the wrong shape,
    and every `LIBRARY_REREAD_SECONDS`. A full `sync_maindata` is not a
    fresh read: it returns the server's own snapshot. `now` is a monotonic
    reading.
    """
    cache = cache if cache is not None else LibraryCache()
    now = time.monotonic() if now is None else now
    maindata = client.sync_maindata(rid=cache.server.rid)
    stats, server = _merge_server_state(
        maindata, cache.server, instance_id=instance_id
    )
    read_at = cache.read_at
    torrents = None
    if not (
        read_at is None
        or get_field(maindata, "full_update", False)
        or now - read_at >= LIBRARY_REREAD_SECONDS
    ):
        torrents = _apply_torrent_delta(cache.torrents, maindata)
    if torrents is None:
        torrents, read_at = _read_library(client), now
    return stats, LibraryCache(server, torrents, read_at)


def _collect_synced_library(
    client: Any, cache: LibraryCache, now: float
) -> LibraryCache:
    """The kept library for a caller showing no name, limit or tracker:
    from `sync_maindata` alone, or from `torrents_info()` alone once the
    session proved shared.

    A full answer that was not asked for says the server no longer holds
    this client's cursor: another client uses the session, or the session
    is new (a new login after a 403). Either way the
    cache calls it `shared`. Every answer may then be a full one, heavier
    than `torrents_info()` since it also lists trackers, categories and
    tags, so `sync_maindata` is left alone until the next reread asks for
    `rid=0` and the deltas are tried again.
    """
    read_at = cache.read_at
    reread = read_at is None or now - read_at >= LIBRARY_REREAD_SECONDS
    if cache.shared and not reread:
        return replace(cache, torrents=_read_library(client))
    rid = 0 if reread else cache.server.rid
    maindata = client.sync_maindata(rid=rid)
    _, server = _merge_server_state(maindata, cache.server, instance_id=None)
    full = bool(get_field(maindata, "full_update", False))
    if reread or full:
        torrents, read_at = _apply_torrent_delta({}, maindata), now
    else:
        torrents = _apply_torrent_delta(cache.torrents, maindata)
    if torrents is None:
        torrents, read_at = _read_library(client), now
    return LibraryCache(server, torrents, read_at, shared=full and rid != 0)


def _read_library(client: Any) -> dict[str, Any]:
    return {
        get_field(torrent, "hash", ""): torrent
        for torrent in client.torrents_info()
    }


def _apply_torrent_delta(
    kept: Mapping[str, Any], maindata: Any
) -> dict[str, Any] | None:
    """Merge one delta into a copy: `kept` and its items are not touched.
    `None` for a delta of the wrong shape, to be read as no delta."""
    changed = get_field(maindata, "torrents", {})
    removed = get_field(maindata, "torrents_removed", [])
    if not (
        isinstance(changed, Mapping)
        and all(isinstance(fields, Mapping) for fields in changed.values())
        and isinstance(removed, list)
        and all(isinstance(torrent_hash, str) for torrent_hash in removed)
    ):
        return None
    torrents = dict(kept)
    for torrent_hash in removed:
        torrents.pop(torrent_hash, None)
    for torrent_hash, fields in changed.items():
        torrents[torrent_hash] = {
            **torrents.get(torrent_hash, {}),
            **fields,
            "hash": torrent_hash,
        }
    return torrents


@dataclass(frozen=True)
class StatusAlert:
    """Describe one condition worth surfacing to an operator."""

    code: str
    severity: Health
    message: str
    count: int | None = None


@dataclass(frozen=True)
class StatusSnapshot:
    """Represent one point-in-time qBittorrent status snapshot."""

    schema_version: str
    generated_at: datetime
    health: Health
    connected: bool
    host: str | None
    qbittorrent_version: str | None
    api_version: str | None
    counts: TransferCounts
    rates: TransferRates
    alerts: tuple[StatusAlert, ...]
    # Only the synced library's `server_state` carries it.
    total_wasted_session: int | None = None
    # Empty where the collector does not read free space.
    disks: tuple[DiskFreeSpace, ...] = ()
    # Only the synced library's `server_state` carries it.
    load: EngineLoad = EngineLoad()


def collect_status_snapshot(
    client: Any,
    *,
    host: str | None = None,
    with_disks: bool = False,
) -> StatusSnapshot:
    """Collect a status snapshot using a bounded number of API calls.

    Performs exactly four calls regardless of torrent count:
    `app_version()`, `app_web_api_version()`, `transfer_info()`, and
    `torrents_info()`. It never calls `torrents_trackers()`, so it does
    not introduce an N+1 pattern against the torrent list. `with_disks`
    adds the calls of `read_free_space`.
    """
    qbittorrent_version = _get_optional_value(client, "app_version")
    api_version = _get_optional_value(client, "app_web_api_version")
    transfer_info_data = client.transfer_info()
    torrents = list(client.torrents_info())

    snapshot = build_status_snapshot_from_data(
        qbittorrent_version=qbittorrent_version,
        api_version=api_version,
        transfer_info_data=transfer_info_data,
        torrents=torrents,
        host=host,
    )
    if not with_disks:
        return snapshot
    disks = read_free_space(
        client, torrents, api_version=api_version, default_path_free=None
    )
    return replace(snapshot, disks=disks)


@dataclass(frozen=True)
class StatusGlance:
    """What a one-line status shows: `active` torrents are those moving
    data now."""

    health: Health
    rates: TransferRates
    active: int
    errored: int


class UnreadableStatusError(QbitCoreError):
    """An answer `read_status_glance` cannot read a status from."""


def read_status_glance(client: Any) -> StatusGlance:
    """One `sync_maindata()` call: global rates and torrents together.

    Raises `UnreadableStatusError` for an answer without two readable global
    rates or with torrents of the wrong shape, so that neither an unread rate
    nor an unread library shows as zero.
    """
    maindata = client.sync_maindata()
    server_state = get_field(maindata, "server_state", None)
    download = get_optional_int(server_state, "dl_info_speed")
    upload = get_optional_int(server_state, "up_info_speed")
    library = _apply_torrent_delta({}, maindata)
    if (
        library is None
        or download is None
        or upload is None
        or min(download, upload) < 0
    ):
        raise UnreadableStatusError(
            "sync_maindata() answered without a status."
        )

    torrents = list(library.values())
    snapshots = [build_torrent_snapshot(torrent) for torrent in torrents]
    counts, _, unexplained_stalled = _count_torrents(torrents, snapshots)
    return StatusGlance(
        health=_compute_health(counts, unexplained_stalled),
        rates=TransferRates(
            download_bytes_per_second=download,
            upload_bytes_per_second=upload,
        ),
        active=sum(
            snapshot.download_rate > 0 or snapshot.upload_rate > 0
            for snapshot in snapshots
        ),
        errored=counts.errored,
    )


def collect_watched_status(
    client: Any,
    *,
    host: str | None = None,
    cache: LibraryCache | None = None,
    now: float | None = None,
    list_alone: bool = False,
) -> tuple[StatusSnapshot, LibraryCache]:
    """`collect_status_snapshot` for a caller repeating it on one client,
    with the free space.

    The torrents come from `sync_maindata` alone, so an unchanged library
    is not transferred again, unless the session is shared: then they come
    from `torrents_info()` alone, as they always do with `list_alone`. The
    whole library is asked for again (`rid=0`) every
    `LIBRARY_REREAD_SECONDS`: a removal lost on a shared session would
    otherwise stay counted. Returns the snapshot and the cache to pass into
    the next cycle.
    """
    cache = cache if cache is not None else LibraryCache()
    now = time.monotonic() if now is None else now
    qbittorrent_version = _get_optional_value(client, "app_version")
    api_version = _get_optional_value(client, "app_web_api_version")
    transfer_info_data = client.transfer_info()
    library = (
        LibraryCache(torrents=_read_library(client))
        if list_alone
        else _collect_synced_library(client, cache, now)
    )

    torrents = list(library.torrents.values())
    snapshot = build_status_snapshot_from_data(
        qbittorrent_version=qbittorrent_version,
        api_version=api_version,
        transfer_info_data=transfer_info_data,
        torrents=torrents,
        host=host,
    )
    wasted = get_optional_int(
        library.server.server_state, "total_wasted_session"
    )
    if wasted is not None and wasted >= 0:
        snapshot = replace(snapshot, total_wasted_session=wasted)
    disks, disks_read_at = cache.disks, cache.disks_read_at
    if not _disks_still_hold(cache, torrents, api_version, now):
        disks_read_at = now
        disks = read_free_space(
            client,
            torrents,
            api_version=api_version,
            default_path_free=get_optional_int(
                library.server.server_state, "free_space_on_disk"
            ),
        )
    load = read_engine_load(library.server.server_state)
    return (
        replace(snapshot, disks=disks, load=load),
        replace(library, disks=disks, disks_read_at=disks_read_at),
    )


def _disks_still_hold(
    cache: LibraryCache,
    torrents: list[Any],
    api_version: str | None,
    now: float,
) -> bool:
    """Whether the disks last read can be shown again, for
    `FREE_SPACE_SECONDS`: a path new in use is asked for at once, and a
    missing figure after `LIBRARY_REREAD_SECONDS`.

    A server that gives the default path alone sends its figure with the sync
    data, so it is never shown late.
    """
    if cache.disks_read_at is None or not reads_any_path(api_version):
        return False
    missing = any(
        disk.free_bytes is None and not disk.over_limit for disk in cache.disks
    )
    kept_for = LIBRARY_REREAD_SECONDS if missing else FREE_SPACE_SECONDS
    used = {disk_path(torrent) for torrent in torrents} - {None}
    return now - cache.disks_read_at < kept_for and used <= {
        disk.path for disk in cache.disks
    }


def build_status_snapshot_from_data(
    *,
    qbittorrent_version: str | None,
    api_version: str | None,
    transfer_info_data: Any,
    torrents: list[Any],
    host: str | None = None,
    snapshots: Sequence[TorrentSnapshot] | None = None,
) -> StatusSnapshot:
    """Build a status snapshot from already-collected qBittorrent data.

    Performs zero API calls itself: every value is derived from data the
    caller already fetched. This is the seam a caller collecting a
    torrent list for another purpose in the same cycle (e.g. a TUI's
    periodic refresh, see `qbit_ops.app_services`) uses to avoid a second,
    redundant `torrents_info()`/`transfer_info()` call --
    `collect_status_snapshot` itself is just this function plus the four
    API calls that feed it. `snapshots`, when the caller has them, are
    `torrents` already built, in the same order.
    """
    rates = _transfer_rates_from_data(transfer_info_data)
    if snapshots is None:
        snapshots = [build_torrent_snapshot(torrent) for torrent in torrents]
    counts, unknown_states, unexplained_stalled = _count_torrents(
        torrents, snapshots
    )
    alerts = _build_alerts(counts, unknown_states, unexplained_stalled)
    health = _compute_health(counts, unexplained_stalled)

    return StatusSnapshot(
        schema_version=SCHEMA_VERSION,
        generated_at=datetime.now(UTC),
        health=health,
        connected=True,
        host=redact_host(host) if host else None,
        qbittorrent_version=qbittorrent_version,
        api_version=api_version,
        counts=counts,
        rates=rates,
        alerts=alerts,
    )


def build_unavailable_snapshot(
    *,
    code: str,
    message: str,
    host: str | None = None,
) -> StatusSnapshot:
    """Build a status snapshot representing an unreachable instance."""
    return StatusSnapshot(
        schema_version=SCHEMA_VERSION,
        generated_at=datetime.now(UTC),
        health=Health.UNAVAILABLE,
        connected=False,
        host=redact_host(host) if host else None,
        qbittorrent_version=None,
        api_version=None,
        counts=TransferCounts(0, 0, 0, 0, 0, 0, 0, 0),
        rates=TransferRates(0, 0),
        alerts=(
            StatusAlert(
                code=code,
                severity=Health.UNAVAILABLE,
                message=message,
            ),
        ),
    )


EXIT_CODE_BY_HEALTH: dict[Health, int] = {
    Health.HEALTHY: 0,
    Health.WARNING: 1,
    Health.CRITICAL: 2,
    Health.UNAVAILABLE: 3,
}


def status_exit_code(health: Health) -> int:
    """Map a status health value to its documented CLI exit code."""
    return EXIT_CODE_BY_HEALTH[health]


def watch_status(
    *,
    collect: Callable[[], StatusSnapshot],
    emit: Callable[[StatusSnapshot], None],
    interval: float,
    sleep: Callable[[float], None],
    now: Callable[[], float],
) -> None:
    """Run collect -> emit -> wait, forever.

    No Typer, no Rich, no qBittorrent client: `collect`/`emit` are the
    only seams, plus `sleep`/`now` (a monotonic clock) for deterministic
    tests. Timing targets the *start* of each cycle, so a slow
    `collect()` never accumulates drift or overlaps the next cycle.
    Never returns on its own -- the only way out is an exception raised
    by `collect`, `emit`, or `sleep` (including `KeyboardInterrupt`).
    """
    while True:
        cycle_started_at = now()

        snapshot = collect()
        emit(snapshot)

        elapsed = now() - cycle_started_at
        remaining = interval - elapsed
        if remaining > 0:
            sleep(remaining)


def _measured_values(
    snapshot: StatusSnapshot, values: TransferCounts | TransferRates
) -> dict[str, int | None]:
    """Counts or rates, `None` without a connection: nothing was read."""
    return {
        name: value if snapshot.connected else None
        for name, value in asdict(values).items()
    }


def snapshot_to_json_dict(snapshot: StatusSnapshot) -> dict[str, Any]:
    """Convert a status snapshot into a JSON-serializable structure."""
    return {
        "schema_version": snapshot.schema_version,
        "generated_at": snapshot.generated_at.isoformat(),
        "health": snapshot.health.value,
        "connection": {
            "connected": snapshot.connected,
            "host": snapshot.host,
            "qbittorrent_version": snapshot.qbittorrent_version,
            "api_version": snapshot.api_version,
        },
        "transfers": _measured_values(snapshot, snapshot.counts),
        "rates": _measured_values(snapshot, snapshot.rates),
        "session": {"total_wasted_session": snapshot.total_wasted_session},
        "load": asdict(snapshot.load),
        "disks": [
            {
                "save_path": disk.path,
                "free_bytes": disk.free_bytes,
                "over_limit": disk.over_limit,
            }
            for disk in snapshot.disks
        ],
        "alerts": [
            {
                "code": alert.code,
                "severity": alert.severity.value,
                "message": alert.message,
                "count": alert.count,
            }
            for alert in snapshot.alerts
        ],
    }


def snapshot_to_csv_rows(
    snapshot: StatusSnapshot,
) -> list[tuple[str, str, str]]:
    """Convert a status snapshot into stable `section,key,value` rows."""
    rows: list[tuple[str, str, str]] = [
        ("connection", "health", snapshot.health.value),
        ("connection", "connected", str(snapshot.connected).lower()),
        ("connection", "host", snapshot.host or ""),
        (
            "connection",
            "qbittorrent_version",
            snapshot.qbittorrent_version or "",
        ),
        ("connection", "api_version", snapshot.api_version or ""),
    ]

    for section, values in (
        ("transfers", snapshot.counts),
        ("rates", snapshot.rates),
    ):
        for name, value in _measured_values(snapshot, values).items():
            rows.append((section, name, "" if value is None else str(value)))

    wasted = snapshot.total_wasted_session
    rows.append(
        (
            "session",
            "total_wasted_session",
            "" if wasted is None else str(wasted),
        )
    )

    for name, value in asdict(snapshot.load).items():
        rows.append(("load", name, "" if value is None else str(value)))

    for disk in snapshot.disks:
        free = "" if disk.free_bytes is None else str(disk.free_bytes)
        rows.append(("disks", disk.path, free))

    for alert in snapshot.alerts:
        rows.append(("alerts", alert.code, alert.message))

    return rows


def read_transfer_rates(client: Any) -> TransferRates:
    """The current transfer rates alone. One `transfer_info()` call."""
    return _transfer_rates_from_data(client.transfer_info())


def read_server_versions(client: Any) -> tuple[str | None, str | None]:
    """qBittorrent's version and its Web API's, each `None` when the
    client cannot give it. Two calls.
    """
    return (
        _get_optional_value(client, "app_version"),
        _get_optional_value(client, "app_web_api_version"),
    )


def _transfer_rates_from_data(transfer_info: Any) -> TransferRates:
    """Build transfer rates from an already-fetched `transfer_info()` result.

    Delegates to `get_transfer_rates`, which raises `TypeError` on a
    non-mapping payload.
    """
    download, upload = get_transfer_rates(transfer_info)
    return TransferRates(
        download_bytes_per_second=download,
        upload_bytes_per_second=upload,
    )


def _count_torrents(
    torrents: list[Any],
    snapshots: Sequence[TorrentSnapshot],
) -> tuple[TransferCounts, frozenset[str], int]:
    """Group torrents by state and count completed/unexplained-stalled ones.

    `unexplained_stalled` excludes `stalledUP` torrents completed purely
    from local data (see `is_stalled_up_without_network_load`) -- they
    need no action, so neither health nor the `torrents_stalled` alert
    may count them. `TransferCounts.stalled` itself stays the raw
    per-state tally reported to callers.
    """
    group_totals: dict[TorrentStateGroup, int] = {
        "downloading": 0,
        "seeding": 0,
        "stalled": 0,
        "checking": 0,
        "errored": 0,
        "unknown": 0,
    }
    unknown_states: set[str] = set()
    completed = 0
    unexplained_stalled = 0

    for torrent, snapshot in zip(torrents, snapshots, strict=True):
        state = snapshot.state
        group = classify_torrent_state(state)
        # The counters keep a stopped torrent in its direction.
        group_totals[classify_torrent_direction(state)] += 1
        if group == "unknown" and state != "":
            unknown_states.add(state)

        if group == "stalled" and not is_stalled_up_without_network_load(
            state, snapshot.downloaded, snapshot.progress
        ):
            unexplained_stalled += 1

        if is_completed_torrent(torrent):
            completed += 1

    counts = TransferCounts(
        total=len(torrents),
        downloading=group_totals["downloading"],
        seeding=group_totals["seeding"],
        completed=completed,
        stalled=group_totals["stalled"],
        checking=group_totals["checking"],
        errored=group_totals["errored"],
        unknown=group_totals["unknown"],
    )
    return counts, frozenset(unknown_states), unexplained_stalled


def _build_alerts(
    counts: TransferCounts,
    unknown_states: frozenset[str],
    unexplained_stalled: int,
) -> tuple[StatusAlert, ...]:
    """Build structured alerts from computed torrent counts.

    `torrents_stalled` counts `unexplained_stalled`, not
    `counts.stalled` -- see `_count_torrents`.
    """
    alerts: list[StatusAlert] = []

    if counts.errored > 0:
        alerts.append(
            StatusAlert(
                code="torrents_errored",
                severity=Health.CRITICAL,
                message=f"{counts.errored} torrent(s) reporting an error",
                count=counts.errored,
            )
        )

    if unexplained_stalled > 0:
        alerts.append(
            StatusAlert(
                code="torrents_stalled",
                severity=Health.WARNING,
                message=f"{unexplained_stalled} stalled torrent(s)",
                count=unexplained_stalled,
            )
        )

    if counts.unknown > 0:
        state_list = ", ".join(sorted(unknown_states))
        alerts.append(
            StatusAlert(
                code="torrents_unknown_state",
                severity=Health.WARNING,
                message=(
                    f"{counts.unknown} torrent(s) in an unrecognized state"
                    f" ({state_list})"
                ),
                count=counts.unknown,
            )
        )

    return tuple(alerts)


def _compute_health(counts: TransferCounts, unexplained_stalled: int) -> Health:
    """Compute overall health, keeping the most severe condition.

    Uses `unexplained_stalled`, not `counts.stalled` -- see
    `_count_torrents`.
    """
    if counts.errored > 0:
        return Health.CRITICAL
    if unexplained_stalled > 0 or counts.unknown > 0:
        return Health.WARNING
    return Health.HEALTHY


def _get_optional_value(client: Any, method_name: str) -> str | None:
    """Read an optional string value from a qBittorrent API method."""
    method = getattr(client, method_name, None)
    if method is None:
        return None

    try:
        value = method()
    except Exception:
        return None

    return str(value)


def shown_host(host: str) -> str | None:
    """The scheme, host, port and path of the configured address, or
    `None` when it cannot be split safely.

    Never raises. Userinfo, query and fragment are left out. An encoded
    "@" (`%40`, `%2540`) counts as one wherever it is, since what reads as
    a host or a path may be a password: an address holding one is shown
    only when a literal "@" ends its userinfo before it. A path that
    really holds `%40` is therefore not shown. What reads an address back
    (a form, a cache key) uses this, never the text `redact_host` puts in
    place of `None`.
    """
    try:
        urlsplit(host)
    except ValueError:
        return None
    # NFKC: a fullwidth "@" reads as one.
    read = unicodedata.normalize("NFKC", host)
    if "@" not in read:
        if AT_SIGN.search(read):
            return None
        return _without_query(host)
    # The library also reaches an address that opens with "//".
    slashes = "//" if host.startswith("//") else ""
    parts = split_host(host[len(slashes) :])
    if parts is None:
        return None
    scheme, address, rest = parts
    if slashes != "" and scheme != "":
        return None
    return slashes + scheme.lower() + address + _without_query(rest)


def _without_query(address: str) -> str:
    """`address` up to its query or its fragment."""
    return address.partition("?")[0].partition("#")[0]


def redact_host(host: str) -> str:
    """`shown_host` for a text to read: an address that cannot be shown
    is named by its setting instead."""
    shown = shown_host(host)
    return f"the address in {HOST_VARIABLE}" if shown is None else shown

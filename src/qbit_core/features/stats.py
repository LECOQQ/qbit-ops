"""Aggregate library-wide torrent statistics from the central model.

Two blocks of different natures, never merged: `library` sums the
measures of the torrents currently present and retained by the
selection, while `instance` reports qBittorrent's own all-time counters,
which include torrents since deleted and cannot be segmented. See
`TorrentStatsReport` for when the second block is produced.

The aggregation functions take a sequence of `TorrentSnapshot` and no
client, so a test, the TUI, or a future policy engine can call them
directly.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from statistics import median
from typing import Any

from qbit_core.features.status import (
    InstanceStats,
    build_instance_stats_from_server_state,
)
from qbit_core.features.torrents import select_torrents
from qbit_core.qbit.fields import get_field
from qbit_core.shared.selection import (
    EMPTY_TORRENT_FILTER,
    Selection,
    SelectionRequest,
    select_from_items,
    torrent_filter_to_dict,
    validate_selection_request,
)
from qbit_core.shared.torrent_states import TorrentSnapshot

__all__ = [
    "LibraryStats",
    "TorrentStatsReport",
    "aggregate_library_stats",
    "collect_torrent_stats",
    "stats_report_to_csv_rows",
    "stats_report_to_dict",
    "validate_stats_request",
]

SCHEMA_VERSION = "1"


@dataclass(frozen=True)
class LibraryStats:
    """Aggregated measures over the selected torrents.

    An aggregate with no defined value is `None`, never `0.0` and never
    a fabricated date: `average_size_bytes`/`largest_size_bytes` on an
    empty selection, `aggregate_ratio` when nothing was downloaded, and
    the seeding-time median when no torrent reports one. Counters stay
    `0` -- an empty selection is a legitimate answer, not a failure.
    `wasted_bytes` sums the torrents that list it, `None` when none does.
    """

    torrents: int
    scanned: int
    total_size_bytes: int
    average_size_bytes: int | None
    largest_size_bytes: int | None
    downloaded_bytes: int
    uploaded_bytes: int
    aggregate_ratio: float | None
    seeding_time_total_seconds: int
    seeding_time_median_seconds: int | None
    oldest_added_at: datetime | None
    newest_added_at: datetime | None
    wasted_bytes: int | None
    wasted_unknown_torrents: int


@dataclass(frozen=True)
class MeasureTotals:
    """The measures every aggregation over torrents sums the same way."""

    total_size_bytes: int
    downloaded_bytes: int
    uploaded_bytes: int
    aggregate_ratio: float | None
    seeding_time_total_seconds: int


def aggregate_measure_totals(
    snapshots: Sequence[TorrentSnapshot],
) -> MeasureTotals:
    """Sum the central model's measures over any set of torrents.

    `aggregate_ratio` is the ratio of the totals, never the mean of the
    per-torrent ratios -- that would weigh a 50 MB torrent like an 80 GB
    one. An unknown measure is left out of its aggregate rather than
    counted as zero: qBittorrent's "unset" marker is negative, so
    summing it would take bytes *away* from a total.

    The single place these five measures are summed. `torrents stats`
    and the per-tracker breakdown answer the same question over
    different populations; they must never answer it with different
    arithmetic.
    """
    downloaded = sum(_known(snapshot.downloaded for snapshot in snapshots))
    uploaded = sum(_known(snapshot.uploaded for snapshot in snapshots))

    return MeasureTotals(
        total_size_bytes=sum(snapshot.size for snapshot in snapshots),
        downloaded_bytes=downloaded,
        uploaded_bytes=uploaded,
        aggregate_ratio=(uploaded / downloaded) if downloaded > 0 else None,
        seeding_time_total_seconds=sum(
            _known(snapshot.seeding_time for snapshot in snapshots)
        ),
    )


@dataclass(frozen=True)
class TorrentStatsReport:
    """One `torrents stats` report: the selection, then the two blocks.

    `instance` is `None` exactly when the invocation carried a selector
    -- the same condition that decides whether the all-time counters are
    read at all.
    """

    schema_version: str
    generated_at: datetime
    request: SelectionRequest
    library: LibraryStats
    instance: InstanceStats | None
    # See `Selection.wasted_unreported`.
    wasted_unreported: bool = False
    # See `Selection.unknown_figures`.
    unknown_figures: tuple[tuple[str, int], ...] = ()


def aggregate_library_stats(
    snapshots: Sequence[TorrentSnapshot],
    *,
    scanned: int,
) -> LibraryStats:
    """Aggregate the central model's measures. Zero API calls.

    `scanned` is how many torrents were read before filtering, which
    only the caller's selection knows.

    The five shared measures come from `aggregate_measure_totals`; only
    the distribution-shaped ones (average, largest, median, oldest and
    newest) are computed here, because only this report carries them.
    """
    totals = aggregate_measure_totals(snapshots)
    sizes = [snapshot.size for snapshot in snapshots]
    seeding_times = _known(snapshot.seeding_time for snapshot in snapshots)
    added_moments = _known(snapshot.added_at for snapshot in snapshots)
    wasted = _known(snapshot.wasted for snapshot in snapshots)

    return LibraryStats(
        torrents=len(snapshots),
        scanned=scanned,
        total_size_bytes=totals.total_size_bytes,
        average_size_bytes=round(sum(sizes) / len(sizes)) if sizes else None,
        largest_size_bytes=max(sizes) if sizes else None,
        downloaded_bytes=totals.downloaded_bytes,
        uploaded_bytes=totals.uploaded_bytes,
        aggregate_ratio=totals.aggregate_ratio,
        seeding_time_total_seconds=totals.seeding_time_total_seconds,
        seeding_time_median_seconds=(
            round(median(seeding_times)) if seeding_times else None
        ),
        oldest_added_at=min(added_moments) if added_moments else None,
        newest_added_at=max(added_moments) if added_moments else None,
        wasted_bytes=sum(wasted) if wasted or not snapshots else None,
        wasted_unknown_torrents=len(snapshots) - len(wasted),
    )


def build_stats_report(
    selection: Selection,
    *,
    instance: InstanceStats | None,
) -> TorrentStatsReport:
    """Assemble a report from an already-resolved selection. Zero API calls."""
    return TorrentStatsReport(
        schema_version=SCHEMA_VERSION,
        generated_at=datetime.now(UTC),
        request=selection.request,
        library=aggregate_library_stats(
            selection.matched, scanned=selection.scanned
        ),
        instance=instance,
        wasted_unreported=selection.wasted_unreported,
        unknown_figures=selection.unknown_figures,
    )


def validate_stats_request(request: SelectionRequest) -> None:
    """Reject an unsafe selector combination for a read-only report.

    Raises `ValueError` on `--hash` combined with `--all` or a filter,
    exactly like every mutation. The one difference: carrying no
    selector at all is legitimate here -- it is what asks for the
    instance block -- so the "no selector ever means everything" rule a
    mutation enforces does not apply to a report that changes nothing.
    """
    if request.has_selector:
        validate_selection_request(request)


def collect_torrent_stats(
    client: Any,
    request: SelectionRequest,
    on_progress: Callable[[int, int], None] | None = None,
) -> TorrentStatsReport:
    """Collect the statistics a `SelectionRequest` describes.

    Read-only, and bounded: with no selector, one `sync_maindata()` call
    carries both the all-time counters and the torrents; with one, a
    listing call plus the tracker lookups a tracker filter already
    imposes on any selection.
    """
    validate_stats_request(request)

    if request.has_selector:
        return build_stats_report(
            _resolve_selection(client, request, on_progress=on_progress),
            instance=None,
        )

    instance, torrents = _read_instance_and_library(client)
    if on_progress is not None:
        on_progress(len(torrents), len(torrents))

    return build_stats_report(
        select_from_items(torrents, request), instance=instance
    )


def _read_instance_and_library(
    client: Any,
) -> tuple[InstanceStats, list[dict[str, Any]]]:
    """Read the counters and every torrent from one full `sync_maindata()`.

    `torrents` is keyed by hash, its values carry no `hash` field, and
    the key is absent for an empty library.
    """
    maindata = client.sync_maindata()
    instance = build_instance_stats_from_server_state(
        get_field(maindata, "server_state", {})
    )
    torrents = [
        {**torrent, "hash": torrent_hash}
        for torrent_hash, torrent in get_field(maindata, "torrents", {}).items()
    ]
    return instance, torrents


def _resolve_selection(
    client: Any,
    request: SelectionRequest,
    *,
    on_progress: Callable[[int, int], None] | None,
) -> Selection:
    """Resolve a request through the one existing selection pipeline.

    A hash, or a list of them, needs no filter pass, so it reads the listing
    directly; every other selector, `--all` included, goes through
    `select_torrents`, tracker inspection included.
    """
    if request.torrent_hash is not None or request.listed is not None:
        torrents = list(client.torrents_info())
        if on_progress is not None:
            on_progress(len(torrents), len(torrents))
        return select_from_items(torrents, request)

    filters = EMPTY_TORRENT_FILTER if request.select_all else request.filters
    selection, _ = select_torrents(client, filters, on_progress=on_progress)
    # `select_torrents` only ever knows about filters; the report must
    # echo the request the operator actually made, `--all` included.
    return replace(selection, request=request)


def stats_report_to_dict(report: TorrentStatsReport) -> dict[str, Any]:
    """Convert a stats report into a JSON-serializable structure."""
    return {
        "schema_version": report.schema_version,
        "generated_at": report.generated_at.isoformat(),
        "filters": torrent_filter_to_dict(report.request.filters),
        "library": {
            "torrents": report.library.torrents,
            "scanned": report.library.scanned,
            "total_size_bytes": report.library.total_size_bytes,
            "average_size_bytes": report.library.average_size_bytes,
            "largest_size_bytes": report.library.largest_size_bytes,
            "downloaded_bytes": report.library.downloaded_bytes,
            "uploaded_bytes": report.library.uploaded_bytes,
            "aggregate_ratio": report.library.aggregate_ratio,
            "seeding_time_total_seconds": (
                report.library.seeding_time_total_seconds
            ),
            "seeding_time_median_seconds": (
                report.library.seeding_time_median_seconds
            ),
            "oldest_added_at": _isoformat(report.library.oldest_added_at),
            "newest_added_at": _isoformat(report.library.newest_added_at),
            "wasted_bytes": report.library.wasted_bytes,
            "wasted_unknown_torrents": report.library.wasted_unknown_torrents,
        },
        "instance": (
            None
            if report.instance is None
            else {
                "all_time_downloaded_bytes": (
                    report.instance.all_time_downloaded_bytes
                ),
                "all_time_uploaded_bytes": (
                    report.instance.all_time_uploaded_bytes
                ),
                "all_time_ratio": report.instance.all_time_ratio,
            }
        ),
    }


def stats_report_to_csv_rows(
    report: TorrentStatsReport,
) -> list[tuple[str, str, str]]:
    """Convert a stats report into stable `section,key,value` rows; an
    absent `instance` block is simply absent."""
    payload = stats_report_to_dict(report)
    rows = [
        ("library", key, _csv_value(value))
        for key, value in payload["library"].items()
    ]

    if payload["instance"] is not None:
        rows.extend(
            ("instance", key, _csv_value(value))
            for key, value in payload["instance"].items()
        )

    return rows


def _known[T](values: Iterable[T | None]) -> list[T]:
    """Keep only the measures qBittorrent actually reported."""
    return [value for value in values if value is not None]


def _isoformat(moment: datetime | None) -> str | None:
    return None if moment is None else moment.isoformat()


def _csv_value(value: Any) -> str:
    """Render one metric for CSV; an undefined aggregate stays blank."""
    return "" if value is None else str(value)

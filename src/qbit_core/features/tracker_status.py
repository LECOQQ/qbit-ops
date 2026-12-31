"""Collect and represent a filter-aware tracker status report.

Tracker identities are always `host` or `host:port`
(`qbit_core.features.trackers.tracker_host_or_none`), never a full
announce URL, so a passkey embedded in a tracker's path or query
string never reaches this module's output. DHT/PeX/LSD pseudo-tracker
entries are excluded from aggregation entirely, since they have no
parseable host; a host that fails to parse for any other reason (e.g.
an out-of-range port) is grouped under `"unknown"` rather than
aborting collection, mirroring `describe_tracker_url`'s own fallback.

Trackers are grouped and restricted on what a selection compares, which
is never output: a host that could be a key is labelled `"unknown"` and
keeps a row of its own.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, get_args

from qbit_core.errors import InvalidInputError, RefusalCode
from qbit_core.features.stats import aggregate_measure_totals
from qbit_core.features.torrents import matches_tracker_health
from qbit_core.features.trackers import (
    TrackerHealth,
    _compared_tracker_host,
    classify_raw_tracker_status,
    compute_tracker_aggregate_health,
    tracker_host_or_none,
    tracker_message_sanitizer,
)
from qbit_core.features.unregistered import (
    are_unregistered,
    is_unregistered_message,
)
from qbit_core.qbit.fields import get_field_as_string, get_raw_tracker_status
from qbit_core.shared.inspection import select_and_inspect
from qbit_core.shared.selection import (
    SelectionRequest,
    TorrentFilter,
    torrent_filter_to_dict,
    without_inspection_criteria,
)
from qbit_core.shared.sorting import SortDirection
from qbit_core.shared.torrent_states import (
    TorrentSnapshot,
    TorrentStateGroup,
)

__all__ = [
    "MAX_TRACKER_LOOKUPS",
    "LentTrackerReads",
    "TRACKER_STATUS_CSV_FIELDNAMES",
    "TrackerAggregate",
    "TrackerSortField",
    "TrackerStatusReport",
    "collect_tracker_status",
    "parse_tracker_sort_field",
    "sort_tracker_aggregates",
    "tracker_status_exit_code",
    "tracker_status_report_to_csv_rows",
    "tracker_status_report_to_dict",
]

SCHEMA_VERSION = "1"

#: Per-torrent tracker lookups one report may make, on a server that
#: embeds no tracker list (Web API < 2.11.4).
MAX_TRACKER_LOOKUPS = 500


@dataclass(frozen=True)
class TrackerEndpointObservation:
    """One torrent's observation of one tracker endpoint."""

    torrent_hash: str
    tracker_identity: str
    raw_status: int | str | None
    health: TrackerHealth
    message: str | None
    enabled: bool | None


@dataclass(frozen=True)
class TrackerAggregate:
    """One tracker identity's health and volume across the selected torrents.

    A torrent announcing to three trackers counts *entirely* in each of
    the three aggregates, so summing a column over every identity
    exceeds the library total. `exclusive_torrent_count` is the honest
    answer to "what would I lose by leaving this tracker": the torrents
    carrying this identity and no other, a disabled endpoint counting as
    another identity since it was disabled, not removed.

    The measures come from `aggregate_measure_totals`, the same
    arithmetic `torrents stats` uses. A transfer total one of the
    identity's torrents lacks is `None` here, never a partial sum.
    """

    identity: str
    health: TrackerHealth
    torrent_count: int
    exclusive_torrent_count: int
    endpoint_count: int
    healthy_count: int
    warning_count: int
    critical_count: int
    disabled_count: int
    unknown_count: int
    representative_message: str | None
    total_size_bytes: int
    downloaded_bytes: int | None
    uploaded_bytes: int | None
    aggregate_ratio: float | None
    seeding_time_total_seconds: int
    #: Uploaded minus downloaded, signed. `None` when either total is.
    buffer_bytes: int | None = None
    #: Torrents this identity no longer registers, judged on its own
    #: endpoints: one of them may still work on another tracker.
    unregistered_count: int = 0
    unregistered_message: str | None = None
    unregistered_size_bytes: int = 0
    download_rate_bytes: int = 0
    upload_rate_bytes: int = 0
    #: Torrents per state group, every group present.
    state_counts: Mapping[str, int] = field(default_factory=dict, hash=False)
    torrent_hashes: frozenset[str] = field(default=frozenset(), repr=False)
    unregistered_hashes: frozenset[str] = field(default=frozenset(), repr=False)
    #: `False` when announces fail and none got an answer, `None` when no
    #: announce says either (never contacted, disabled, in flight, unknown
    #: status). Before qBittorrent 5.2, a refusal qbit-ops does not know
    #: reads as no answer: the status does not tell them apart.
    answering: bool | None = None
    #: qBittorrent reports no date for a failure, so always `None` here.
    not_answering_since: datetime | None = None


@dataclass(frozen=True)
class TrackerStatusReport:
    """The deterministic result of collecting filter-aware tracker status."""

    schema_version: str
    generated_at: datetime
    filters: TorrentFilter
    scanned_torrents: int
    matched_torrents: int
    trackers: tuple[TrackerAggregate, ...]
    collection_errors: int
    overall_health: TrackerHealth
    # See `Selection.wasted_unreported`.
    wasted_unreported: bool = False
    #: Matched torrents whose trackers were not read, so that no figure
    #: of this report counts them.
    unread_torrents: int = 0
    #: The bound on per-torrent tracker lookups, `None` for none.
    lookup_limit: int | None = None
    #: The lookups stopped before the end, as in `Inspection`: the torrents
    #: never asked are counted in `collection_errors`.
    reading_stopped: bool = False


_EXIT_CODE_BY_OVERALL_HEALTH: dict[TrackerHealth, int] = {
    TrackerHealth.HEALTHY: 0,
    TrackerHealth.WARNING: 1,
    TrackerHealth.CRITICAL: 2,
    TrackerHealth.UNAVAILABLE: 3,
}


def tracker_status_exit_code(overall_health: TrackerHealth) -> int:
    """Map a report's overall health to its documented CLI exit code.

    `overall_health` computed by `collect_tracker_status` only ever
    produces HEALTHY/WARNING/CRITICAL/UNAVAILABLE (see
    `_compute_overall_health`), so DISABLED/UNKNOWN never reach this
    mapping.
    """
    return _EXIT_CODE_BY_OVERALL_HEALTH[overall_health]


def _is_pseudo_tracker_url(url: str) -> bool:
    """Return whether a tracker URL is a DHT/PeX/LSD sentinel, not a host.

    qBittorrent represents these as bracketed marker strings (e.g.
    `"** [DHT] **"`) rather than URLs -- `normalize_tracker_host` cannot
    parse them (they contain no valid netloc) and would raise.
    """
    stripped = url.strip()
    return stripped.startswith("**") and stripped.endswith("**")


# Most severe first, so a mixed healthy/critical identity always
# surfaces the critical endpoint's message, never the healthy one's.
_MESSAGE_FALLBACK_ORDER = (
    TrackerHealth.CRITICAL,
    TrackerHealth.WARNING,
    TrackerHealth.UNKNOWN,
    TrackerHealth.DISABLED,
    TrackerHealth.HEALTHY,
)


#: The statuses that prove a reply: working, and failed with one. The
#: latter is sent by the Web API from qBittorrent 5.2; older releases send
#: 4 for it too. 3, an announce in flight, has no result to prove anything.
_REPLY_STATUSES = frozenset({2, 5})


def _count_state_groups(
    torrents: Sequence[TorrentSnapshot],
) -> dict[str, int]:
    """Count `torrents` per state group, empty groups included."""
    counts = dict.fromkeys(get_args(TorrentStateGroup), 0)
    for torrent in torrents:
        counts[torrent.state_group] += 1
    return counts


@dataclass
class _AggregateBuilder:
    """Mutable accumulator for one tracker's observations."""

    identity: str
    #: `False` for the addresses no host can be read in: no selection can
    #: name that bucket.
    selectable: bool
    torrent_hashes: set[str] = field(default_factory=set)
    torrents: list[TorrentSnapshot] = field(default_factory=list)
    exclusive_torrents: int = 0
    healthy: int = 0
    warning: int = 0
    critical: int = 0
    disabled: int = 0
    unknown: int = 0
    messages_by_health: dict[TrackerHealth, str] = field(default_factory=dict)
    unregistered: list[TorrentSnapshot] = field(default_factory=list)
    unregistered_message: str | None = None
    answered: bool = False
    unanswered: bool = False

    def judge(
        self, torrent: TorrentSnapshot, endpoints: list[dict[str, Any]]
    ) -> None:
        """Count one torrent, from its endpoints on this identity."""
        if not self.selectable or not are_unregistered(endpoints):
            return
        self.unregistered.append(torrent)
        if self.unregistered_message is None:
            self.unregistered_message = next(
                endpoint["message"]
                for endpoint in endpoints
                if endpoint["health"] != TrackerHealth.DISABLED.value
            )

    def record(self, observation: TrackerEndpointObservation) -> None:
        """Fold one endpoint observation into this aggregate's counters."""
        health = observation.health
        if health is TrackerHealth.HEALTHY:
            self.healthy += 1
        elif health is TrackerHealth.WARNING:
            self.warning += 1
        elif health is TrackerHealth.CRITICAL:
            self.critical += 1
        elif health is TrackerHealth.DISABLED:
            self.disabled += 1
        else:
            self.unknown += 1

        message = observation.message
        if health in (TrackerHealth.HEALTHY, TrackerHealth.CRITICAL):
            # Both come from a numeric status only.
            code = int(observation.raw_status)  # type: ignore[arg-type]
            failed = health is TrackerHealth.CRITICAL
            if code in _REPLY_STATUSES or (
                failed and is_unregistered_message(message)
            ):
                self.answered = True
            elif failed:
                self.unanswered = True

        if message and health not in self.messages_by_health:
            self.messages_by_health[health] = message

    def finalize(self) -> TrackerAggregate:
        """Build the frozen `TrackerAggregate` for this identity."""
        answering = (
            True if self.answered else False if self.unanswered else None
        )
        # Without an answer, the healthy ones are announces in flight. More of
        # them than failures says that the tracker was just asked again, not
        # that it is silent.
        silent = answering is False and self.critical >= self.healthy
        health = compute_tracker_aggregate_health(
            healthy=0 if silent else self.healthy,
            warning=self.warning,
            critical=self.critical,
            disabled=self.disabled,
            unknown=self.unknown,
        )
        representative = next(
            (
                self.messages_by_health[candidate]
                for candidate in _MESSAGE_FALLBACK_ORDER
                if candidate in self.messages_by_health
            ),
            None,
        )
        endpoint_count = (
            self.healthy
            + self.warning
            + self.critical
            + self.disabled
            + self.unknown
        )
        totals = aggregate_measure_totals(self.torrents)
        # A partial total would read as the whole one: it is unknown, and
        # so is whatever is computed from it.
        uploaded = (
            totals.uploaded_bytes
            if all(t.uploaded is not None for t in self.torrents)
            else None
        )
        downloaded = (
            totals.downloaded_bytes
            if all(t.downloaded is not None for t in self.torrents)
            else None
        )
        ratio = None
        buffer = None
        if uploaded is not None and downloaded is not None:
            ratio = totals.aggregate_ratio
            buffer = uploaded - downloaded

        return TrackerAggregate(
            identity=self.identity,
            health=health,
            torrent_count=len(self.torrent_hashes),
            exclusive_torrent_count=self.exclusive_torrents,
            endpoint_count=endpoint_count,
            healthy_count=self.healthy,
            warning_count=self.warning,
            critical_count=self.critical,
            disabled_count=self.disabled,
            unknown_count=self.unknown,
            representative_message=representative,
            total_size_bytes=totals.total_size_bytes,
            downloaded_bytes=downloaded,
            uploaded_bytes=uploaded,
            aggregate_ratio=ratio,
            seeding_time_total_seconds=totals.seeding_time_total_seconds,
            buffer_bytes=buffer,
            unregistered_count=len(self.unregistered),
            unregistered_message=self.unregistered_message,
            unregistered_size_bytes=sum(t.size for t in self.unregistered),
            download_rate_bytes=sum(t.download_rate for t in self.torrents),
            upload_rate_bytes=sum(t.upload_rate for t in self.torrents),
            state_counts=_count_state_groups(self.torrents),
            torrent_hashes=frozenset(self.torrent_hashes),
            unregistered_hashes=frozenset(t.hash for t in self.unregistered),
            answering=answering,
        )


def _compute_overall_health(
    trackers: tuple[TrackerAggregate, ...],
    *,
    attempted_torrents: int,
    collection_errors: int,
    unread_torrents: int,
) -> TrackerHealth:
    """Compute the report-level overall health.

    UNAVAILABLE only when every attempted tracker lookup failed --
    distinct from a partial failure or a partial read (WARNING) and from
    an empty selection (HEALTHY: a narrow filter matching nothing is not
    itself a problem).
    """
    if attempted_torrents > 0 and collection_errors == attempted_torrents:
        return TrackerHealth.UNAVAILABLE
    if any(tracker.health is TrackerHealth.CRITICAL for tracker in trackers):
        return TrackerHealth.CRITICAL
    if collection_errors > 0 or unread_torrents > 0:
        return TrackerHealth.WARNING
    if any(
        tracker.health in (TrackerHealth.WARNING, TrackerHealth.UNKNOWN)
        for tracker in trackers
    ):
        return TrackerHealth.WARNING
    return TrackerHealth.HEALTHY


class LentTrackerReads:
    """The two reads `collect_tracker_status` makes, as a client of its
    own: each call borrows a connection from `lend` for itself alone, so
    that other reads go out between two, and keeps what it answered."""

    def __init__(self, lend: Callable[[], AbstractContextManager[Any]]) -> None:
        self._lend = lend
        self._listed: list[Any] = []
        self._looked_up: dict[str, list[Any]] = {}

    @property
    def listed(self) -> list[Any]:
        """The library, as last read."""
        return self._listed

    def torrents_info(self, **kwargs: Any) -> list[Any]:
        with self._lend() as client:
            self._listed = list(client.torrents_info(**kwargs))
        return self._listed

    def torrents_trackers(self, torrent_hash: str) -> list[Any]:
        with self._lend() as client:
            found = list(client.torrents_trackers(torrent_hash))
        self._looked_up[torrent_hash] = found
        return found

    def with_trackers(self) -> Iterator[Any]:
        """The listed torrents whose trackers were read, carrying them."""
        for item in self._listed:
            found = self._looked_up.get(item.get("hash"), item.get("trackers"))
            if found is not None:
                yield {**item, "trackers": found}


def collect_tracker_status(
    client: Any,
    filters: TorrentFilter,
    *,
    on_progress: Callable[[int, int], None] | None = None,
    max_lookups: int | None = MAX_TRACKER_LOOKUPS,
) -> TrackerStatusReport:
    """Collect a filter-aware tracker status report.

    Applies every cheap filter first, then collects tracker data for
    every surviving torrent via `select_and_inspect` -- one
    `torrents_info(include_trackers=True)` call on a server that
    supports it (Web API >= 2.11.4), falling back to
    `client.torrents_trackers()` per torrent otherwise (see
    `qbit_core.shared.inspection`). A lookup failure is caught and
    counted rather than aborting: `collection_errors` is always
    visible, and `overall_health` can never read fully healthy while
    errors > 0. When `filters.trackers` is set, every surviving torrent
    is still scanned and the aggregates are filtered afterward --
    `--tracker` restricts the report, not the API-call volume. Several
    values combine with OR.

    `filters.tracker_health` narrows the torrents the report covers, and
    costs nothing extra: the verdict is read off the tracker data this
    single pass already collected.

    On a server that embeds no tracker list, at most `max_lookups`
    torrents are asked; the others are counted in `unread_torrents` and
    the report never reads healthy. `None` asks for every one.
    """
    if filters.trackers_excluded:
        raise InvalidInputError(
            "A tracker status report cannot exclude a tracker: it aggregates "
            "every tracker of the selected torrents. Narrow with the torrent "
            "filters, or restrict the report to a tracker.",
            code=RefusalCode.REPORT_CANNOT_EXCLUDE,
        )

    # `--tracker` is supported, but as a *report* restriction applied to
    # the aggregates below, not as a selection criterion -- so it is
    # removed from the cheap pass on purpose, not silently dropped.
    cheap_filters = without_inspection_criteria(filters)
    inspection = select_and_inspect(
        client,
        SelectionRequest(filters=cheap_filters),
        on_progress=on_progress,
        tolerate_lookup_errors=True,
        max_lookups=max_lookups,
    )

    aggregates: dict[str, _AggregateBuilder] = {}
    collection_errors = inspection.lookup_failures
    retained = [
        inspected
        for inspected in inspection.torrents
        if matches_tracker_health(
            filters,
            inspected.raw_trackers,
            lookup_failed=inspected.lookup_failed,
        )
    ]

    for inspected in retained:
        if inspected.lookup_failed:
            continue

        torrent = inspected.snapshot
        identities_for_torrent: dict[str, list[dict[str, Any]]] = {}
        sanitize = tracker_message_sanitizer(inspected.raw_trackers)
        for raw_tracker in inspected.raw_trackers:
            url = get_field_as_string(raw_tracker, "url")
            if url == "" or _is_pseudo_tracker_url(url):
                continue

            # `_compared_tracker_host`, not `normalize_tracker_host`: `url`
            # is qBittorrent-reported, not operator-supplied, and this
            # module's own contract (see docstring above) is that a
            # lookup failure is counted, never fatal. An unparsable host
            # (e.g. an out-of-range port) still needs counting somewhere,
            # so it joins the same "unknown" bucket
            # `describe_tracker_url` falls back to.
            key = _compared_tracker_host(url) or "unknown"
            identity = tracker_host_or_none(url) or "unknown"
            raw_status = get_raw_tracker_status(raw_tracker)
            health, enabled = classify_raw_tracker_status(raw_status)
            raw_message = get_field_as_string(raw_tracker, "msg")
            message = sanitize(raw_message) if raw_message else None

            observation = TrackerEndpointObservation(
                torrent_hash=torrent.hash,
                tracker_identity=identity,
                raw_status=raw_status,
                health=health,
                message=message or None,
                enabled=enabled,
            )

            builder = aggregates.setdefault(
                key, _AggregateBuilder(identity, selectable=key != "unknown")
            )
            builder.record(observation)
            identities_for_torrent.setdefault(key, []).append(
                {"health": health.value, "message": observation.message}
            )

        # A torrent counts in full in each identity it announces to.
        # `identities_for_torrent` is built from every endpoint, disabled
        # ones included, so a torrent on an active X and a disabled Y is
        # exclusive to neither.
        for key, endpoints in identities_for_torrent.items():
            builder = aggregates[key]
            builder.judge(torrent, endpoints)
            builder.torrent_hashes.add(torrent.hash)
            builder.torrents.append(torrent)
            if len(identities_for_torrent) == 1:
                builder.exclusive_torrents += 1

    if filters.trackers:
        aggregates = {
            key: builder
            for key, builder in aggregates.items()
            if key in filters.trackers
        }

    # By label, then by key, so that rows of one label keep one order.
    trackers = tuple(
        builder.finalize()
        for _, builder in sorted(
            aggregates.items(),
            key=lambda item: (item[1].identity, item[0]),
        )
    )

    # Computed over the inspected population, not the health-retained
    # one: `collection_errors` counts every failure the collection hit,
    # so comparing it against a subset could read a partial failure as a
    # total one. `--tracker-health` is only reachable from `trackers
    # list`, which has no health-driven exit code.
    overall_health = _compute_overall_health(
        trackers,
        attempted_torrents=len(inspection.torrents),
        collection_errors=collection_errors,
        unread_torrents=inspection.unread_torrents,
    )

    return TrackerStatusReport(
        schema_version=SCHEMA_VERSION,
        generated_at=datetime.now(UTC),
        filters=filters,
        scanned_torrents=inspection.selection.scanned,
        matched_torrents=len(retained),
        trackers=trackers,
        collection_errors=collection_errors,
        overall_health=overall_health,
        wasted_unreported=inspection.selection.wasted_unreported,
        unread_torrents=inspection.unread_torrents,
        lookup_limit=max_lookups,
        reading_stopped=inspection.reading_stopped,
    )


def tracker_aggregate_to_dict(aggregate: TrackerAggregate) -> dict[str, Any]:
    """Convert one tracker aggregate into a JSON-serializable structure."""
    return {
        "identity": aggregate.identity,
        "health": aggregate.health.value,
        "torrent_count": aggregate.torrent_count,
        "endpoint_count": aggregate.endpoint_count,
        "healthy_count": aggregate.healthy_count,
        "warning_count": aggregate.warning_count,
        "critical_count": aggregate.critical_count,
        "disabled_count": aggregate.disabled_count,
        "unknown_count": aggregate.unknown_count,
        "representative_message": aggregate.representative_message,
        "unregistered_count": aggregate.unregistered_count,
        "unregistered_size_bytes": aggregate.unregistered_size_bytes,
        "state_counts": dict(aggregate.state_counts),
        "download_rate_bytes": aggregate.download_rate_bytes,
        "upload_rate_bytes": aggregate.upload_rate_bytes,
        "answering": aggregate.answering,
        "not_answering_since": (
            None
            if aggregate.not_answering_since is None
            else aggregate.not_answering_since.isoformat()
        ),
    }


def tracker_status_report_to_dict(
    report: TrackerStatusReport,
) -> dict[str, Any]:
    """Convert a tracker status report into a JSON-serializable structure."""
    return {
        "schema_version": report.schema_version,
        "generated_at": report.generated_at.isoformat(),
        "filters": torrent_filter_to_dict(report.filters),
        "scanned_torrents": report.scanned_torrents,
        "matched_torrents": report.matched_torrents,
        "collection_errors": report.collection_errors,
        "unread_torrents": report.unread_torrents,
        "lookup_limit": report.lookup_limit,
        "overall_health": report.overall_health.value,
        "trackers": [
            tracker_aggregate_to_dict(aggregate)
            for aggregate in report.trackers
        ],
    }


TRACKER_STATUS_CSV_FIELDNAMES = [
    "tracker",
    "health",
    "torrent_count",
    "endpoint_count",
    "healthy_count",
    "warning_count",
    "critical_count",
    "disabled_count",
    "unknown_count",
]


def tracker_status_report_to_csv_rows(
    report: TrackerStatusReport,
) -> list[tuple[str, ...]]:
    """Convert a tracker status report into stable CSV rows.

    Deliberately omits `representative_message`: the CSV contract is a
    fixed, narrow column set (see `TRACKER_STATUS_CSV_FIELDNAMES`) built
    for spreadsheet/scripting consumption, not full detail -- use `json`/
    `jsonl` (or `--verbose` table output) for messages.
    """
    return [
        (
            aggregate.identity,
            aggregate.health.value,
            str(aggregate.torrent_count),
            str(aggregate.endpoint_count),
            str(aggregate.healthy_count),
            str(aggregate.warning_count),
            str(aggregate.critical_count),
            str(aggregate.disabled_count),
            str(aggregate.unknown_count),
        )
        for aggregate in report.trackers
    ]


class TrackerSortField(StrEnum):
    """`trackers list --sort`'s vocabulary -- its own six columns,
    distinct from `qbit_core.shared.sorting.TorrentSortField`: a
    tracker aggregate is not a torrent, and forcing one generic field
    enum over both would be an abstraction nothing here asks for.
    """

    TRACKER = "tracker"
    TORRENTS = "torrents"
    SIZE = "size"
    UPLOADED = "uploaded"
    BUFFER = "buffer"
    RATIO = "ratio"


_TRACKER_SORT_KEY_FUNCS: dict[str, Callable[[TrackerAggregate], Any]] = {
    "tracker": lambda a: a.identity.casefold(),
    "torrents": lambda a: a.torrent_count,
    "size": lambda a: a.total_size_bytes,
    "uploaded": lambda a: a.uploaded_bytes,
    "buffer": lambda a: a.buffer_bytes,
    "ratio": lambda a: a.aggregate_ratio,
}


def sort_tracker_aggregates(
    aggregates: Sequence[TrackerAggregate],
    field: TrackerSortField,
    direction: SortDirection,
) -> tuple[TrackerAggregate, ...]:
    """Sort `aggregates` by `field`/`direction`, purely in-memory.

    Deterministic tie-break: casefolded identity, via a stable sort so
    ties resolve the same way regardless of `direction` (mirrors
    `qbit_core.shared.sorting.sort_torrent_snapshots`). `uploaded`,
    `ratio` and `buffer` can be `None`: such an aggregate is never folded
    into the comparison, and is grouped after every aggregate with a real
    value, regardless of `direction`.
    """
    key_func = _TRACKER_SORT_KEY_FUNCS[field.value]
    tie_broken = sorted(aggregates, key=lambda a: a.identity.casefold())
    present = [a for a in tie_broken if key_func(a) is not None]
    missing = [a for a in tie_broken if key_func(a) is None]
    present.sort(key=key_func, reverse=direction is SortDirection.DESCENDING)
    return tuple(present) + tuple(missing)


def parse_tracker_sort_field(value: str) -> TrackerSortField:
    """Validate a raw `--sort` value against `trackers list`'s vocabulary.

    Raises `ValueError` naming every supported field -- see
    `qbit_core.shared.sorting.parse_torrent_sort_field`.
    """
    candidate = value.strip().lower()
    try:
        return TrackerSortField(candidate)
    except ValueError:
        supported = ", ".join(sorted(f.value for f in TrackerSortField))
        raise InvalidInputError(
            f"Unknown sort field '{value}'. Supported values: {supported}.",
            code=RefusalCode.UNKNOWN_SORT_FIELD,
            value=value,
            supported=supported,
        ) from None

"""What two readings of a library say happened between them.

Pure: nothing here reads qBittorrent, a clock or a file. qBittorrent's
`uploaded` and `downloaded` counters are cumulative per torrent, so an
amount is the difference between two readings, never below zero.

Which day an amount belongs to: the local day of both readings, or, for two
readings a little apart on either side of midnight, the day that holds most
of the time between them. Otherwise it happened while nothing was read and
belongs to no day.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Container, Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta, tzinfo
from enum import StrEnum
from functools import cache, lru_cache
from typing import Any
from urllib.parse import unquote

from qbit_core.features.torrents import get_safe_tracker_details
from qbit_core.features.trackers import (
    TrackerHealth,
    classify_raw_tracker_status,
    shown_name,
    tracker_host_or_none,
)
from qbit_core.features.unregistered import are_unregistered
from qbit_core.qbit.fields import (
    get_raw_tracker_status,
    is_pseudo_tracker_marker,
)
from qbit_core.shared.selection import TorrentFilter, matches_cheap_filters
from qbit_core.shared.torrent_states import (
    TorrentSnapshot,
    build_torrent_snapshot,
)

__all__ = [
    "MIDNIGHT_SLACK_SECONDS",
    "Bucket",
    "Counter",
    "HistoryDay",
    "HistoryEvent",
    "HistoryGrouping",
    "HistoryReport",
    "HistoryRow",
    "Label",
    "LibraryReading",
    "RecordedHistory",
    "RecorderState",
    "Silence",
    "Step",
    "TorrentReading",
    "Transfer",
    "add_amount",
    "advance",
    "history_report_to_csv",
    "history_report_to_dict",
    "kept_host",
    "library_reading",
    "local_day",
    "record",
    "report_history",
]

MIDNIGHT_SLACK_SECONDS = 300
#: Two readings in a row leave no hole between them up to this far apart: an
#: hour, the longest schedule offered, and what a late run adds.
_IN_A_ROW_SECONDS = 3900


@dataclass(frozen=True)
class TorrentReading:
    """One torrent at one instant. `trackers` are hosts, never URLs, and
    `every_tracker` is `False` when the listing may not name them all.
    `refused_by` is the one tracker host that no longer registers it,
    `""` otherwise.
    """

    hash: str
    name: str
    uploaded: int | None
    downloaded: int | None
    added_at: int | None
    trackers: tuple[str, ...] = ()
    category: str = ""
    tags: tuple[str, ...] = ()
    every_tracker: bool = True
    size: int | None = None
    refused_by: str = ""


@dataclass(frozen=True)
class LibraryReading:
    """The library at `at`, or `torrents=None` when it did not answer.

    `tracker_answers` holds `True` or `False` per tracker host; a host
    left out is unknown. `unregistered` is `None` when nothing was read
    about it.
    """

    at: datetime
    torrents: tuple[TorrentReading, ...] | None
    tracker_answers: Mapping[str, bool] = field(default_factory=dict)
    unregistered: frozenset[str] | None = None


@dataclass(frozen=True)
class Counter:
    """What is kept of one torrent to measure the next amount."""

    uploaded: int | None
    downloaded: int | None
    added_at: int | None
    trackers: tuple[str, ...] = ()
    name: str = ""


@dataclass(frozen=True)
class Silence:
    """A tracker or an instance that has not answered since `since`.

    `last` is the latest reading that said something about it, `watched`
    that no two of them were more than `_IN_A_ROW_SECONDS` apart, the last
    answer before it included. `told` is `False` when it was never heard
    answering before: no event says when it began, nor how long it lasted.
    """

    since: int
    last: int
    watched: bool = True
    told: bool = True


@dataclass(frozen=True)
class RecorderState:
    """What the previous readings left behind.

    `counted_at` is the last reading the library answered, the start of
    the next amount; `seen_at` is the last reading of any kind.
    `newest_added` is the latest addition ever listed, by the clock of the
    server, which may not be this machine's. `unregistered` is `None` until
    a reading says something about it.
    """

    seen_at: int
    counted_at: int | None = None
    counters: Mapping[str, Counter] = field(default_factory=dict)
    silent_trackers: Mapping[str, Silence] = field(default_factory=dict)
    unregistered: frozenset[str] | None = None
    silence: Silence | None = None
    newest_added: int | None = None
    #: When each tracker was last heard answering, kept while a torrent has
    #: it: one never heard cannot be said to stop.
    answered: Mapping[str, int] = field(default_factory=dict)

    def saw_start(self, host: str = "") -> bool:
        """Whether `host`, or qBittorrent when empty, answered just before
        its current silence: without that, the silence may be far older than
        its date.
        """
        silence, heard = self.silence, self.counted_at
        if host:
            silence = self.silent_trackers.get(host)
            heard = self.answered.get(host)
        if silence is None or heard is None:
            return False
        return _in_a_row(heard, silence.since)


@dataclass(frozen=True)
class Transfer:
    """What one torrent sent and received, under the later reading's
    trackers, category and tags.
    """

    torrent: TorrentReading
    sent: int
    received: int


@dataclass(frozen=True)
class HistoryEvent:
    """One dated fact.

    `kind` is `arrived`, `removed`, `unregistered`, `tracker_silent`,
    `tracker_back`, `instance_silent` or `instance_back`. `seconds` is how
    long a silence lasted; `observed` is `False` when nothing was read
    about it for part of that time, or just before it. An `unregistered`
    torrent also says its `size` and the `host` of the tracker that no
    longer registers it, when they are known. What was already so when
    first read makes no event.
    """

    at: int
    kind: str
    subject: str = ""
    torrents: int = 0
    seconds: int | None = None
    observed: bool = True
    host: str = ""
    size: int | None = None


@dataclass(frozen=True)
class Step:
    """The outcome of one reading.

    `measured` says an amount could be computed, over the days `since` to
    `until`. `day` is the day it belongs to, `None` when nothing was read
    for too long to tell.
    """

    state: RecorderState
    measured: bool = False
    day: date | None = None
    since: date | None = None
    until: date | None = None
    transfers: tuple[Transfer, ...] = ()
    events: tuple[HistoryEvent, ...] = ()


#: The trackers, category and tags an amount was sent or received under.
Label = tuple[tuple[str, ...], str, tuple[str, ...]]


@dataclass
class Bucket:
    """The amounts of one day, or of one stretch with nothing read.

    Each amount is `[sent, received]`. `groups` breaks the totals down by
    label and `torrents` by hash; either may have been let go with age.
    """

    sent: int = 0
    received: int = 0
    groups: dict[Label, list[int]] = field(default_factory=dict)
    torrents: dict[str, list[int]] = field(default_factory=dict)


@dataclass
class RecordedHistory:
    """What the readings of one instance added up to.

    `days` holds the days something was measured on: a day absent from it
    is unknown, never zero. `away` holds what happened between two days
    with nothing read. `months` holds the per-torrent amounts of days old
    enough to have lost theirs, keyed `YYYY-MM`. `first` is the day the
    readings began on, `None` until two of them were compared.
    """

    state: RecorderState | None = None
    days: dict[date, Bucket] = field(default_factory=dict)
    away: dict[tuple[date, date], Bucket] = field(default_factory=dict)
    months: dict[str, dict[str, list[int]]] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    #: The label each torrent last sent or received under.
    labels: dict[str, Label] = field(default_factory=dict)
    events: list[HistoryEvent] = field(default_factory=list)
    first: date | None = None


def add_amount(
    amounts: dict[Any, list[int]], key: Any, sent: int, received: int
) -> None:
    """Add `[sent, received]` to what `amounts` holds under `key`."""
    total = amounts.setdefault(key, [0, 0])
    total[0] += sent
    total[1] += received


def record(history: RecordedHistory, step: Step) -> None:
    """Add what one reading showed to `history`, in place."""
    history.state = step.state
    history.events.extend(step.events)
    if not step.measured or step.since is None or step.until is None:
        return
    history.first = history.first or step.since
    if step.day is not None:
        bucket = history.days.setdefault(step.day, Bucket())
    elif step.transfers:
        bucket = history.away.setdefault((step.since, step.until), Bucket())
    else:
        return
    for transfer in step.transfers:
        torrent = transfer.torrent
        label = (torrent.trackers, torrent.category, torrent.tags)
        bucket.sent += transfer.sent
        bucket.received += transfer.received
        history.names[torrent.hash] = torrent.name
        history.labels[torrent.hash] = label
        add_amount(bucket.groups, label, transfer.sent, transfer.received)
        add_amount(
            bucket.torrents, torrent.hash, transfer.sent, transfer.received
        )


def local_day(moment: float, zone: tzinfo | None = None) -> date:
    """The calendar day of `moment` in `zone`, the machine's when `None`."""
    return datetime.fromtimestamp(moment, zone).date()


class HistoryGrouping(StrEnum):
    """What the amounts of a report are broken down by."""

    torrent = "torrent"
    tracker = "tracker"
    category = "category"
    tag = "tag"


@dataclass(frozen=True)
class HistoryRow:
    """One torrent, tracker, category or tag. `key` is the hash of a
    torrent, the name of the others, `""` for none.
    """

    key: str
    name: str
    sent: int
    received: int


@dataclass(frozen=True)
class HistoryDay:
    """One day. The amounts are `None` when unknown, never zero; `partial`
    says they are a minimum: part of the day was not read.
    """

    day: date
    sent: int | None = None
    received: int | None = None
    partial: bool = False


@dataclass(frozen=True)
class HistoryReport:
    """What the history says from `since` to `until`.

    `sent` and `received` are `None` when nothing is known of the period.
    `away_*` is the part of them that belongs to no day; `unlisted_*` the
    part the rows do not break down: its detail is not kept, or `selected`
    and its torrent has since moved out of the selection.
    """

    since: date
    until: date
    days: tuple[HistoryDay, ...]
    sent: int | None
    received: int | None
    away_sent: int
    away_received: int
    by: HistoryGrouping | None = None
    rows: tuple[HistoryRow, ...] = ()
    unlisted_sent: int = 0
    unlisted_received: int = 0
    events: tuple[HistoryEvent, ...] = ()
    selected: bool = False

    @property
    def days_known(self) -> int:
        return sum(1 for day in self.days if day.sent is not None)


def report_history(
    history: RecordedHistory,
    *,
    until: date,
    since: date | None = None,
    by: HistoryGrouping | None = None,
    zone: tzinfo | None = None,
    selection: TorrentFilter | None = None,
) -> HistoryReport:
    """Sum `history` from `since`, everything kept when `None`, to `until`.

    `by=None` breaks nothing down. With nothing recorded at all, the
    period is `until` alone, unknown. `selection` keeps the amounts sent
    under a matching category, tags and trackers, and nothing else of it
    applies; the events stay those of the whole library.
    """
    starts = [*history.days, *(first for first, _ in history.away)]
    earliest = min(starts, default=None)
    if since is None:
        dated = (local_day(event.at, zone) for event in history.events)
        since = min(min((*starts, *dated), default=until), until)
    amounts_of = history if selection is None else _selected(history, selection)
    known = {
        day: bucket
        for day, bucket in amounts_of.days.items()
        if since <= day <= until
    }
    away = [
        bucket
        for (first, last), bucket in amounts_of.away.items()
        if since <= first and last <= until
    ]
    buckets = [*known.values(), *away]
    sent = sum(bucket.sent for bucket in buckets) if buckets else None
    received = sum(bucket.received for bucket in buckets) if buckets else None
    rows: tuple[HistoryRow, ...] = ()
    unlisted = (0, 0)
    if by is not None:
        amounts, covered = _break_down(amounts_of, buckets, by, since, earliest)
        rows = tuple(
            sorted(
                (
                    HistoryRow(
                        key,
                        (
                            history.names.get(key, key)
                            if by is HistoryGrouping.torrent
                            else key
                        ),
                        up,
                        down,
                    )
                    for key, (up, down) in amounts.items()
                ),
                key=lambda row: (-row.sent, -row.received, row.name, row.key),
            )
        )
        unlisted = (
            max(0, (sent or 0) - covered[0]),
            max(0, (received or 0) - covered[1]),
        )
    events = sorted(
        (
            event
            for event in history.events
            if since <= local_day(event.at, zone) <= until
        ),
        key=lambda event: event.at,
    )
    return HistoryReport(
        since=since,
        until=until,
        days=_days(history, known, since, until, zone),
        sent=sent,
        received=received,
        away_sent=sum(bucket.sent for bucket in away),
        away_received=sum(bucket.received for bucket in away),
        by=by,
        rows=rows,
        unlisted_sent=unlisted[0],
        unlisted_received=unlisted[1],
        events=tuple(events),
        selected=selection is not None,
    )


def _selected(
    history: RecordedHistory, selection: TorrentFilter
) -> RecordedHistory:
    """The amounts of `history` sent under a label `selection` keeps.

    A day whose amounts by label were let go is left out: unknown, never
    zero. A torrent whose label was never kept is not a row.
    """

    def matches(label: Label) -> bool:
        trackers, category, tags = label
        if selection.trackers and not any(
            host in trackers for host in selection.trackers
        ):
            return False
        if any(host in trackers for host in selection.trackers_excluded):
            return False
        listed = {"category": category, "tags": ",".join(tags)}
        return matches_cheap_filters(listed, selection)

    kept: dict[Label, bool] = {}

    def keeps(label: Label) -> bool:
        if label not in kept:
            kept[label] = matches(label)
        return kept[label]

    chosen = {key for key, label in history.labels.items() if keeps(label)}

    def rows(amounts: dict[str, list[int]]) -> dict[str, list[int]]:
        return {key: total for key, total in amounts.items() if key in chosen}

    def narrowed(buckets: dict[Any, Bucket]) -> dict[Any, Bucket]:
        found: dict[Any, Bucket] = {}
        for when, bucket in buckets.items():
            if not bucket.groups and (bucket.sent or bucket.received):
                continue
            groups = {
                label: total
                for label, total in bucket.groups.items()
                if keeps(label)
            }
            found[when] = Bucket(
                sent=sum(total[0] for total in groups.values()),
                received=sum(total[1] for total in groups.values()),
                groups=groups,
                torrents=rows(bucket.torrents),
            )
        return found

    return replace(
        history,
        days=narrowed(history.days),
        away=narrowed(history.away),
        months={key: rows(found) for key, found in history.months.items()},
    )


def _break_down(
    history: RecordedHistory,
    buckets: list[Bucket],
    by: HistoryGrouping,
    since: date,
    earliest: date | None,
) -> tuple[dict[str, list[int]], list[int]]:
    """The amounts per key, and how much of the total they account for.

    A torrent on two trackers, or with two tags, counts under both.
    """
    amounts: dict[str, list[int]] = {}
    covered = [0, 0]

    def count(keys: Iterable[str], sent: int, received: int) -> None:
        for key in keys:
            add_amount(amounts, key, sent, received)
        covered[0] += sent
        covered[1] += received

    if by is not HistoryGrouping.torrent:
        for bucket in buckets:
            for (trackers, category, tags), total in bucket.groups.items():
                if by is HistoryGrouping.tracker:
                    count(trackers or ("",), *total)
                elif by is HistoryGrouping.tag:
                    count(tags or ("",), *total)
                else:
                    count((category,), *total)
        return amounts, covered
    for bucket in buckets:
        for torrent_hash, total in bucket.torrents.items():
            count((torrent_hash,), *total)
    # A month cannot be cut: it counts when nothing in it is before `since`.
    everything = earliest is not None and since <= earliest
    for month, per_torrent in history.months.items():
        if everything or date.fromisoformat(f"{month}-01") >= since:
            for torrent_hash, total in per_torrent.items():
                count((torrent_hash,), *total)
    return amounts, covered


def _days(
    history: RecordedHistory,
    known: Mapping[date, Bucket],
    since: date,
    until: date,
    zone: tzinfo | None,
) -> tuple[HistoryDay, ...]:
    """Every day of the period, the unknown ones included."""
    counted_at = history.state and history.state.counted_at
    stopped = None if counted_at is None else local_day(counted_at, zone)
    spans = sorted(history.away)
    reached = date.min
    started = 0
    days: list[HistoryDay] = []
    for offset in range((until - since).days + 1):
        day = since + timedelta(days=offset)
        while started < len(spans) and spans[started][0] <= day:
            reached = max(reached, spans[started][1])
            started += 1
        bucket = known.get(day)
        partial = (
            day <= reached
            or day == history.first
            or (day == stopped and day < until)
        )
        days.append(
            HistoryDay(day)
            if bucket is None
            else HistoryDay(day, bucket.sent, bucket.received, partial)
        )
    return tuple(days)


def history_report_to_dict(
    report: HistoryReport, *, zone: tzinfo | None = None
) -> dict[str, Any]:
    """The JSON shape of a report: its rows when it has a breakdown, its
    days otherwise. An unknown amount is `null`.
    """
    payload: dict[str, Any] = {
        "since": report.since.isoformat(),
        "until": report.until.isoformat(),
        "days_known": report.days_known,
        "days_total": len(report.days),
        "sent_bytes": report.sent,
        "received_bytes": report.received,
        "while_not_recording": {
            "sent_bytes": report.away_sent,
            "received_bytes": report.away_received,
        },
        "events": [
            asdict(event)
            | {
                "at": datetime.fromtimestamp(event.at, zone)
                .astimezone(zone)
                .isoformat()
            }
            for event in report.events
        ],
    }
    if report.by is None:
        payload["days"] = [
            {
                "day": day.day.isoformat(),
                "sent_bytes": day.sent,
                "received_bytes": day.received,
                "partial": day.partial,
            }
            for day in report.days
        ]
        return payload
    payload["by"] = report.by.value
    payload["rows"] = [
        {
            "key": row.key,
            "name": row.name,
            "sent_bytes": row.sent,
            "received_bytes": row.received,
        }
        for row in report.rows
    ]
    payload["not_broken_down"] = {
        "sent_bytes": report.unlisted_sent,
        "received_bytes": report.unlisted_received,
    }
    return payload


def history_report_to_csv(
    report: HistoryReport,
) -> tuple[list[str], list[tuple[str, ...]]]:
    """The header and rows of the one table a CSV holds: the breakdown, or
    the days, where an unknown amount is an empty cell.
    """
    if report.by is not None:
        return ["key", "name", "sent_bytes", "received_bytes"], [
            (row.key, row.name, str(row.sent), str(row.received))
            for row in report.rows
        ]
    return ["day", "sent_bytes", "received_bytes", "partial"], [
        (
            day.day.isoformat(),
            "" if day.sent is None else str(day.sent),
            "" if day.received is None else str(day.received),
            "true" if day.partial else "false",
        )
        for day in report.days
    ]


def library_reading(
    items: Iterable[Any] | None,
    *,
    at: datetime,
    tracker_answers: Mapping[str, bool] | None = None,
    snapshots: Iterable[TorrentSnapshot] | None = None,
) -> LibraryReading:
    """Reduce a `torrents/info` listing to what history keeps. No call.

    An announce URL is reduced to its host here, before anything holds
    it. The hosts come from the `trackers` of a listing asked with
    `include_trackers`, else from `magnet_uri`, which qBittorrent writes
    with every tracker, else from `tracker`, which names one at most.
    Only the first also says which torrents a tracker no longer
    registers. A caller that already built the snapshots of `items`, in
    the same order, passes them: building them is most of the cost.
    """
    answers = dict(tracker_answers or {})
    if items is None:
        return LibraryReading(at=at, torrents=None, tracker_answers=answers)
    torrents: list[TorrentReading] = []
    unregistered: set[str] = set()
    detailed = False
    listed = list(items)
    built = (
        map(build_torrent_snapshot, listed) if snapshots is None else snapshots
    )
    # The torrents of a tracker repeat its address. Kept for this listing
    # only: it holds a passkey.
    host_of, decoded = cache(_announce_host), cache(unquote)
    for item, snapshot in zip(listed, built, strict=True):
        endpoints = item.get("trackers")
        if endpoints is None:
            urls, every_tracker = _announce_urls(item, host_of, decoded)
        else:
            detailed = True
            urls = [endpoint.get("url") or "" for endpoint in endpoints]
            every_tracker = True
        refused_by = ""
        if endpoints is not None and are_unregistered(
            get_safe_tracker_details(endpoints)
        ):
            unregistered.add(snapshot.hash)
            refused_by = _only_host(endpoints)
        hosts = {host_of(url) for url in urls if url}
        added = snapshot.added_at
        torrents.append(
            TorrentReading(
                hash=snapshot.hash,
                name=_label(snapshot.name),
                uploaded=snapshot.uploaded,
                downloaded=snapshot.downloaded,
                added_at=None if added is None else int(added.timestamp()),
                trackers=tuple(sorted(host for host in hosts if host)),
                category=_label(snapshot.category),
                tags=tuple(_label(tag) for tag in snapshot.tags),
                every_tracker=every_tracker,
                size=snapshot.size if snapshot.size > 0 else None,
                refused_by=refused_by,
            )
        )
    return LibraryReading(
        at=at,
        torrents=tuple(torrents),
        tracker_answers=answers,
        unregistered=frozenset(unregistered) if detailed else None,
    )


def _announce_host(url: str) -> str | None:
    """The host of an announce URL, unless what stands for it could be
    anything else: without a scheme, or badly cut, that can be a passkey.
    """
    host = tracker_host_or_none(url) if "://" in url else None
    return host if host and re.fullmatch(r"[\w.:-]+", host) else None


def kept_host(host: str) -> str:
    """`host` when the masking reads it back as itself, else `""`: what the
    history keeps of a tracker, as written and as read again.
    """
    # A DNS name of 253 characters and its port.
    if len(host) > 259 or _announce_host(f"https://{host}") != host:
        return ""
    return host


def _only_host(endpoints: Iterable[Any]) -> str:
    """The one host of the trackers in use, `""` when there are several or
    one of them cannot be shown."""
    hosts = set()
    for endpoint in endpoints:
        url = endpoint.get("url") or ""
        health = classify_raw_tracker_status(get_raw_tracker_status(endpoint))[
            0
        ]
        if (
            url
            and not is_pseudo_tracker_marker(url)
            and health is not TrackerHealth.DISABLED
        ):
            hosts.add(_announce_host(url))
    host = hosts.pop() if len(hosts) == 1 else None
    return kept_host(host) if host else ""


def _announce_urls(
    item: Any,
    host_of: Callable[[str], str | None],
    decoded: Callable[[str], str],
) -> tuple[list[str], bool]:
    """The announce URLs a listed torrent names, and whether that is all."""
    magnet = item.get("magnet_uri")
    if isinstance(magnet, str) and magnet.startswith("magnet:"):
        # Web seeds come last, and their address may hold a `&` of its own.
        parts = magnet.partition("&ws=")[0].split("&")
        urls = [decoded(p[3:]) for p in parts if p.startswith("tr=")]
        if any(host_of(url) for url in urls):
            return urls, True
    current = item.get("tracker")
    urls = [current] if current else []
    return urls, item.get("trackers_count") == len(urls)


def _label(text: str) -> str:
    """Keep no link, plain or percent-encoded, in a name, category or tag:
    an announce URL carries a passkey.
    """
    try:
        return _without_a_link(text)
    except ValueError:
        return "(link)"


# Every listing repeats the names of the one before. One taken for a link
# raises: an answer is kept as long as qbit-ops runs, an exception is not.
@lru_cache(maxsize=1 << 15)
def _without_a_link(text: str) -> str:
    lowered = text.lower()
    if (
        "://" in lowered
        or "%3a%2f%2f" in lowered
        or "passkey=" in lowered
        or shown_name(text) != text
    ):
        raise ValueError
    return text


def advance(
    state: RecorderState | None,
    reading: LibraryReading,
    *,
    zone: tzinfo | None = None,
) -> Step:
    """Apply `reading` to what the previous ones left in `state`."""
    at = int(reading.at.timestamp())
    previous = state or RecorderState(seen_at=at)
    torrents = None
    if reading.torrents is not None:
        torrents = tuple(
            _with_known_trackers(torrent, previous.counters.get(torrent.hash))
            for torrent in reading.torrents
        )
    carried: dict[str, int] = {}
    for one in previous.counters.values() if torrents is None else torrents:
        for host in one.trackers:
            carried[host] = carried.get(host, 0) + 1
    silent_trackers = dict(previous.silent_trackers)
    events = _tracker_events(
        reading, carried, at, silent_trackers, previous.answered
    )
    answered = _last_answers(
        previous.answered, reading, at, {*silent_trackers, *carried}
    )

    silence = previous.silence
    if silence is not None:
        silence = _heard(silence, at)

    if torrents is None:
        if silence is None:
            silence = _begun(at, previous.counted_at)
            if silence.told:
                events.append(HistoryEvent(at=at, kind="instance_silent"))
        return Step(
            state=RecorderState(
                seen_at=at,
                counted_at=previous.counted_at,
                counters=previous.counters,
                silent_trackers=silent_trackers,
                unregistered=previous.unregistered,
                silence=silence,
                newest_added=previous.newest_added,
                answered=answered,
            ),
            events=tuple(events),
        )

    if silence is not None and silence.told:
        events.append(_back("instance_back", at, silence))

    counted_at = previous.counted_at
    newest = previous.newest_added
    counters: dict[str, Counter] = {}
    transfers: list[Transfer] = []
    for torrent in torrents:
        before = previous.counters.get(torrent.hash)
        if _arrived(before, torrent, at, counted_at, newest):
            # Added since the last reading: its counters started at zero.
            added_at = torrent.added_at or at
            events.append(
                HistoryEvent(
                    at=max(counted_at or at, min(at, added_at)),
                    kind="arrived",
                    subject=torrent.name,
                    torrents=1,
                )
            )
            before = Counter(0, 0, added_at)
        counters[torrent.hash] = Counter(
            _known(torrent.uploaded, before.uploaded if before else None),
            _known(torrent.downloaded, before.downloaded if before else None),
            torrent.added_at,
            torrent.trackers,
            torrent.name,
        )
        if before is None:
            continue
        sent = _increase(before.uploaded, torrent.uploaded)
        received = _increase(before.downloaded, torrent.downloaded)
        if sent or received:
            transfers.append(Transfer(torrent, sent, received))
    events.extend(
        HistoryEvent(
            at=at, kind="removed", subject=gone.name or key, torrents=1
        )
        for key, gone in previous.counters.items()
        if key not in counters
    )

    unregistered = previous.unregistered
    if reading.unregistered is not None:
        unregistered = reading.unregistered
        known = previous.unregistered
        new = frozenset() if known is None else unregistered - known
        events.extend(
            HistoryEvent(
                at=at,
                kind="unregistered",
                subject=torrent.name,
                torrents=1,
                host=torrent.refused_by,
                size=torrent.size,
            )
            for torrent in torrents
            if torrent.hash in new
        )

    after = RecorderState(
        seen_at=at,
        counted_at=at,
        counters=counters,
        silent_trackers=silent_trackers,
        unregistered=unregistered,
        newest_added=max(
            (
                added
                for added in (newest, *(t.added_at for t in torrents))
                if added is not None
            ),
            default=None,
        ),
        answered=answered,
    )
    if counted_at is None:
        return Step(state=after, events=tuple(events))
    return Step(
        state=after,
        measured=True,
        day=_day_between(counted_at, at, zone),
        since=local_day(counted_at, zone),
        until=local_day(at, zone),
        transfers=tuple(transfers),
        events=tuple(events),
    )


def _day_between(earlier: int, later: int, zone: tzinfo | None) -> date | None:
    """The day an amount measured between two readings belongs to, `None`
    when they are on two days and too far apart to tell."""
    since, until = local_day(earlier, zone), local_day(later, zone)
    if since == until:
        return until
    if not _in_a_row(earlier, later):
        return None
    start = datetime(until.year, until.month, until.day, tzinfo=zone)
    midnight = start.timestamp()
    return since if midnight - earlier > later - midnight else until


def _with_known_trackers(
    torrent: TorrentReading, before: Counter | None
) -> TorrentReading:
    """`torrent` with the trackers last known, when the listing may leave
    some out and names none that was not among them.
    """
    if torrent.every_tracker or before is None:
        return torrent
    if not set(torrent.trackers) <= set(before.trackers):
        return torrent
    return replace(torrent, trackers=before.trackers)


def _arrived(
    before: Counter | None,
    torrent: TorrentReading,
    at: int,
    counted_at: int | None,
    newest_added: int | None,
) -> bool:
    """Whether `torrent` was added, or removed and added again, since the
    last reading.

    A torrent never read is compared with the server's own clock, this
    machine's only while no addition date has been seen.
    """
    if counted_at is None or torrent.added_at is None:
        return False
    if before is not None:
        return (
            before.added_at is not None and torrent.added_at > before.added_at
        )
    newest = counted_at if newest_added is None else newest_added
    if torrent.added_at > newest:
        return True
    # A date the last reading was too early for: the server clock was ahead,
    # and later additions may never pass it. Then this machine's clock tells.
    return (
        not _close(counted_at, newest)
        and counted_at < torrent.added_at
        and _close(at, torrent.added_at)
    )


def _heard(silence: Silence, at: int) -> Silence:
    """`silence` once a reading at `at` says something about it."""
    watched = silence.watched and _in_a_row(silence.last, at)
    return replace(silence, last=at, watched=watched)


def _begun(at: int, answered: int | None) -> Silence:
    """The silence first read at `at`, after the last answer at `answered`."""
    if answered is None:
        return Silence(at, at, watched=False, told=False)
    return Silence(at, at, watched=_in_a_row(answered, at))


def _back(
    kind: str, at: int, silence: Silence, subject: str = "", torrents: int = 0
) -> HistoryEvent:
    return HistoryEvent(
        at=at,
        kind=kind,
        subject=subject,
        torrents=torrents,
        seconds=at - silence.since,
        observed=silence.watched,
    )


def _tracker_events(
    reading: LibraryReading,
    carried: Mapping[str, int],
    at: int,
    silent: dict[str, Silence],
    answered: Mapping[str, int],
) -> list[HistoryEvent]:
    """Name the trackers that stopped or resumed, updating `silent`."""
    events: list[HistoryEvent] = []
    for host, answers in sorted(reading.tracker_answers.items()):
        silence = silent.get(host)
        if silence is not None:
            silence = silent[host] = _heard(silence, at)
        count = carried.get(host, 0)
        if answers is False and silence is None:
            silence = silent[host] = _begun(at, answered.get(host))
            if silence.told:
                events.append(
                    HistoryEvent(
                        at=at,
                        kind="tracker_silent",
                        subject=host,
                        torrents=count,
                    )
                )
        elif answers is True and silence is not None:
            del silent[host]
            if silence.told:
                events.append(_back("tracker_back", at, silence, host, count))
    return events


def _last_answers(
    before: Mapping[str, int],
    reading: LibraryReading,
    at: int,
    kept: Container[str],
) -> dict[str, int]:
    """When each tracker was last heard answering, once `reading` is heard:
    those `kept` and the recent ones.
    """
    heard = dict(before)
    for host, answers in reading.tracker_answers.items():
        if answers:
            heard[host] = at
    return {
        host: when
        for host, when in heard.items()
        if host in kept or _in_a_row(when, at)
    }


def _close(earlier: int, later: int) -> bool:
    return later - earlier <= MIDNIGHT_SLACK_SECONDS


def _in_a_row(earlier: int, later: int) -> bool:
    return later - earlier <= _IN_A_ROW_SECONDS


def _known(value: int | None, fallback: int | None) -> int | None:
    return fallback if value is None else value


def _increase(before: int | None, after: int | None) -> int:
    """What a counter gained: nothing when either end is unknown or when
    it went back.
    """
    if before is None or after is None:
        return 0
    return max(0, after - before)

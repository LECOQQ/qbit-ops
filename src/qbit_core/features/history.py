"""What two readings of a library say happened between them.

Pure: nothing here reads qBittorrent, a clock or a file. qBittorrent's
`uploaded` and `downloaded` counters are cumulative per torrent, so an
amount is the difference between two readings, never below zero.

Which day an amount belongs to: the local day of the later reading when
both readings are on that day, or at most `MIDNIGHT_SLACK_SECONDS` apart.
Otherwise it happened while nothing was read and belongs to no day.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, tzinfo
from typing import Any

from qbit_core.features.torrents import get_safe_tracker_details
from qbit_core.features.trackers import tracker_host_or_none
from qbit_core.features.unregistered import are_unregistered
from qbit_core.shared.torrent_states import (
    TorrentSnapshot,
    build_torrent_snapshot,
)

__all__ = [
    "MIDNIGHT_SLACK_SECONDS",
    "Bucket",
    "Counter",
    "HistoryEvent",
    "Label",
    "LibraryReading",
    "RecordedHistory",
    "RecorderState",
    "Step",
    "TorrentReading",
    "Transfer",
    "add_amount",
    "advance",
    "library_reading",
    "local_day",
    "record",
]

MIDNIGHT_SLACK_SECONDS = 300


@dataclass(frozen=True)
class TorrentReading:
    """One torrent at one instant. `trackers` are hosts, never URLs."""

    hash: str
    name: str
    uploaded: int | None
    downloaded: int | None
    added_at: int | None
    trackers: tuple[str, ...] = ()
    category: str = ""
    tags: tuple[str, ...] = ()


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


@dataclass(frozen=True)
class RecorderState:
    """What the previous readings left behind.

    `counted_at` is the last reading the library answered, the start of
    the next amount; `seen_at` is the last reading of any kind.
    """

    seen_at: int
    counted_at: int | None = None
    counters: Mapping[str, Counter] = field(default_factory=dict)
    silent_trackers: Mapping[str, int] = field(default_factory=dict)
    unregistered: frozenset[str] = frozenset()
    silent_since: int | None = None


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

    `kind` is `arrived`, `unregistered`, `tracker_silent`, `tracker_back`,
    `instance_silent` or `instance_back`. `seconds` is how long a silence
    lasted; `observed` is `False` when nothing was read for part of it.
    """

    at: int
    kind: str
    subject: str = ""
    torrents: int = 0
    seconds: int | None = None
    observed: bool = True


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
    enough to have lost theirs, keyed `YYYY-MM`.
    """

    state: RecorderState | None = None
    days: dict[date, Bucket] = field(default_factory=dict)
    away: dict[tuple[date, date], Bucket] = field(default_factory=dict)
    months: dict[str, dict[str, list[int]]] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)
    events: list[HistoryEvent] = field(default_factory=list)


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
        add_amount(bucket.groups, label, transfer.sent, transfer.received)
        add_amount(
            bucket.torrents, torrent.hash, transfer.sent, transfer.received
        )


def local_day(moment: float, zone: tzinfo | None = None) -> date:
    """The calendar day of `moment` in `zone`, the machine's when `None`."""
    return datetime.fromtimestamp(moment, zone).date()


def library_reading(
    items: Iterable[Any] | None,
    *,
    at: datetime,
    tracker_answers: Mapping[str, bool] | None = None,
    snapshots: Iterable[TorrentSnapshot] | None = None,
) -> LibraryReading:
    """Reduce a `torrents/info` listing to what history keeps. No call.

    An announce URL is reduced to its host here, before anything holds
    it. A listing asked with `include_trackers` also says which torrents
    a tracker no longer registers. A caller that already built the
    snapshots of `items`, in the same order, passes them: building them
    is most of the cost.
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
    for item, snapshot in zip(listed, built, strict=True):
        endpoints = item.get("trackers")
        if endpoints is None:
            urls = [item.get("tracker") or ""]
        else:
            detailed = True
            urls = [endpoint.get("url") or "" for endpoint in endpoints]
            if are_unregistered(get_safe_tracker_details(endpoints)):
                unregistered.add(snapshot.hash)
        hosts = {tracker_host_or_none(url) for url in urls if url}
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
            )
        )
    return LibraryReading(
        at=at,
        torrents=tuple(torrents),
        tracker_answers=answers,
        unregistered=frozenset(unregistered) if detailed else None,
    )


def _label(text: str) -> str:
    """Keep no link, plain or percent-encoded, in a name, category or tag:
    an announce URL carries a passkey.
    """
    lowered = text.lower()
    if "://" in lowered or "%3a%2f%2f" in lowered or "passkey=" in lowered:
        return "(link)"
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
    silent_trackers = dict(previous.silent_trackers)
    events = _tracker_events(previous, reading, at, silent_trackers)

    if reading.torrents is None:
        since_silent = previous.silent_since
        if since_silent is None:
            events.append(HistoryEvent(at=at, kind="instance_silent"))
            since_silent = at
        return Step(
            state=RecorderState(
                seen_at=at,
                counted_at=previous.counted_at,
                counters=previous.counters,
                silent_trackers=silent_trackers,
                unregistered=previous.unregistered,
                silent_since=since_silent,
            ),
            events=tuple(events),
        )

    if previous.silent_since is not None:
        events.append(
            HistoryEvent(
                at=at,
                kind="instance_back",
                seconds=at - previous.silent_since,
                observed=_close(previous.seen_at, at),
            )
        )

    counted_at = previous.counted_at
    counters: dict[str, Counter] = {}
    transfers: list[Transfer] = []
    for torrent in reading.torrents:
        before = previous.counters.get(torrent.hash)
        if _arrived(before, torrent, counted_at):
            # Added since the last reading: its counters started at zero.
            added_at = torrent.added_at
            events.append(
                HistoryEvent(
                    at=at if added_at is None else min(at, added_at),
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
        )
        if before is None:
            continue
        sent = _increase(before.uploaded, torrent.uploaded)
        received = _increase(before.downloaded, torrent.downloaded)
        if sent or received:
            transfers.append(Transfer(torrent, sent, received))

    unregistered = previous.unregistered
    if reading.unregistered is not None:
        unregistered = reading.unregistered
        new = unregistered - previous.unregistered
        events.extend(
            HistoryEvent(
                at=at, kind="unregistered", subject=torrent.name, torrents=1
            )
            for torrent in reading.torrents
            if torrent.hash in new
        )

    after = RecorderState(
        seen_at=at,
        counted_at=at,
        counters=counters,
        silent_trackers=silent_trackers,
        unregistered=unregistered,
    )
    if counted_at is None:
        return Step(state=after, events=tuple(events))
    since = local_day(counted_at, zone)
    until = local_day(at, zone)
    return Step(
        state=after,
        measured=True,
        day=until if since == until or _close(counted_at, at) else None,
        since=since,
        until=until,
        transfers=tuple(transfers),
        events=tuple(events),
    )


def _arrived(
    before: Counter | None,
    torrent: TorrentReading,
    counted_at: int | None,
) -> bool:
    """Whether `torrent` was added, or removed and added again, since the
    last reading.
    """
    if counted_at is None or torrent.added_at is None:
        return False
    if before is None:
        return torrent.added_at > counted_at
    return before.added_at is not None and torrent.added_at > before.added_at


def _tracker_events(
    previous: RecorderState,
    reading: LibraryReading,
    at: int,
    silent: dict[str, int],
) -> list[HistoryEvent]:
    """Name the trackers that stopped or resumed, updating `silent`."""
    if not reading.tracker_answers:
        return []
    carried: dict[str, int] = {}
    for torrent in reading.torrents or ():
        for host in torrent.trackers:
            carried[host] = carried.get(host, 0) + 1
    events: list[HistoryEvent] = []
    for host, answers in sorted(reading.tracker_answers.items()):
        since = silent.get(host)
        if answers is False and since is None:
            silent[host] = at
            events.append(
                HistoryEvent(
                    at=at,
                    kind="tracker_silent",
                    subject=host,
                    torrents=carried.get(host, 0),
                )
            )
        elif answers is True and since is not None:
            del silent[host]
            events.append(
                HistoryEvent(
                    at=at,
                    kind="tracker_back",
                    subject=host,
                    torrents=carried.get(host, 0),
                    seconds=at - since,
                    observed=_close(previous.seen_at, at),
                )
            )
    return events


def _close(earlier: int, later: int) -> bool:
    return later - earlier <= MIDNIGHT_SLACK_SECONDS


def _known(value: int | None, fallback: int | None) -> int | None:
    return fallback if value is None else value


def _increase(before: int | None, after: int | None) -> int:
    """What a counter gained: nothing when either end is unknown or when
    it went back.
    """
    if before is None or after is None:
        return 0
    return max(0, after - before)

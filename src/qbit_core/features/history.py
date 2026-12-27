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
from qbit_core.shared.torrent_states import build_torrent_snapshot

__all__ = [
    "MIDNIGHT_SLACK_SECONDS",
    "Counter",
    "LibraryReading",
    "RecorderState",
    "Step",
    "TorrentReading",
    "Transfer",
    "advance",
    "library_reading",
    "local_day",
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


@dataclass(frozen=True)
class Transfer:
    """What one torrent sent and received, under the later reading's
    trackers, category and tags.
    """

    torrent: TorrentReading
    sent: int
    received: int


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


def local_day(moment: float, zone: tzinfo | None = None) -> date:
    """The calendar day of `moment` in `zone`, the machine's when `None`."""
    return datetime.fromtimestamp(moment, zone).date()


def library_reading(
    items: Iterable[Any] | None,
    *,
    at: datetime,
    tracker_answers: Mapping[str, bool] | None = None,
) -> LibraryReading:
    """Reduce a `torrents/info` listing to what history keeps. No call.

    An announce URL is reduced to its host here, before anything holds
    it. A listing asked with `include_trackers` also says which torrents
    a tracker no longer registers.
    """
    answers = dict(tracker_answers or {})
    if items is None:
        return LibraryReading(at=at, torrents=None, tracker_answers=answers)
    torrents: list[TorrentReading] = []
    unregistered: set[str] = set()
    detailed = False
    for item in items:
        snapshot = build_torrent_snapshot(item)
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
    if reading.torrents is None:
        return Step(
            state=RecorderState(
                seen_at=at,
                counted_at=previous.counted_at,
                counters=previous.counters,
            )
        )

    counted_at = previous.counted_at
    counters: dict[str, Counter] = {}
    transfers: list[Transfer] = []
    for torrent in reading.torrents:
        before = previous.counters.get(torrent.hash)
        if _arrived(before, torrent, counted_at):
            # Added since the last reading: its counters started at zero.
            before = Counter(0, 0, torrent.added_at)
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

    after = RecorderState(seen_at=at, counted_at=at, counters=counters)
    if counted_at is None:
        return Step(state=after)
    since = local_day(counted_at, zone)
    until = local_day(at, zone)
    return Step(
        state=after,
        measured=True,
        day=until if since == until or _close(counted_at, at) else None,
        since=since,
        until=until,
        transfers=tuple(transfers),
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

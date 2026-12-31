"""What the overview says of the library, read from the last refresh."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from functools import lru_cache
from typing import NamedTuple

from packaging.version import InvalidVersion, Version

from qbit_core.features.history import RecordedHistory
from qbit_core.features.peers import (
    CountryTraffic,
    PeerGroup,
    PeerTraffic,
    TorrentTraffic,
    merge_peer_traffic,
)
from qbit_core.features.space import DiskFreeSpace, free_space_by_disk
from qbit_core.features.status import InstanceStats
from qbit_core.shared.torrent_states import TorrentSnapshot, TorrentVerdict
from qbit_ops.tui.canvas.figures import (
    counted,
    plural,
    short_rate,
    time_left,
)
from qbit_ops.tui.canvas.frame import (
    clipped,
    spelled,
    torrent_name,
    tracker_host,
    width_of,
)
from qbit_ops.tui.canvas.pages.history_data import (
    local_today,
    today_together,
)
from qbit_ops.tui.canvas.pages.torrents_data import (
    is_seed,
    judged,
    seconds_left,
    seeds_of,
    unseeded,
)
from qbit_ops.tui.canvas.together import key, split
from qbit_ops.tui.data import TrackerReading
from qbit_ops.tui.state import TuiState

#: From this Web API, qBittorrent 5.2, a refusal has a status of its own.
_REFUSAL_TOLD = Version("2.14.1")
MOVING_SHOWN = 2
ATTENTION_SHOWN = 4
#: Cells a line of "Needs you" has on the narrowest screen.
_ATTENTION_WIDTH = 24


class Severity(Enum):
    ERROR = "×"
    WARNING = "!"


@dataclass(frozen=True)
class Attention:
    """Something that waits for someone, and why. `torrent_hash` is the
    first torrent concerned, none when it is the instance itself; `tracker`
    is the host of the first silent tracker. `lost` names the unregistered
    torrents it counts, `partial` when there may be more. `brief` is the
    word a small window has room for beside the title."""

    severity: Severity
    title: str
    detail: str
    torrent_hash: str = ""
    tracker: str = ""
    lost: tuple[str, ...] = ()
    partial: bool = False
    brief: str = ""


class Moving(NamedTuple):
    """A line of "Arriving" or of "Sending": `said` is its time left or its
    rate, `part` how far its bar goes."""

    torrent_hash: str
    name: str
    said: str
    part: float


class Source(NamedTuple):
    """An instance the overview reads. `instance` is empty while a single
    one is on screen; a torrent is named by `together.key`."""

    instance: str
    state: TuiState
    library: Sequence[TorrentSnapshot]


@dataclass(frozen=True)
class Disk:
    """`free_bytes` is `None` when qBittorrent does not say."""

    label: str
    free_bytes: int | None


@dataclass(frozen=True)
class OverviewData:
    """`sent_bytes` and `received_bytes` are of today, `None` when nothing
    of it is known, `partial` when an instance is left out of them; `ratio`
    counts from the first day of the instance."""

    seeding: int = 0
    torrents: int = 0
    sent_bytes: int | None = None
    received_bytes: int | None = None
    partial: bool = False
    ratio: float | None = None
    limited: bool = False
    attention: tuple[Attention, ...] = ()
    arriving: tuple[Moving, ...] = ()
    sending: tuple[Moving, ...] = ()
    disks: tuple[Disk, ...] = ()

    def moving(self, sends: bool) -> tuple[Moving, ...]:
        return self.sending if sends else self.arriving


def read_overview(
    state: TuiState, library: Sequence[TorrentSnapshot]
) -> OverviewData:
    instance = state.instance_stats
    if state.status is None or instance is None:
        return OverviewData()
    return replace(
        _summed([(Source("", state, library), instance)]),
        ratio=instance.all_time_ratio,
        disks=_disks(instance, state.free_space.current),
    )


def read_together(sources: Sequence[Source]) -> OverviewData:
    """Every instance as one, each as far as it was read."""
    read = [
        (source, source.state.instance_stats)
        for source in sources
        if source.state.status is not None
        and source.state.instance_stats is not None
    ]
    if not read:
        return OverviewData()
    sent = sum(stats.all_time_uploaded_bytes for _, stats in read)
    received = sum(stats.all_time_downloaded_bytes for _, stats in read)
    return replace(
        _summed(read),
        ratio=sent / received if received else None,
        disks=tuple(
            Disk(spelled(source.instance), stats.free_space_bytes)
            for source, stats in read
        ),
    )


def _summed(read: list[tuple[Source, InstanceStats]]) -> OverviewData:
    """What one instance and several say alike."""
    # Today, from the history each recorded, as the instances window has it.
    histories = [
        source.state.history.value or RecordedHistory()
        for source, _ in read
        if source.state.history.value is not None
        or source.state.history.failure is not None
    ]
    today = today_together(histories, len(read) - len(histories), local_today())
    return OverviewData(
        seeding=sum(
            is_seed(torrent) is True
            for source, _ in read
            for torrent in source.library
        ),
        torrents=sum(len(source.library) for source, _ in read),
        sent_bytes=today.sent,
        received_bytes=today.received,
        partial=today.partial,
        limited=all(stats.alternative_limits_enabled for _, stats in read),
        attention=_attention(read),
        arriving=_arriving(read),
        sending=_sending(read),
    )


def merged_traffic(
    traffics: Iterable[tuple[str, PeerTraffic]],
) -> PeerTraffic:
    """The peers of every instance by country, each torrent named by
    `together.key`."""
    found = tuple(traffics)
    merged = merge_peer_traffic(
        _on_instance(instance, reading)
        for instance, traffic in found
        for country in traffic.countries
        for reading in country.torrents
    )
    unplaced = sum(traffic.unplaced_peers for _, traffic in found)
    return replace(merged, unplaced_peers=unplaced)


def _on_instance(instance: str, reading: TorrentTraffic) -> TorrentTraffic:
    """`reading` and its peers, their torrent named by `together.key`."""
    name = key(instance, reading.torrent_hash)
    connected = tuple(
        replace(peer, torrent_hash=name) for peer in reading.connected
    )
    return replace(reading, torrent_hash=name, connected=connected)


#: How a peer was found, by the source `qbit_core` names. qBittorrent says
#: nothing of a tracker, nor of a peer kept from an earlier session or
#: added by hand: the three share the words for "not said".
FOUND_BY = {
    "": "Tracker/Other",
    "dht": "DHT",
    "peer_exchange": "Peer Exchange",
    "local_discovery": "Local Discovery",
    "incoming": "Incoming",
}

_CLIENT_ROWS = 5


def rate_words(rate: int) -> str:
    """A rate that moves, its number and its unit apart: `3.5 M`."""
    said = short_rate(rate)
    return f"{said[:-1]} {said[-1]}"


def client_rows(groups: Sequence[PeerGroup]) -> tuple[tuple[str, int], ...]:
    """Five clients at most and their peers: past that, the first four and
    the rest together."""
    named = [(group.name or "Unknown", group.peers) for group in groups]
    shown = [row for row in named if row[0] != "Other"]
    if len(named) > _CLIENT_ROWS:
        shown = shown[: _CLIENT_ROWS - 1]
    rest = sum(count for _, count in named) - sum(count for _, count in shown)
    return (*shown, ("Other", rest)) if rest else tuple(shown)


class CountryView(NamedTuple):
    """What the last readings say of a country. `moving` is its torrents at
    work, each with its rate and whether it sends; `clients` and `found`
    count its peers, `trackers` its torrents."""

    torrents: int = 0
    peers: int = 0
    moving: tuple[tuple[str, int, bool], ...] = ()
    clients: tuple[tuple[str, int], ...] = ()
    found: tuple[tuple[str, int], ...] = ()
    trackers: tuple[tuple[str, int], ...] = ()


def read_country(
    country: CountryTraffic, sources: Sequence[Source]
) -> CountryView:
    held: dict[str, set[str]] = {source.instance: set() for source in sources}
    for one in country.torrents:
        instance, torrent_hash = split(one.torrent_hash)
        held.setdefault(instance, set()).add(torrent_hash)
    names = {
        key(source.instance, torrent.hash): torrent_name(torrent.name)
        for source in sources
        for torrent in source.library
        if torrent.hash in held[source.instance]
    }
    trackers = Counter(
        tracker_host(host)
        for source in sources
        if (reading := source.state.trackers.current) is not None
        for torrent_hash in held[source.instance]
        for host in set(reading.hosts.get(torrent_hash, ()))
    )
    return CountryView(
        torrents=len(country.torrents),
        peers=country.peers,
        moving=tuple(
            (
                names.get(one.torrent_hash, "unknown"),
                max(one.upload_rate, one.download_rate),
                one.upload_rate >= one.download_rate,
            )
            for one in country.torrents
            if one.upload_rate + one.download_rate
        ),
        clients=client_rows(country.clients),
        found=tuple(
            (FOUND_BY[group.name], group.peers) for group in country.sources
        ),
        trackers=tuple(
            sorted(trackers.items(), key=lambda one: (-one[1], one[0]))
        ),
    )


def _attention(
    read: Sequence[tuple[Source, InstanceStats]],
) -> tuple[Attention, ...]:
    """The most serious first, as many as there is room for. What is
    healthy, or not known, is not listed."""
    found = []
    offline = [
        source.instance
        for source, stats in read
        if stats.connection_status == "disconnected"
    ]
    held: dict[TorrentVerdict, list[tuple[Source, TorrentSnapshot]]] = {}
    for source, _ in read:
        for torrent in source.library:
            verdict = judged(torrent, source.state.trackers.current)
            held.setdefault(verdict, []).append((source, torrent))
    failed = held.get(TorrentVerdict.ERROR)
    if failed:
        missing = sum(1 for _, one in failed if one.state == "missingFiles")
        detail = "stopped on an error"
        if missing:
            detail = f"{plural(missing, 'torrent')} missing files"
        if missing == len(failed):
            detail = "files are missing"
        title = f"{plural(len(failed), 'torrent')} failed"
        found.append(Attention(Severity.ERROR, title, detail, _named(failed)))
    read_trackers = [
        (source, trackers)
        for source, _ in read
        if (trackers := source.state.trackers.current) is not None
    ]
    # Offline, every tracker fails: that is already said.
    found += _silent_trackers(
        [
            (source, trackers)
            for source, trackers in read_trackers
            if source.instance not in offline
        ]
    )
    refused = [
        (source, torrent)
        for source, torrent in held.get(TorrentVerdict.TRACKERS_FAILING, ())
        if source.instance not in offline and not _is_said(source, torrent)
    ]
    if refused:
        title = f"{plural(len(refused), 'seed')} failing"
        detail = f"{'its' if len(refused) == 1 else 'their'} announces fail"
        found.append(Attention(Severity.ERROR, title, detail, _named(refused)))
    stalled = held.get(TorrentVerdict.STALLED)
    if stalled:
        title = f"{plural(len(stalled), 'download')} stalled"
        detail = _why_stalled(stalled)
        found.append(
            Attention(Severity.WARNING, title, detail, _named(stalled))
        )
    found += _unregistered(
        held.get(TorrentVerdict.UNREGISTERED, ()),
        # With torrents left unread, there may be more.
        partial=any(trackers.partial for _, trackers in read_trackers),
    )
    unknown = held.get(TorrentVerdict.UNKNOWN)
    if unknown:
        title = f"{plural(len(unknown), 'torrent')} unknown"
        detail = "a state not known here"
        found.append(
            Attention(Severity.WARNING, title, detail, _named(unknown))
        )
    for source, stats in read:
        if stats.connection_status == "firewalled":
            title = "Nobody can reach you"
            detail = _on(source.instance, "the port looks closed")
            found.append(
                Attention(
                    Severity.WARNING,
                    title,
                    detail,
                    brief=_on_briefly(source.instance),
                )
            )
    found[:0] = [
        Attention(
            Severity.ERROR,
            "qBittorrent is offline",
            _on(instance, "it reaches no peer"),
            brief=_on_briefly(instance),
        )
        for instance in offline
    ]
    return tuple(found[:ATTENTION_SHOWN])


def _named(held: Sequence[tuple[Source, TorrentSnapshot]]) -> str:
    """The first of them, as `together.key` names it."""
    source, torrent = held[0]
    return key(source.instance, torrent.hash)


def _is_said(source: Source, torrent: TorrentSnapshot) -> bool:
    """Whether the trackers of `torrent` are among those said to fail."""
    trackers = source.state.trackers.current
    if trackers is None:
        return False
    hosts = trackers.hosts.get(torrent.hash, ())
    return bool(hosts) and all(
        trackers.answers.get(host) is False for host in hosts
    )


def _on(instance: str, alone: str) -> str:
    """Which instance it is, or `alone` while there is but one."""
    if not instance:
        return alone
    return clipped(f"on {spelled(instance)}", _ATTENTION_WIDTH)


def _on_briefly(instance: str) -> str:
    """Which instance it is, beside a title of a small window."""
    return clipped(_on(instance, ""), 10)


def _silent_trackers(
    readings: Sequence[tuple[Source, TrackerReading]],
) -> list[Attention]:
    """The trackers whose announces fail and none got an answer, on any
    instance, each counted once. One alone is named, with its torrents."""
    silent: dict[str, list[tuple[Source, TrackerReading]]] = {}
    for source, trackers in readings:
        for host, answers in trackers.answers.items():
            if not answers:
                silent.setdefault(host, []).append((source, trackers))
    if not silent:
        return []
    first = next(iter(silent))
    title = f"{plural(len(silent), 'tracker')} failing"
    detail, brief = "their announces fail", ""
    if len(silent) == 1:
        title = clipped(tracker_host(first), _ATTENTION_WIDTH)
        detail = _how_silent(first, silent[first])
        brief = "no answer" if detail.startswith("no answer") else "failing"
    return [
        Attention(Severity.ERROR, title, detail, tracker=first, brief=brief)
    ]


def _how_silent(
    host: str, readings: Sequence[tuple[Source, TrackerReading]]
) -> str:
    count = sum(
        each.torrent_count
        for _, trackers in readings
        for each in trackers.report.trackers
        if each.identity == host
    )
    # A refusal and no answer look alike before qBittorrent 5.2.
    said = "fails on"
    if all(_tells_a_refusal(source.state) for source, _ in readings):
        said = "no answer,"
    return f"{said} {plural(count, 'torrent')}"


def _tells_a_refusal(state: TuiState) -> bool:
    status = state.status
    try:
        version = Version((status and status.api_version) or "")
    except InvalidVersion:
        return False
    return version >= _REFUSAL_TOLD


def _unregistered(
    held: Sequence[tuple[Source, TorrentSnapshot]], *, partial: bool
) -> list[Attention]:
    """The torrents still there that no tracker registers any more."""
    lost = [key(source.instance, torrent.hash) for source, torrent in held]
    count = len(lost)
    if not count:
        return []
    more = "+" if partial else ""
    title = f"{counted(count)}{more} unregistered"
    them = "it" if count == 1 and not more else "them"
    detail = f"no tracker knows {them}"
    return [
        Attention(
            Severity.WARNING,
            title,
            detail,
            lost[0],
            lost=tuple(lost),
            partial=partial,
        )
    ]


def _why_stalled(held: Sequence[tuple[Source, TorrentSnapshot]]) -> str:
    alone = 0
    for source, torrent in held:
        stats = source.state.instance_stats
        alone += unseeded(
            torrent,
            source.state.trackers.current,
            stats and stats.connection_status,
        )
    if alone == len(held):
        return "nobody seeds it" if alone == 1 else "nobody seeds them"
    if alone:
        return f"nobody seeds {counted(alone)} of them"
    if all(seeds_of(torrent) for _, torrent in held):
        return "seeds do not answer"
    return "nothing arrives"


def _arriving(
    read: Sequence[tuple[Source, InstanceStats]],
) -> tuple[Moving, ...]:
    """The downloads closest to their end at the rate they have now."""
    coming = [
        (left, key(source.instance, torrent.hash), torrent, stats)
        for source, stats in read
        for torrent in source.library
        if torrent.is_downloading
        and (left := seconds_left(torrent)) is not None
    ]
    coming.sort(key=lambda one: one[:2])
    return tuple(
        Moving(
            name,
            torrent_name(torrent.name),
            "limited" if stats.alternative_limits_enabled else time_left(left),
            torrent.progress,
        )
        for left, name, torrent, stats in coming[:MOVING_SHOWN]
    )


def _sending(
    read: Sequence[tuple[Source, InstanceStats]],
) -> tuple[Moving, ...]:
    """The torrents which send the most now, each with its part of all that
    is sent."""
    going = [
        (-torrent.upload_rate, key(source.instance, torrent.hash), torrent)
        for source, _ in read
        for torrent in source.library
        if torrent.upload_rate > 0
    ]
    going.sort(key=lambda one: one[:2])
    every = sum(torrent.upload_rate for *_, torrent in going)
    return tuple(
        Moving(
            name,
            torrent_name(torrent.name),
            rate_words(torrent.upload_rate),
            torrent.upload_rate / every,
        )
        for _, name, torrent in going[:MOVING_SHOWN]
    )


@lru_cache(maxsize=4)
def _by_disk(read: tuple[DiskFreeSpace, ...]) -> tuple[Disk, ...]:
    """Kept: one reading of the disks outlasts many of the library."""
    return tuple(
        Disk(spelled(one.path), one.free_bytes)
        for one in free_space_by_disk(read)
    )


def _disks(
    instance: InstanceStats, read: tuple[DiskFreeSpace, ...] | None
) -> tuple[Disk, ...]:
    """The disk of the default save path, then the others. Until they are
    read, the one the refresh tells."""
    if read:
        return _by_disk(read)
    if instance.free_space_bytes is None:
        return ()
    return (Disk("Main disk", instance.free_space_bytes),)


def _first(path: str, cells: int) -> str:
    """The longest start of `path` within `cells`."""
    for number, character in enumerate(path):
        cells -= width_of(character)
        if cells < 0:
            return path[:number]
    return path


def _last(path: str, cells: int) -> str:
    """The longest end of `path` within `cells`."""
    end = path[max(0, len(path) - cells) :]
    return _first(end[::-1], cells)[::-1]


@lru_cache(maxsize=64)
def short_paths(paths: tuple[str, ...], room: int) -> tuple[str, ...]:
    """`paths` in `room` cells, no two different ones reading alike.

    The end is kept when that tells them apart, else the cut moves to where
    they differ. Paths no single cut tells apart are numbered.
    """
    distinct = len(set(paths))
    # The frame draws no character that takes no cell.
    paths = tuple("".join(filter(width_of, path)) for path in paths)
    longest = max(map(len, paths), default=0)

    def whole(path: str) -> bool:
        return len(path) <= room and width_of(path) <= room

    def cut(path: str, head: int) -> str:
        if whole(path):
            return path
        start = _first(path, head)
        return f"{start}…{_last(path, room - 1 - width_of(start))}"

    def middle(path: str, start: int) -> str:
        if whole(path):
            return path
        end = _last(path, room - 1)
        if start >= len(path) - len(end):
            return f"…{end}"
        return f"…{_first(path[start : start + room], room - 2)}…"

    for shape, choices in ((cut, range(room)), (middle, range(1, longest))):
        for choice in choices:
            labels = tuple(shape(path, choice) for path in paths)
            if len(set(labels)) == distinct:
                return labels
    return tuple(
        clipped(f"{number} {cut(path, 0)}", room)
        for number, path in enumerate(paths, start=1)
    )

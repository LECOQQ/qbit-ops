"""What the overview says of the library, read from the last refresh."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache

from qbit_core.features.peers import PeerGroup
from qbit_core.features.space import DiskFreeSpace
from qbit_core.features.status import InstanceStats
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas.figures import counted, plural, short_rate
from qbit_ops.tui.canvas.frame import clipped, width_of
from qbit_ops.tui.canvas.pages.torrents_data import seconds_left, seeds_of
from qbit_ops.tui.data import TrackerReading
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import TuiState

ARRIVALS_SHOWN = 2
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
    is the host of the first silent tracker."""

    severity: Severity
    title: str
    detail: str
    torrent_hash: str = ""
    tracker: str = ""


@dataclass(frozen=True)
class Arrival:
    """A download close to its end."""

    torrent_hash: str
    name: str
    progress: float
    seconds_left: float


@dataclass(frozen=True)
class Disk:
    """`free_bytes` is `None` when qBittorrent does not say."""

    label: str
    free_bytes: int | None


@dataclass(frozen=True)
class OverviewData:
    """`sent_bytes`, `received_bytes` and `ratio` count from the first day
    of the instance."""

    seeding: int = 0
    torrents: int = 0
    sent_bytes: int = 0
    received_bytes: int = 0
    ratio: float | None = None
    limited: bool = False
    attention: tuple[Attention, ...] = ()
    arrivals: tuple[Arrival, ...] = ()
    disks: tuple[Disk, ...] = ()


def read_overview(
    state: TuiState, library: Sequence[TorrentSnapshot]
) -> OverviewData:
    status, instance = state.status, state.instance_stats
    if status is None or instance is None:
        return OverviewData()
    return OverviewData(
        seeding=sum(1 for torrent in library if _is_seeding(torrent)),
        torrents=len(library),
        sent_bytes=instance.all_time_uploaded_bytes,
        received_bytes=instance.all_time_downloaded_bytes,
        ratio=instance.all_time_ratio,
        limited=instance.alternative_limits_enabled,
        attention=_attention(library, instance, state.trackers.current),
        arrivals=_arrivals(library),
        disks=_disks(instance, state.free_space.current),
    )


def _is_seeding(torrent: TorrentSnapshot) -> bool:
    return torrent.progress >= 1 and not (
        torrent.is_paused or torrent.has_error
    )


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


def _attention(
    library: Sequence[TorrentSnapshot],
    instance: InstanceStats,
    trackers: TrackerReading | None,
) -> tuple[Attention, ...]:
    """The most serious first, as many as there is room for. What is
    healthy, or not known, is not listed."""
    found = []
    offline = instance.connection_status == "disconnected"
    failed = [torrent for torrent in library if torrent.has_error]
    if failed:
        missing = sum(1 for one in failed if one.state == "missingFiles")
        detail = "stopped on an error"
        if missing:
            detail = f"{plural(missing, 'torrent')} missing files"
        if missing == len(failed):
            detail = "files are missing"
        title = f"{plural(len(failed), 'torrent')} failed"
        first = failed[0].hash
        found.append(Attention(Severity.ERROR, title, detail, first))
    # Offline, every tracker fails: that is already said.
    if trackers is not None and not offline:
        found += _silent_trackers(trackers)
    stalled = [torrent for torrent in library if torrent.state == "stalledDL"]
    if stalled:
        title = f"{plural(len(stalled), 'download')} stalled"
        detail = _why_stalled([seeds_of(torrent) for torrent in stalled])
        first = stalled[0].hash
        found.append(Attention(Severity.WARNING, title, detail, first))
    if instance.connection_status == "firewalled":
        title, detail = "Nobody can reach you", "the port looks closed"
        found.append(Attention(Severity.WARNING, title, detail))
    if trackers is not None:
        found += _unregistered(library, trackers)
    if offline:
        title, detail = "qBittorrent is offline", "it reaches no peer"
        found.insert(0, Attention(Severity.ERROR, title, detail))
    return tuple(found[:ATTENTION_SHOWN])


def _silent_trackers(trackers: TrackerReading) -> list[Attention]:
    """The trackers whose announces fail and none got an answer. A refusal
    and a timeout look alike before qBittorrent 5.2: "failing" is true of
    both."""
    silent = [host for host, answers in trackers.answers.items() if not answers]
    if not silent:
        return []
    title = f"{plural(len(silent), 'tracker')} failing"
    detail = "their announces fail"
    if len(silent) == 1:
        detail = clipped(visible(silent[0]), _ATTENTION_WIDTH)
    return [Attention(Severity.ERROR, title, detail, tracker=silent[0])]


def _unregistered(
    library: Sequence[TorrentSnapshot], trackers: TrackerReading
) -> list[Attention]:
    """The torrents still there that no tracker registers any more."""
    lost = [one.hash for one in library if one.hash in trackers.unregistered]
    count = len(lost)
    if not count:
        return []
    # With torrents left unread, there may be more.
    more = "+" if trackers.partial else ""
    title = f"{counted(count)}{more} unregistered"
    them = "it" if count == 1 and not more else "them"
    detail = f"no tracker knows {them}"
    return [Attention(Severity.WARNING, title, detail, lost[0])]


def _why_stalled(seeds: Sequence[int | None]) -> str:
    alone = seeds.count(0)
    if alone == len(seeds):
        return "nobody seeds it" if alone == 1 else "nobody seeds them"
    if alone:
        return f"nobody seeds {counted(alone)} of them"
    return "nothing arrives" if None in seeds else "seeds do not answer"


def _arrivals(library: Sequence[TorrentSnapshot]) -> tuple[Arrival, ...]:
    """The downloads closest to their end at the rate they have now."""
    coming = [
        Arrival(
            torrent_hash=torrent.hash,
            name=visible(torrent.name),
            progress=torrent.progress,
            seconds_left=left,
        )
        for torrent in library
        if torrent.is_downloading
        and (left := seconds_left(torrent)) is not None
    ]
    coming.sort(key=lambda one: (one.seconds_left, one.torrent_hash))
    return tuple(coming[:ARRIVALS_SHOWN])


def _disks(
    instance: InstanceStats, read: tuple[DiskFreeSpace, ...] | None
) -> tuple[Disk, ...]:
    """A disk per save path, the default one first. Until they are read,
    the one the refresh tells."""
    if read:
        return tuple(Disk(visible(one.path), one.free_bytes) for one in read)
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

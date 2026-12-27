"""What the overview says of the library, read from the last refresh."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from qbit_core.features.status import InstanceStats
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas.figures import counted, plural
from qbit_ops.tui.canvas.frame import clipped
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
    first torrent concerned, none when it is the instance itself."""

    severity: Severity
    title: str
    detail: str
    torrent_hash: str = ""


@dataclass(frozen=True)
class Arrival:
    """A download close to its end."""

    torrent_hash: str
    name: str
    progress: float
    seconds_left: float


@dataclass(frozen=True)
class Disk:
    """`used` is the part taken, `None` when nothing tells it."""

    label: str
    free_bytes: int
    used: float | None = None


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
        disks=_disks(instance),
    )


def _is_seeding(torrent: TorrentSnapshot) -> bool:
    return torrent.progress >= 1 and not (
        torrent.is_paused or torrent.has_error
    )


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
        detail = _why_stalled([_seeds(torrent) for torrent in stalled])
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
    return [Attention(Severity.ERROR, title, detail)]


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


def _seeds(torrent: TorrentSnapshot) -> int | None:
    """The seeds of the whole swarm, `None` when nothing tells."""
    known = (torrent.connected_seeds, torrent.swarm_seeds)
    return max((n for n in known if n is not None), default=None)


def _arrivals(library: Sequence[TorrentSnapshot]) -> tuple[Arrival, ...]:
    """The downloads closest to their end at the rate they have now."""
    coming = [
        Arrival(
            torrent_hash=torrent.hash,
            name=visible(torrent.name),
            progress=torrent.progress,
            seconds_left=torrent.size
            * (1 - torrent.progress)
            / torrent.download_rate,
        )
        for torrent in library
        if torrent.is_downloading
        and torrent.download_rate > 0
        and torrent.progress < 1
    ]
    coming.sort(key=lambda one: (one.seconds_left, one.torrent_hash))
    return tuple(coming[:ARRIVALS_SHOWN])


def _disks(instance: InstanceStats) -> tuple[Disk, ...]:
    if instance.free_space_bytes is None:
        return ()
    return (Disk("Main disk", instance.free_space_bytes),)

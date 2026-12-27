"""What the Torrents page says of a torrent, and how it orders them."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
from datetime import datetime
from enum import Enum
from typing import NamedTuple

from qbit_core.shared.parsers import format_bytes
from qbit_core.shared.sorting import (
    SortDirection,
    TorrentSortField,
    sort_torrent_snapshots,
)
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas.figures import counted, days, plural, time_left

#: Readings kept for each torrent, one per refresh.
TRAIL = 160


class Mood(Enum):
    """How a state is told: with a sign when someone has to look."""

    BUSY = ""
    QUIET = " "
    WARNING = "!"
    ERROR = "×"


class Condition(NamedTuple):
    """The state of a torrent in one or two words, then in one sentence."""

    mood: Mood
    word: str
    why: str


def condition(torrent: TorrentSnapshot) -> Condition:
    """Only what the listing proves: a cause it does not give is not told."""
    state, done = torrent.state, torrent.progress >= 1
    if state == "missingFiles":
        return Condition(
            Mood.ERROR, "Files missing", "qBittorrent does not find its files."
        )
    if torrent.has_error:
        return Condition(
            Mood.ERROR, "Error", "qBittorrent stopped it on an error."
        )
    if torrent.is_paused:
        said = "Stopped. Resume it to seed again."
        if not done:
            said = f"Stopped at {percent(torrent.progress)}."
            said += " Resume it to finish."
        return Condition(Mood.QUIET, "Stopped", said)
    if torrent.is_checking:
        word = "Moving" if state == "moving" else "Checking"
        return Condition(Mood.QUIET, word, "qBittorrent works on its files.")
    if state.startswith("queued"):
        return Condition(Mood.QUIET, "Queued", "It waits its turn.")
    if "meta" in state.lower():
        return Condition(
            Mood.BUSY, "Metadata", "Waiting for its name and its files."
        )
    if state in ("downloading", "forcedDL", "stalledDL"):
        return _downloading(torrent)
    if torrent.upload_rate:
        return Condition(Mood.BUSY, "Seeding", _seeding(torrent))
    if state in ("uploading", "forcedUP", "stalledUP"):
        said = "Seeding, and nobody is asking for it right now."
        return Condition(Mood.QUIET, "Idle", said)
    return Condition(
        Mood.QUIET, "Unknown", "qBittorrent reports a state unknown here."
    )


def _downloading(torrent: TorrentSnapshot) -> Condition:
    seeds = seeds_of(torrent)
    if torrent.state == "stalledDL":
        at = f"Stuck at {percent(torrent.progress)}"
        if seeds == 0:
            return Condition(
                Mood.WARNING, "No seeds", f"{at}: nobody seeds it."
            )
        return Condition(Mood.WARNING, "Stalled", f"{at}: nothing arrives.")
    said = "Downloading"
    if torrent.connected_seeds:
        said += f" from {plural(torrent.connected_seeds, 'seed')}"
    left = seconds_left(torrent)
    if left is not None:
        said += f", done in about {time_left(left)}"
    return Condition(Mood.BUSY, "Downloading", f"{said}.")


def _seeding(torrent: TorrentSnapshot) -> str:
    if torrent.connected_leechers:
        return f"Seeding to {plural(torrent.connected_leechers, 'peer')}."
    return "Seeding."


def percent(part: float) -> str:
    """Never `100%` for a download that is not over."""
    return f"{int(100 * part)}%"


def seeds_of(torrent: TorrentSnapshot) -> int | None:
    """The seeds of the whole swarm, `None` when nothing tells."""
    known = (torrent.connected_seeds, torrent.swarm_seeds)
    return max((n for n in known if n is not None), default=None)


def seconds_left(torrent: TorrentSnapshot) -> float | None:
    if torrent.download_rate <= 0 or torrent.progress >= 1:
        return None
    return torrent.size * (1 - torrent.progress) / torrent.download_rate


def since(moment: datetime | None, now: datetime) -> str:
    if moment is None:
        return "unknown"
    ago = (now.date() - moment.astimezone(now.tzinfo).date()).days
    if ago <= 0:
        return "today"
    return "yesterday" if ago == 1 else f"{counted(ago)} days ago"


# -- views -------------------------------------------------------------------


VIEWS = ("All", "Downloading", "Seeding", "Stopped", "Needs you")


def views_of(torrent: TorrentSnapshot) -> tuple[bool, ...]:
    """Which of `VIEWS` show it. One pass: a library can be large."""
    stopped, done = torrent.is_paused, torrent.progress >= 1
    runs = not (stopped or torrent.has_error)
    alarms = condition(torrent).mood in (Mood.WARNING, Mood.ERROR)
    return True, runs and not done, runs and done, stopped, alarms


# -- order -------------------------------------------------------------------


class Order(NamedTuple):
    """`field` is a value of `TorrentSortField`, or `activity`. `forward`
    and `backward` say what comes first each way."""

    field: str
    label: str
    forward: str
    backward: str
    rises: bool = False


ORDERS = (
    Order("activity", "Activity", "busiest first", "quietest first"),
    Order("name", "Name", "A to Z", "Z to A", rises=True),
    Order("category", "Category", "A to Z", "Z to A", rises=True),
    Order("state", "State", "A to Z", "Z to A", rises=True),
    Order("progress", "Progress", "most first", "least first"),
    Order("down", "Download Speed", "fastest first", "slowest first"),
    Order("up", "Upload Speed", "fastest first", "slowest first"),
    Order("ratio", "Ratio", "highest first", "lowest first"),
    Order("seeds", "Seeds", "most first", "fewest first"),
    Order("size", "Size", "largest first", "smallest first"),
    Order("added_on", "Date Added", "newest first", "oldest first"),
    Order("seeding_time", "Seeding Time", "longest first", "shortest first"),
    Order("wasted", "Wasted", "most first", "least first"),
)


def arranged(
    torrents: Iterable[TorrentSnapshot], order: Order, *, reverse: bool
) -> list[TorrentSnapshot]:
    if order.field == "activity":
        return sorted(torrents, key=_activity, reverse=reverse)
    rises = order.rises != reverse
    return list(
        sort_torrent_snapshots(
            tuple(torrents),
            TorrentSortField(order.field),
            SortDirection.ASCENDING if rises else SortDirection.DESCENDING,
        )
    )


def _activity(torrent: TorrentSnapshot) -> tuple[int, float, int, str, str]:
    """What arrives, what is stuck, what is sent, then what rests."""
    left, mood = seconds_left(torrent), condition(torrent).mood
    if left is not None:
        rank = 0
    elif mood in (Mood.WARNING, Mood.ERROR):
        rank = 1
    elif torrent.upload_rate or mood is Mood.BUSY:
        rank = 2
    else:
        rank = 4 if torrent.is_paused else 3
    return (
        rank,
        left or 0.0,
        -torrent.upload_rate,
        torrent.name.casefold(),
        torrent.hash,
    )


def hidden_measure(torrent: TorrentSnapshot, field: str, now: datetime) -> str:
    """What the list is sorted by, when no column shows it."""
    if field == "added_on":
        return since(torrent.added_at, now)
    if field == "seeding_time":
        seconds = torrent.seeding_time
        return "unknown" if seconds is None else days(seconds)
    if field == "wasted":
        wasted = torrent.wasted
        return "unknown" if wasted is None else format_bytes(wasted)
    return ""


# -- rates -------------------------------------------------------------------


class Trails:
    """The last rates of each torrent, for the waves of the page."""

    def __init__(self) -> None:
        self._trails: dict[str, deque[tuple[float, float]]] = {}

    def record(self, torrents: Iterable[TorrentSnapshot]) -> None:
        """One more reading. A torrent long at rest is forgotten."""
        kept = {}
        for torrent in torrents:
            rates = (float(torrent.upload_rate), float(torrent.download_rate))
            trail = self._trails.get(torrent.hash)
            if trail is None:
                if not any(rates):
                    continue
                trail = deque[tuple[float, float]](maxlen=TRAIL)
            trail.append(rates)
            if any(map(any, trail)):
                kept[torrent.hash] = trail
        self._trails = kept

    def of(self, torrent_hash: str) -> Sequence[tuple[float, float]]:
        return tuple(self._trails.get(torrent_hash, ()))

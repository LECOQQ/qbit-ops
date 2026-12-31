"""What the Torrents page says of a torrent, and how it orders them."""

from __future__ import annotations

import re
from collections import Counter, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from difflib import get_close_matches
from enum import Enum
from operator import itemgetter
from typing import NamedTuple, assert_never

from qbit_core.features.shared_files import FreedEstimate
from qbit_core.features.trackers import tracker_host_or_none, without_keys
from qbit_core.shared.parsers import format_bytes, format_percentage
from qbit_core.shared.query import (
    EXCLUDABLE,
    KEYS,
    STATES,
    split_values,
    tokens,
    unquoted,
    written,
)
from qbit_core.shared.sorting import (
    SortDirection,
    TorrentSortField,
    sort_torrent_snapshots,
)
from qbit_core.shared.torrent_states import (
    TorrentSnapshot,
    TorrentVerdict,
    judge_torrent,
    lacks_a_seed,
)
from qbit_ops.tui.canvas.figures import (
    counted,
    days,
    plural,
    rounded,
    time_left,
)
from qbit_ops.tui.canvas.frame import torrent_name
from qbit_ops.tui.data import TrackerReading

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


def judged(
    torrent: TorrentSnapshot,
    trackers: TrackerReading | None = None,
    name: str | None = None,
) -> TorrentVerdict:
    """The answer of `explain`, from what was read of its trackers. `name`
    is what `trackers` calls it, when not by its hash."""
    if trackers is None:
        return judge_torrent(torrent)
    name = name or torrent.hash
    return judge_torrent(
        torrent,
        failing=name in trackers.failing,
        unregistered=name in trackers.unregistered,
    )


def condition(
    torrent: TorrentSnapshot,
    trackers: TrackerReading | None = None,
    connection_status: str | None = None,
) -> Condition:
    """The words and the sign of what `judged` answers."""
    verdict = judged(torrent, trackers)
    match verdict:
        case TorrentVerdict.ERROR:
            if torrent.state == "missingFiles":
                word, said = "Files missing", "does not find its files"
            else:
                word, said = "Error", "stopped it on an error"
            return Condition(Mood.ERROR, word, f"qBittorrent {said}.")
        case TorrentVerdict.STOPPED:
            return Condition(Mood.QUIET, "Stopped", _stopped(torrent))
        case TorrentVerdict.CHECKING:
            word = "Moving" if torrent.state == "moving" else "Checking"
            said = "qBittorrent works on its files."
            return Condition(Mood.QUIET, word, said)
        case TorrentVerdict.QUEUED:
            return Condition(Mood.QUIET, "Queued", "It waits its turn.")
        case TorrentVerdict.UNREGISTERED:
            said = "Its tracker no longer knows this torrent. Announcing it"
            return Condition(
                Mood.WARNING, "Unregistered", f"{said} brings nothing there."
            )
        case TorrentVerdict.FETCHING_METADATA:
            said = "Waiting for its name and its files."
            return Condition(Mood.BUSY, "Metadata", said)
        case TorrentVerdict.STALLED:
            word, cause = "Stalled", "nothing arrives"
            if unseeded(torrent, trackers, connection_status):
                word, cause = "No seeds", "nobody seeds it"
            said = f"Stuck at {format_percentage(torrent.progress)}: {cause}."
            return Condition(Mood.WARNING, word, said)
        case TorrentVerdict.DOWNLOADING:
            return Condition(Mood.BUSY, "Downloading", _downloading(torrent))
        case TorrentVerdict.TRACKERS_FAILING:
            said = "Its announces fail. The torrent still seeds to"
            return Condition(
                Mood.ERROR, "Announces fail", f"{said} the peers it knows."
            )
        case TorrentVerdict.SEEDING:
            return Condition(Mood.BUSY, "Seeding", _seeding(torrent))
        case TorrentVerdict.IDLE:
            said = "Seeding, and nobody is asking for it right now."
            return Condition(Mood.QUIET, "Idle", said)
        case TorrentVerdict.UNKNOWN:
            said = "qBittorrent reports a state unknown here."
            return Condition(Mood.WARNING, "Unknown", said)
        case _:
            assert_never(verdict)


def unseeded(
    torrent: TorrentSnapshot,
    trackers: TrackerReading | None,
    connection_status: str | None,
) -> bool:
    """Whether a stalled download has nobody to finish it, as `explain`
    proves it: trackers which all fail are said first."""
    heard = trackers is not None and torrent.hash in trackers.heard
    failing = trackers is not None and torrent.hash in trackers.failing
    return not failing and lacks_a_seed(
        torrent, heard=heard, connection_status=connection_status
    )


def _stopped(torrent: TorrentSnapshot) -> str:
    if torrent.progress >= 1:
        return "Stopped. Resume it to seed again."
    at = format_percentage(torrent.progress)
    return f"Stopped at {at}. Resume it to finish."


def _downloading(torrent: TorrentSnapshot) -> str:
    seeds, said = seeds_of(torrent), "Downloading"
    if seeds:
        said += f" from {plural(seeds, 'seed')}"
    left = seconds_left(torrent)
    if left is not None:
        said += f", done in about {time_left(left)}"
    return f"{said}."


def _seeding(torrent: TorrentSnapshot) -> str:
    if torrent.connected_leechers:
        return f"Seeding to {plural(torrent.connected_leechers, 'peer')}."
    return "Seeding."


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


def views_of(
    torrent: TorrentSnapshot, trackers: TrackerReading | None = None
) -> tuple[bool, ...]:
    """Which of `VIEWS` show it. One pass: a library can be large."""
    seeds, alarms = is_seed(torrent), judged(torrent, trackers).needs_a_look
    return True, seeds is False, seeds is True, torrent.is_paused, alarms


def is_seed(torrent: TorrentSnapshot) -> bool | None:
    """Whether a torrent that runs has everything, sending or not, as in
    qBittorrent's own list. `state:seeding` leaves out the stalled ones."""
    if torrent.is_paused or torrent.has_error:
        return None
    return torrent.progress >= 1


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
    Order("state", "State", "receiving first", "stopped first", rises=True),
    Order("progress", "Progress", "most first", "least first"),
    Order("down", "Download Speed", "fastest first", "slowest first"),
    Order("up", "Upload Speed", "fastest first", "slowest first"),
    Order("ratio", "Ratio", "highest first", "lowest first"),
    Order("seeds", "Seeds", "most first", "fewest first"),
    Order("size", "Size", "largest first", "smallest first"),
    Order("added_on", "Date Added", "newest first", "oldest first"),
    Order("seeding_time", "Seeding Time", "longest first", "shortest first"),
    Order("wasted", "Wasted", "most first", "least first"),
    Order("freed", "Space Freed", "most first", "least first"),
)
#: With every instance on screen, the list knows one more order.
TOGETHER_ORDERS = (
    *ORDERS[:2],
    Order("instance", "Instance", "A to Z", "Z to A", rises=True),
    *ORDERS[2:],
)


def arranged(
    torrents: Iterable[TorrentSnapshot],
    order: Order,
    *,
    reverse: bool,
    reading: Callable[[TorrentSnapshot], TrackerReading | None],
    instance: Callable[[TorrentSnapshot], str],
    freed: Callable[[TorrentSnapshot], int | None],
) -> list[TorrentSnapshot]:
    """`reading`, `instance` and `freed` say what was read of the trackers
    of a torrent, the name of its instance and what its delete would free."""
    if order.field == "activity":

        def busy(torrent: TorrentSnapshot) -> tuple[int, float, int, str, str]:
            return _activity(torrent, trackers=reading(torrent))

        return sorted(torrents, key=busy, reverse=reverse)
    if order.field == "state":
        # Sorted twice: names break ties the same way in both directions.
        named = sorted(torrents, key=lambda t: (t.name.casefold(), t.hash))
        return sorted(named, key=_state_rank, reverse=reverse)
    if order.field == "instance":

        def where(torrent: TorrentSnapshot) -> tuple[str, str, str]:
            name = instance(torrent).casefold()
            return name, torrent.name.casefold(), torrent.hash

        return sorted(torrents, key=where, reverse=reverse)
    rises = order.rises != reverse
    if order.field == "freed":
        # Not by hash, which two instances may both hold. Unsized is last.
        named = sorted(torrents, key=lambda t: (t.name.casefold(), t.hash))
        sized = [(size, t) for t in named if (size := freed(t)) is not None]
        sized.sort(key=itemgetter(0), reverse=not rises)
        unsized = [t for t in named if freed(t) is None]
        return [t for _, t in sized] + unsized
    return list(
        sort_torrent_snapshots(
            tuple(torrents),
            TorrentSortField(order.field),
            SortDirection.ASCENDING if rises else SortDirection.DESCENDING,
        )
    )


def _state_rank(torrent: TorrentSnapshot) -> int:
    """What is received, what waits or is stuck, what is whole, then what
    is stopped."""
    if torrent.is_paused:
        return 3
    if torrent.is_downloading and torrent.state != "queuedDL":
        return 0
    return 1 if torrent.has_error or torrent.progress < 1 else 2


def _activity(
    torrent: TorrentSnapshot, *, trackers: TrackerReading | None
) -> tuple[int, float, int, str, str]:
    """What arrives, what is stuck, what is sent, then what rests, those
    a tracker leaves in doubt first."""
    left, verdict = seconds_left(torrent), judged(torrent)
    if left is not None:
        rank = 0
    elif verdict.needs_a_look:
        rank = 1
    elif torrent.upload_rate or verdict in (
        TorrentVerdict.DOWNLOADING,
        TorrentVerdict.FETCHING_METADATA,
    ):
        rank = 2
    elif torrent.is_paused:
        rank = 5
    else:
        rank = 3 if judged(torrent, trackers).needs_a_look else 4
    return (
        rank,
        left or 0.0,
        -torrent.upload_rate,
        torrent.name.casefold(),
        torrent.hash,
    )


def hidden_measure(
    torrent: TorrentSnapshot,
    field: str,
    now: datetime,
    estimate: FreedEstimate | None = None,
) -> str:
    """What the list is sorted by, when no column shows it."""
    if field == "freed":
        return _space_freed(torrent, estimate)
    if field == "added_on":
        return since(torrent.added_at, now)
    if field == "seeding_time":
        seconds = torrent.seeding_time
        return "unknown" if seconds is None else days(seconds)
    if field == "wasted":
        wasted = torrent.wasted
        return "unknown" if wasted is None else format_bytes(wasted)
    return ""


def _space_freed(
    torrent: TorrentSnapshot, estimate: FreedEstimate | None
) -> str:
    """ "nothing" is said of a proven `0` alone."""
    if estimate is None:
        return "not read yet"
    key = torrent.hash.lower()
    if key in estimate.shared:
        return "nothing, shared"
    freed = estimate.freed.get(key)
    if freed is None:
        return "unknown"
    sign = "≥ " if key in estimate.at_least else ""
    return sign + rounded(format_bytes(freed))


# -- search ------------------------------------------------------------------

#: How many suggestions fit under the field.
_SUGGESTIONS = 7
#: What is offered for a key the library gives no value of.
_VALUES: Mapping[str, tuple[str, ...]] = {
    "state": STATES,
    "size": (">100GiB", ">10GiB", "<1GiB"),
    "ratio": ("<1", ">2", ">5"),
    "seeds": ("<3", "<10", ">50"),
    "added": ("<7d", "<30d", ">90d"),
    "active": ("<1d", ">30d", ">90d"),
    "seeding": (">30d", ">90d", ">7d"),
    "finished": ("<7d", "<30d", ">90d"),
    "progress": (">90%", "<50%"),
    "sent": (">1TiB", ">100GiB", "<1GiB"),
    "wasted": (">1GiB", ">100MiB"),
    "private": ("yes", "no"),
    "done": ("yes", "no"),
}
_EXAMPLES = {"name": "a word", "pattern": "S0[1-3]"}


class Suggestion(NamedTuple):
    """One line under the search field, and the text once it is taken."""

    shown: str
    note: str
    completed: str


def host_only(value: str) -> str:
    """A pasted tracker value without what may hold a passkey."""
    shown = tracker_host_or_none(value)
    if shown and not any(sign in value for sign in "/?#@"):
        return value
    # A host that could be a key is left as a filter that is not
    # understood, as an address that names no host is.
    return shown if shown and without_keys(shown) == shown else "?"


def without_addresses(text: str) -> str:
    """The search text, each pasted announce address cut to its host."""
    pieces: list[str] = []
    end = 0
    for token in tokens(text):
        # Only spaces stand between two tokens, so this finds its place.
        start = text.index(token.text, end)
        pieces.append(text[end:start])
        end = start + len(token.text)
        piece = token.text
        if token.key == "tracker":
            values = split_values(token.value)
            hosts = tuple(map(host_only, values))
            if hosts != values:
                sign = "-" if token.excluded else ""
                piece = sign + written("tracker", *hosts)
        pieces.append(piece)
    return "".join(pieces) + text[end:]


def known_values(
    library: Iterable[TorrentSnapshot],
    hosts: Mapping[str, Sequence[str]] | None,
) -> Mapping[str, tuple[str, ...]]:
    """What the library holds for the keys that name a value, the most
    used first. No tracker while the trackers are not read."""
    library = tuple(library)
    counts = {
        "category": Counter(one.category for one in library if one.category),
        "tag": Counter(tag for one in library for tag in one.tags),
        "folder": Counter(one.save_path for one in library if one.save_path),
    }
    if hosts is not None:
        counts["tracker"] = Counter(
            host for each in hosts.values() for host in set(each)
        )
    return {
        key: tuple(value for value, _ in counter.most_common())
        for key, counter in counts.items()
    }


def offerable(
    known: Mapping[str, Sequence[str]],
) -> Mapping[str, Sequence[str]]:
    """The values a search may offer: a tracker whose host could hold a key
    is none of them, as the search writes the whole of it."""
    hosts = known.get("tracker", ())
    whole = tuple(host for host in hosts if without_keys(host) == host)
    return known if len(whole) == len(hosts) else {**known, "tracker": whole}


def suggestions(
    text: str,
    known: Mapping[str, Sequence[str]],
    count: Callable[[Sequence[str]], Sequence[int | None]],
) -> tuple[Suggestion, ...]:
    """What `tab` can write: the keys, then the values of the key typed.
    `count` says how many torrents each filter keeps, `None` when unread."""
    found = tokens(text)
    last = found[-1].text if found and text.endswith(found[-1].text) else ""
    kept = text[: len(text) - len(last)]
    sign = "-" if last.startswith("-") else ""
    name, colon, value = last.removeprefix("-").partition(":")
    name = name.casefold()
    keys = EXCLUDABLE if sign else KEYS
    if not colon:
        return tuple(
            Suggestion(f"{key}:", _example(key, known), f"{kept}{sign}{key}:")
            for key in keys
            if key.startswith(name)
        )[:_SUGGESTIONS]
    if name not in keys:
        return ()
    choices = known.get(name) or _VALUES.get(name, ())
    value = unquoted(value).casefold()
    folded = [one.casefold() for one in choices]
    if value in folded:
        # Already whole: `tab` goes on to the next one.
        after = folded.index(value) + 1
        choices = (*choices[after:], *choices[:after])
    else:
        choices = [one for one in choices if one.casefold().startswith(value)]
    offered = tuple(choices[:_SUGGESTIONS])
    taken = [sign + written(name, choice) for choice in offered]
    made = []
    for choice, token, total in zip(offered, taken, count(taken), strict=True):
        note = "not read yet" if total is None else plural(total, "torrent")
        made.append(Suggestion(choice, note, kept + token))
    return tuple(made)


def _example(key: str, known: Mapping[str, Sequence[str]]) -> str:
    if key == "tracker" and key not in known:
        return "not read yet"
    values = known.get(key) or _VALUES.get(key, ())
    said = ", ".join(map(torrent_name, values[:2]))
    return _EXAMPLES.get(key) or (f"{said}…" if len(values) > 2 else said)


def closest_word(
    words: Iterable[str], library: Iterable[TorrentSnapshot]
) -> str:
    """For a search that answers nothing: the word of the names nearest to
    one that no name holds. The list itself never guesses."""
    names = "\n".join(one.name.casefold() for one in library)
    folded = (word.casefold() for word in words)
    missing = next((word for word in folded if word not in names), "")
    if not missing:
        return ""
    known = set(re.findall(r"[a-z]{3,}", names))
    return next(iter(get_close_matches(missing, known, 1, 0.6)), "")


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

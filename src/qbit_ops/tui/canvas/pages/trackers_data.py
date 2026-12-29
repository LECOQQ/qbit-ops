"""The words and ranks of the Trackers page, drawn elsewhere."""

from __future__ import annotations

import re
from collections import Counter, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from enum import Enum
from typing import NamedTuple

from qbit_core.features.history import MIDNIGHT_SLACK_SECONDS, Silence
from qbit_core.features.tracker_status import TrackerAggregate
from qbit_core.features.trackers import sanitize_tracker_text
from qbit_core.shared.parsers import format_bytes
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas.figures import counted, days, plural, rounded
from qbit_ops.tui.canvas.frame import spelled
from qbit_ops.tui.data import TrackerReading

#: Readings kept for the waves, two of them per cell.
TRAIL = 2 * 120

#: A UUID, or a long word: what a passkey looks like, a host name's included,
#: which the masking of addresses does not cover.
_KEY_SHAPE = re.compile(
    r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[a-z0-9]{16,}",
    re.IGNORECASE,
)


def without_keys(text: str) -> str:
    """`text` with every word that looks like a key written `<key>`."""

    def shown(found: re.Match[str]) -> str:
        word = found.group()
        return word if word.isalpha() or word.isdigit() else "<key>"

    return _KEY_SHAPE.sub(shown, text)


class Condition(Enum):
    """What a tracker is doing. `words` is what the list says of it."""

    SILENT = ("×", "Not answering")
    FAILING = ("!", "Announces fail")
    UNREGISTERED = ("!", "unregistered")
    NEW = ("", "Not contacted yet")
    WORKING = ("", "Working")
    PARTIAL = ("", "Read in part")
    OFF = ("", "Off")

    def __init__(self, sign: str, words: str) -> None:
        self.sign, self.words = sign, words


#: What the core names a tracker it cannot name: several lines may read it.
_UNNAMED = "unknown"


def not_read(reading: TrackerReading) -> int:
    """Torrents of the library the counts leave out."""
    report = reading.report
    return report.unread_torrents + report.collection_errors


class Announces(NamedTuple):
    """A tracker's addresses on the torrents read, by what they did: all
    the page says of them is counted here."""

    working: int
    failing: int
    #: Never contacted.
    waiting: int
    off: int
    unknown: int
    #: Torrents not read, whichever their trackers.
    unread: int

    @property
    def total(self) -> int:
        return (
            self.working + self.failing + self.waiting + self.off + self.unknown
        )


class Tracker(NamedTuple):
    """One line of the list: a tracker, and what its torrents add up to."""

    name: str
    condition: Condition
    figures: TrackerAggregate
    announces: Announces
    #: The page's own name of the line, since two may read the same.
    key: str

    @property
    def identity(self) -> str:
        """The host itself: what a command is given, never drawn."""
        return self.figures.identity

    @property
    def named(self) -> bool:
        """Whether a command can say which tracker this line is."""
        return self.identity != _UNNAMED

    @property
    def said(self) -> str:
        if self.condition is Condition.UNREGISTERED:
            lost = counted(self.figures.unregistered_count)
            return f"{lost} {self.condition.words}"
        return self.condition.words


def condition_of(
    figures: TrackerAggregate,
    announces: Announces,
    answers: Mapping[str, bool],
) -> Condition:
    """`answers` is the overview's own rule for a silent tracker, so that
    the two pages never disagree."""
    if announces.off == announces.total:
        return Condition.OFF
    if answers.get(figures.identity) is False:
        return Condition.SILENT
    if figures.unregistered_count:
        return Condition.UNREGISTERED
    # No reply, but not proven silent: one may be among what was not read.
    if figures.answering is False:
        return Condition.FAILING
    if figures.answering is None and not announces.working:
        return Condition.NEW
    return Condition.PARTIAL if announces.unread else Condition.WORKING


def trackers_of(reading: TrackerReading) -> list[Tracker]:
    trackers, read, unread = [], Counter[str](), not_read(reading)
    for figures in reading.report.trackers:
        key, answers = figures.identity, reading.answers
        if key == _UNNAMED:
            # What is kept by this name is no line's own: its announces
            # speak for it, under the rule of `read_trackers`.
            heard = figures.answering
            doubtful = heard is None or (not heard and reading.partial)
            answers = {} if doubtful else {key: bool(heard)}
            # Its torrents tell it apart from one reading to the next.
            key = f"{key} {hash(figures.torrent_hashes)}"
        read[key] += 1
        if read[key] > 1:
            key = f"{key} {read[key]}"
        announces = Announces(
            figures.healthy_count,
            figures.critical_count,
            figures.warning_count,
            figures.disabled_count,
            figures.unknown_count,
            unread,
        )
        trackers.append(
            Tracker(
                without_keys(spelled(figures.identity)),
                condition_of(figures, announces, answers),
                figures,
                announces,
                key,
            )
        )
    return trackers


_NEEDS_SOMEONE = (Condition.SILENT, Condition.FAILING, Condition.UNREGISTERED)
#: One that refuses a torrent still answers.
_ANSWERING = (Condition.WORKING, Condition.UNREGISTERED)

VIEWS: tuple[tuple[str, Callable[[Tracker], bool]], ...] = (
    ("All", lambda tracker: True),
    (
        "Working",
        lambda tracker: (
            tracker.condition in _ANSWERING and not tracker.announces.unread
        ),
    ),
    ("Needs you", lambda tracker: tracker.condition in _NEEDS_SOMEONE),
)

_RANKS = {condition: rank for rank, condition in enumerate(Condition)}


class Order(NamedTuple):
    field: str
    title: str
    key: Callable[[Tracker], tuple[object, ...]]
    #: Whether the figure sorted by is missing: last in both directions.
    unknown: Callable[[Tracker], bool] = lambda tracker: False


def _amount(
    field: str, title: str, value: Callable[[Tracker], float | None]
) -> Order:
    """Largest first."""
    return Order(
        field,
        title,
        lambda t: (-(value(t) or 0),),
        lambda t: value(t) is None,
    )


#: Left to right, as the columns are.
ORDERS = (
    Order("name", "Name", lambda t: ()),
    Order(
        "state",
        "State",
        lambda t: (_RANKS[t.condition], -t.figures.torrent_count),
    ),
    Order("torrents", "Torrents", lambda t: (-t.figures.torrent_count,)),
    _amount("sent", "Sent", lambda t: t.figures.uploaded_bytes),
    _amount("received", "Received", lambda t: t.figures.downloaded_bytes),
    _amount("buffer", "Buffer", lambda t: t.figures.buffer_bytes),
    _amount("ratio", "Ratio", lambda t: t.figures.aggregate_ratio),
)
BY_STATE = ORDERS[1]


def arranged(
    trackers: Iterable[Tracker], order: Order, *, reverse: bool = False
) -> list[Tracker]:
    ordered = sorted(trackers, key=lambda t: (order.key(t), t.name))
    if reverse:
        ordered.reverse()
    ordered.sort(key=order.unknown)
    return ordered


def size(value: int | None) -> str:
    return "unknown" if value is None else rounded(format_bytes(value))


def signed_size(value: int | None) -> str:
    if value is None:
        return "unknown"
    sign = "+" if value >= 0 else "−"
    return sign + rounded(format_bytes(abs(value)))


def seeding_time(seconds: int) -> str:
    years = seconds / (365 * 86400)
    if years >= 2:
        return f"{counted(round(years))} years"
    return days(seconds)


class Verdict(NamedTuple):
    """What happens, then what to do about it."""

    sign: str
    phrase: str
    advice: str


def _fail(count: int) -> str:
    verb = "announce fails" if count == 1 else "announces fail"
    return f"{counted(count)} {verb}"


def _rest(announces: Announces) -> str:
    """The addresses that neither worked nor failed, or nothing."""
    said = [
        f"{counted(count)} {words}"
        for count, words in (
            (announces.waiting, "not contacted yet"),
            (announces.off, "off"),
            (announces.unknown, "in an unknown state"),
        )
        if count
    ]
    return f"{', '.join(said)}." if said else ""


def silent_since(silence: Silence | None, now: datetime) -> str:
    """`, since 18:20 today`, or nothing unless the history watched the
    silence all along and up to `now`."""
    if silence is None or not silence.watched:
        return ""
    if now.timestamp() - silence.last > MIDNIGHT_SLACK_SECONDS:
        return ""
    began = datetime.fromtimestamp(silence.since).astimezone()
    ago = (now.astimezone().date() - began.date()).days
    day = {0: "today", 1: "yesterday"}.get(ago, f"on {began.day} {began:%B}")
    return f", since {began:%H:%M} {day}"


def verdict(
    tracker: Tracker,
    library: Mapping[str, TorrentSnapshot],
    since: str = "",
) -> Verdict:
    """A sentence about every torrent holds only if every address said it,
    and on a library read whole. `since` is what `silent_since` wrote."""
    figures, announces = tracker.figures, tracker.announces
    count = plural(figures.torrent_count, "torrent")
    condition = tracker.condition
    sign = condition.sign
    among = " among those read" if announces.unread else ""
    rest = _rest(announces)
    if condition is Condition.SILENT:
        advice = "If it has moved, replace it. If it is gone, remove it."
        phrase = f"Not answering for any of {count}{since}."
        if announces.failing != announces.total:
            failed = _fail(announces.failing)
            phrase = f"Not answering{since}: {failed}, {rest}"
        return Verdict(sign, phrase, advice if tracker.named else "")
    if condition is Condition.FAILING:
        failed = _fail(announces.failing)
        return Verdict(sign, f"{failed}, with no reply{among}.", rest)
    if condition is Condition.OFF:
        kept = not figures.exclusive_torrent_count
        read = " read" if announces.unread else ""
        said = f"Every torrent{read} keeps another tracker."
        return Verdict(sign, "Turned off in qBittorrent.", said if kept else "")
    if condition is Condition.NEW:
        off = f", {counted(announces.off)} off" if announces.off else ""
        held = (library.get(one) for one in figures.torrent_hashes)
        stopped = all(one is None or one.is_paused for one in held)
        return Verdict(
            sign,
            f"Not contacted yet{off}{among}.",
            (
                "Its torrents are stopped: nothing is announced."
                if stopped
                else "qBittorrent announces to it in a moment."
            ),
        )
    if condition is Condition.UNREGISTERED:
        lost = counted(figures.unregistered_count)
        message = sanitize_tracker_text(figures.unregistered_message or "")
        said = f"It answers “{without_keys(spelled(message))}”."
        return Verdict(
            sign,
            f"{lost} of {count} are no longer registered.",
            said if message else "",
        )
    replied = f"{counted(announces.working)} of {counted(announces.total)}"
    if condition is Condition.PARTIAL:
        if announces.failing:
            phrase = f"{_fail(announces.failing)} among those read."
            return Verdict("!", phrase, rest)
        return Verdict(sign, f"Replied to {replied} announces read.", rest)
    if announces.failing:
        phrase = f"Working, but {_fail(announces.failing)}."
        return Verdict("!", phrase, rest)
    if announces.working != announces.total:
        return Verdict(sign, f"Working for {replied} announces.", rest)
    return Verdict(sign, f"Working for all {count}.", "")


class Mark(NamedTuple):
    """One kind of torrent among a tracker's, and the sign it is drawn
    with."""

    sign: str
    title: str
    ink: str


FAILING = Mark("×", "Failing", "error")
UNREGISTERED = Mark("!", "Unregistered", "warning")
SENDING = Mark("↑", "Sending", "upload")
RECEIVING = Mark("↓", "Receiving", "download")
QUIET = Mark("●", "Quiet", "faint")
STOPPED = Mark("·", "Stopped", "line")
_MARKS = (FAILING, UNREGISTERED, SENDING, RECEIVING, QUIET, STOPPED)


def _mark_of(tracker: Tracker, torrent: TorrentSnapshot) -> Mark:
    # The counts do not say which torrent failed, unless all of them did.
    if tracker.announces.failing == tracker.announces.total:
        return FAILING
    if torrent.hash in tracker.figures.unregistered_hashes:
        return UNREGISTERED
    if torrent.upload_rate and torrent.upload_rate >= torrent.download_rate:
        return SENDING
    if torrent.download_rate:
        return RECEIVING
    return STOPPED if torrent.is_paused else QUIET


def marked(
    tracker: Tracker, library: Mapping[str, TorrentSnapshot]
) -> list[tuple[Mark, list[TorrentSnapshot]]]:
    """The tracker's torrents still there, by kind, the busiest first."""
    kinds: dict[Mark, list[TorrentSnapshot]] = {}
    for torrent_hash in tracker.figures.torrent_hashes:
        torrent = library.get(torrent_hash)
        if torrent is not None:
            kinds.setdefault(_mark_of(tracker, torrent), []).append(torrent)
    return [
        (
            mark,
            sorted(
                kinds[mark],
                key=lambda t: (-t.upload_rate - t.download_rate, t.hash),
            ),
        )
        for mark in _MARKS
        if mark in kinds
    ]


#: Torrents a cell holds, columns it takes, and the braille dots it fills:
#: a sign each while there is room, then dots.
_DENSITIES: tuple[tuple[int, int, tuple[int, ...]], ...] = (
    (1, 2, ()),
    (2, 1, (1, 4)),
    (4, 1, (1, 16, 4, 128)),
    (8, 1, (1, 8, 2, 16, 4, 32, 64, 128)),
)


class Marks(NamedTuple):
    """The torrents of a tracker as a grid of cells, `step` columns each."""

    #: Torrents one sign, or one dot, stands for.
    per_mark: int
    columns: int
    step: int
    #: Glyph, kind, and what its torrents move.
    cells: list[tuple[str, Mark, int]]


def fit_marks(
    kinds: Sequence[tuple[Mark, Sequence[TorrentSnapshot]]],
    width: int,
    lines: int,
) -> Marks:
    """Each kind starts on a new cell: a cell has one colour."""
    for density in _DENSITIES:
        each, step, dots = density
        columns = width // step
        needed = sum(-(-len(torrents) // each) for _, torrents in kinds)
        if needed <= columns * lines:
            per_mark = 1
            break
    else:
        total = sum(len(torrents) for _, torrents in kinds)
        room = max(1, width * lines - len(kinds))
        per_mark = -(-total // (each * room))
    cells = []
    for mark, torrents in kinds:
        size = each * per_mark
        for start in range(0, len(torrents), size):
            held = torrents[start : start + size]
            glyph = mark.sign
            if dots:
                filled = -(-len(held) // per_mark)
                glyph = chr(0x2800 + sum(dots[:filled]))
            moved = sum(t.download_rate or t.upload_rate for t in held)
            cells.append((glyph, mark, moved))
    return Marks(per_mark, columns, step, cells)


class Sums:
    """The rates of each tracker's torrents, added up, reading by reading."""

    def __init__(self) -> None:
        self._trails: dict[str, deque[tuple[float, float]]] = {}

    def record(
        self,
        trackers: Sequence[Tracker],
        library: Mapping[str, TorrentSnapshot],
    ) -> None:
        moving = {
            torrent.hash: (torrent.upload_rate, torrent.download_rate)
            for torrent in library.values()
            if torrent.upload_rate or torrent.download_rate
        }
        kept = {}
        for tracker in trackers:
            up = down = 0
            for torrent_hash in tracker.figures.torrent_hashes:
                sent, received = moving.get(torrent_hash, (0, 0))
                up, down = up + sent, down + received
            trail = self._trails.get(tracker.key)
            if trail is None:
                trail = deque(maxlen=TRAIL)
            trail.append((float(up), float(down)))
            kept[tracker.key] = trail
        self._trails = kept

    def of(self, key: str) -> Sequence[tuple[float, float]]:
        return tuple(self._trails.get(key, ()))

    def now(self, key: str) -> tuple[float, float]:
        trail = self._trails.get(key)
        return trail[-1] if trail else (0.0, 0.0)

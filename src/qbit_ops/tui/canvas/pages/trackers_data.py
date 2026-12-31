"""The words and ranks of the Trackers page, drawn elsewhere."""

from __future__ import annotations

import re
from collections import Counter, deque
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from enum import Enum
from functools import lru_cache
from typing import NamedTuple

from qbit_core.features.history import MIDNIGHT_SLACK_SECONDS, Silence
from qbit_core.features.tracker_status import TrackerAggregate
from qbit_core.features.trackers import (
    compute_tracker_aggregate_health,
    sanitize_tracker_text,
)
from qbit_core.shared.parsers import format_bytes
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas import together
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
_TAGS = (
    "a|abbr|b|big|blockquote|body|br|button|center|code|dd|div|dl|dt|em|font"
    "|form|h[1-6]|head|hr|html|i|img|input|li|link|meta|ol|p|pre|s|script"
    "|small|span|strong|style|sub|sup|table|tbody|td|th|thead|title|tr|tt|u|ul"
)
#: A tag of a web page, one whose address was taken out with its end included:
#: not any words a tracker puts between `<` and `>`.
_MARKUP = re.compile(
    rf"</?(?:{_TAGS})\s*/?>|<!(?:doctype|--)[^<>]*>"
    rf"|<(?:{_TAGS})\s+[\w-]+\s*=[^<>]*(?:>|(?=<))",
    re.IGNORECASE,
)
#: What a tag leaves before the end of a clause.
_LOOSE = re.compile(r" (?=[,.](?: |$))")


def without_keys(text: str) -> str:
    """`text` with every word that looks like a key written `<key>`."""

    def shown(found: re.Match[str]) -> str:
        word = found.group()
        return word if word.isalpha() or word.isdigit() else "<key>"

    return _KEY_SHAPE.sub(shown, text)


@lru_cache(maxsize=32)
def answer_words(message: str) -> str:
    """What a tracker answered as plain words, without a key nor the tags of
    a web page: they are a stranger's. The tags go first, as one may stand
    between a key and its name."""
    plain = " ".join(_MARKUP.sub(" ", message).split())
    said = sanitize_tracker_text(_LOOSE.sub("", plain) or message)
    return without_keys(spelled(said))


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


def merged(
    readings: Sequence[tuple[str, TrackerReading | None, int]],
) -> TrackerReading | None:
    """What several instances read of their trackers, as one reading: each
    torrent is named by its instance and its hash, and a tracker adds up
    what it has on each. A tracker silent on one instance is silent, as on
    the Overview.

    `readings` gives, per instance, its name, its reading and the size of
    its library, counted as not read while it has none. `None` when no
    instance has a reading.
    """
    read = [(name, reading) for name, reading, _ in readings if reading]
    if not read:
        return None
    figures: dict[str, list[TrackerAggregate]] = {}
    for name, reading in read:
        for each in reading.report.trackers:
            figures.setdefault(each.identity, []).append(
                replace(
                    each,
                    torrent_hashes=_keyed(name, each.torrent_hashes),
                    unregistered_hashes=_keyed(name, each.unregistered_hashes),
                )
            )
    reports = [reading.report for _, reading in read]
    missing = sum(size for _, reading, size in readings if reading is None)
    report = replace(
        reports[0],
        generated_at=max(each.generated_at for each in reports),
        scanned_torrents=sum(each.scanned_torrents for each in reports),
        matched_torrents=sum(each.matched_torrents for each in reports),
        trackers=tuple(map(_added_up, figures.values())),
        collection_errors=sum(each.collection_errors for each in reports),
        unread_torrents=missing + sum(each.unread_torrents for each in reports),
    )
    announcing: Counter[str] = Counter()
    for _, reading in read:
        announcing.update(reading.announcing)
    return TrackerReading(
        report=report,
        unregistered=frozenset(
            together.key(name, torrent)
            for name, reading in read
            for torrent in reading.unregistered
        ),
        answers={
            host: all(one.answers.get(host, True) for _, one in read)
            for _, reading in read
            for host in reading.answers
        },
        silent=frozenset(
            together.key(name, torrent)
            for name, reading in read
            for torrent in reading.silent
        ),
        hosts={
            together.key(name, torrent): hosts
            for name, reading in read
            for torrent, hosts in reading.hosts.items()
        },
        active={
            together.key(name, torrent): urls
            for name, reading in read
            for torrent, urls in reading.active.items()
        },
        announcing=announcing,
    )


def _keyed(instance: str, hashes: Iterable[str]) -> frozenset[str]:
    return frozenset(together.key(instance, each) for each in hashes)


def _added_up(parts: Sequence[TrackerAggregate]) -> TrackerAggregate:
    """One tracker over several instances, from what it is on each."""
    first = parts[0]
    if len(parts) == 1:
        return first
    sent = [part.uploaded_bytes for part in parts]
    received = [part.downloaded_bytes for part in parts]
    uploaded = None if None in sent else sum(filter(None, sent))
    downloaded = None if None in received else sum(filter(None, received))
    ratio = buffer = None
    if uploaded is not None and downloaded is not None:
        ratio = uploaded / downloaded if downloaded > 0 else None
        buffer = uploaded - downloaded
    healthy = sum(part.healthy_count for part in parts)
    warning = sum(part.warning_count for part in parts)
    critical = sum(part.critical_count for part in parts)
    disabled = sum(part.disabled_count for part in parts)
    unknown = sum(part.unknown_count for part in parts)
    heard = {part.answering for part in parts}
    return replace(
        first,
        health=compute_tracker_aggregate_health(
            healthy=healthy,
            warning=warning,
            critical=critical,
            disabled=disabled,
            unknown=unknown,
        ),
        torrent_count=sum(part.torrent_count for part in parts),
        exclusive_torrent_count=sum(
            part.exclusive_torrent_count for part in parts
        ),
        endpoint_count=sum(part.endpoint_count for part in parts),
        healthy_count=healthy,
        warning_count=warning,
        critical_count=critical,
        disabled_count=disabled,
        unknown_count=unknown,
        representative_message=next(
            filter(None, (part.representative_message for part in parts)), None
        ),
        total_size_bytes=sum(part.total_size_bytes for part in parts),
        downloaded_bytes=downloaded,
        uploaded_bytes=uploaded,
        aggregate_ratio=ratio,
        seeding_time_total_seconds=sum(
            part.seeding_time_total_seconds for part in parts
        ),
        buffer_bytes=buffer,
        unregistered_count=sum(part.unregistered_count for part in parts),
        unregistered_message=next(
            filter(None, (part.unregistered_message for part in parts)), None
        ),
        unregistered_size_bytes=sum(
            part.unregistered_size_bytes for part in parts
        ),
        download_rate_bytes=sum(part.download_rate_bytes for part in parts),
        upload_rate_bytes=sum(part.upload_rate_bytes for part in parts),
        state_counts={
            group: sum(part.state_counts.get(group, 0) for part in parts)
            for group in first.state_counts
        },
        torrent_hashes=frozenset().union(
            *(part.torrent_hashes for part in parts)
        ),
        unregistered_hashes=frozenset().union(
            *(part.unregistered_hashes for part in parts)
        ),
        answering=False if False in heard else True if True in heard else None,
    )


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
    """What happens, then what to do about it, and what the tracker says."""

    sign: str
    phrase: str
    advice: str
    answer: str = ""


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
    """What to say of `tracker`, with its own words when it fails. `since`
    is what `silent_since` wrote."""
    figures, answer = tracker.figures, ""
    if tracker.condition is Condition.UNREGISTERED:
        if message := figures.unregistered_message:
            answer = f"It answers “{answer_words(message)}”."
    elif tracker.announces.failing and figures.representative_message:
        answer = f"“{answer_words(figures.representative_message)}”"
    return _judged(tracker, library, since)._replace(answer=answer)


def _judged(
    tracker: Tracker, library: Mapping[str, TorrentSnapshot], since: str
) -> Verdict:
    """A sentence about every torrent holds only if every address said it,
    and on a library read whole."""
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
        said = f"{lost} of {count} are no longer registered."
        return Verdict(sign, said, "")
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


def _mark_of(tracker: Tracker, key: str, torrent: TorrentSnapshot) -> Mark:
    # The counts do not say which torrent failed, unless all of them did.
    if tracker.announces.failing == tracker.announces.total:
        return FAILING
    if key in tracker.figures.unregistered_hashes:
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
            mark = _mark_of(tracker, torrent_hash, torrent)
            kinds.setdefault(mark, []).append(torrent)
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
            key: (torrent.upload_rate, torrent.download_rate)
            for key, torrent in library.items()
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

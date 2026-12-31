"""What the History page says of its days, its totals and its facts.

The days and the events are those `qbit-ops report` gives, the changes
those `qbit-ops undo --list` gives: nothing is summed again here. A day
without a reading is unknown, never zero.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from enum import Enum
from functools import cached_property, lru_cache
from typing import NamedTuple

from qbit_core.features.history import (
    HistoryDay,
    HistoryEvent,
    HistoryReport,
    RecordedHistory,
    RecorderState,
    report_history,
)
from qbit_core.features.trackers import tracker_host_or_none
from qbit_core.features.undo import (
    ChangeRecord,
    RecordedTorrent,
    UndoPlan,
    irreversible_reason,
    is_recordable_text,
)
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.parsers import format_byte_rate, format_bytes
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.changes_store import JournalEntry
from qbit_ops.history_store import Visit
from qbit_ops.tui.canvas import together
from qbit_ops.tui.canvas.figures import counted, plural, rounded
from qbit_ops.tui.canvas.frame import (
    clipped,
    spelled,
    torrent_name,
    tracker_host,
    width_of,
    wrapped,
)

#: A year, today included.
DAYS = 365


def local_today() -> date:
    return datetime.now().astimezone().date()


def report_of(
    history: RecordedHistory, today: date, *, events: bool = True
) -> HistoryReport:
    """What `history` says of the year that ends `today`. Without `events`,
    none of them is read."""
    since = today - timedelta(days=DAYS - 1)
    if not events:
        history = replace(history, events=[])
    return report_history(history, since=since, until=today)


def _day_together(same: Sequence[HistoryDay], unread: int) -> HistoryDay:
    """One day of several instances as one, partial when one of them has no
    record of it. With nothing sent by the others, such a day is unknown
    rather than a day of nothing."""
    known = [day for day in same if day.sent is not None]
    short = bool(unread) or len(known) < len(same)
    sent = sum(day.sent or 0 for day in known)
    if not known or (short and not sent):
        return HistoryDay(same[0].day)
    received = sum(day.received or 0 for day in known)
    partial = short or any(day.partial for day in known)
    return HistoryDay(same[0].day, sent, received, partial)


def today_together(
    histories: Sequence[RecordedHistory], unread: int, today: date
) -> HistoryDay:
    """What the instances which have a record of `today` moved in it. Here
    `partial` only says that one of them is left out."""
    same = [
        report_history(
            replace(history, events=[]), since=today, until=today
        ).days[0]
        for history in histories
    ]
    known = [day for day in same if day.sent is not None]
    if not known:
        return HistoryDay(today)
    return HistoryDay(
        today,
        sum(day.sent or 0 for day in known),
        sum(day.received or 0 for day in known),
        bool(unread) or len(known) < len(same),
    )


def amount(size: int) -> str:
    return rounded(format_bytes(size))


def day_name(day: date, today: date, *, short: bool = False) -> str:
    back = (today - day).days
    if back == 0:
        return "Today"
    if back == 1:
        return "Yesterday"
    if short:
        return f"{day:%a} {day.day} {day:%b}"
    return f"{day:%A} {day.day} {day:%B}"


def span(seconds: float) -> str:
    """`14 min`, `3 hours`, `2 days`."""
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"{minutes} min"
    hours = round(seconds / 3600)
    if hours < 48:
        return plural(hours, "hour")
    return plural(round(seconds / 86400), "day")


class Total(NamedTuple):
    sign: str
    name: str
    value: str


def totals_of(
    report: HistoryReport, *, short: bool = False
) -> tuple[Total, ...]:
    """The year in four figures. `short`: an instance is left out of it."""
    known = [day for day in report.days if day.sent is not None]
    best = max(known, key=lambda day: day.sent or 0, default=None)
    least = "≥ " if short else ""
    sent, received = (
        "unknown" if moved is None else f"{least}{amount(moved)}"
        for moved in (report.sent, report.received)
    )
    totals = [Total("↑", "Sent", sent), Total("↓", "Received", received)]
    if best is not None and best.sent:
        of = "≥ " if best.partial else ""
        said = f"{of}{amount(best.sent)}, {best.day:%b} {best.day.day}"
        totals.append(Total("●", "Best Day", said))
    said = f"{report.days_known} of {len(report.days)}"
    totals.append(Total("●", "Days Known", said))
    return tuple(totals)


class DaySums(NamedTuple):
    """The amounts of one day, in words. `lines` is empty when unknown."""

    lines: tuple[tuple[str, str], ...]
    note: str = ""


def sums_of(day: HistoryDay) -> DaySums:
    if day.sent is None or day.received is None:
        return DaySums((), "Unknown: qbit-ops was not recording.")
    net = day.sent - day.received
    gain = "Buffer gained" if net >= 0 else "Buffer spent"
    note = ""
    if day.partial:
        note = "Only part of this day was read."
    return DaySums(
        (
            ("Sent", amount(day.sent)),
            ("Received", amount(day.received)),
            (gain, amount(abs(net))),
        ),
        note,
    )


# -- the facts ---------------------------------------------------------------


class Kind(Enum):
    """What a fact is, by the sign it shows."""

    ARRIVED = "↓"
    CHANGE = "✓"
    REMOVED = "−"
    PROBLEM = "!"


class ViewOfFacts(NamedTuple):
    title: str
    kinds: tuple[Kind, ...]
    #: What the calendar counts in this view.
    counts: str


VIEWS = (
    ViewOfFacts("All", tuple(Kind), "Sent per day"),
    ViewOfFacts("Arrived", (Kind.ARRIVED,), "Arrived per day"),
    ViewOfFacts("Changes", (Kind.CHANGE, Kind.REMOVED), "Days with a change"),
    ViewOfFacts("Problems", (Kind.PROBLEM,), "Days with a problem"),
)


@dataclass(slots=True)
class Fact:
    """One line of what happened.

    `key` names it from one reading to the next. `target` is the tab that
    Enter opens, on the line `line`. `entry` is its change in the journal.
    `torrent` is the one an arrival brought and that is still there, as it
    was when the facts were read: `detailed` writes what it is now.
    """

    at: int
    day: date
    clock: str
    kind: Kind
    text: str
    value: str = ""
    phrase: str = ""
    figures: tuple[tuple[str, str], ...] = ()
    target: str = ""
    line: str = ""
    entry: JournalEntry | None = None
    key: str = ""
    torrent: TorrentSnapshot | None = None
    #: A change not known to have been carried out whole.
    unfinished: bool = False
    #: A silence that has not ended.
    ongoing: bool = False
    #: The instance it comes from, empty while one is on screen.
    instance: str = ""


def read_up_to(
    history: RecordedHistory | None, journal_at: float | None, now: float
) -> Visit:
    """What is read of `history`, `None` when it could not be, and of the
    journal read at `journal_at`."""
    events = arrived = None
    if history is not None:
        state = history.state
        events = int(now) if state is None else state.seen_at
        # An arrival is dated from its addition: never before the last
        # reading that counted the library, but maybe before later ones.
        arrived = events
        if state is not None and state.counted_at is not None:
            arrived = state.counted_at
    changes = None if journal_at is None else int(journal_at)
    return Visit(arrived, events, changes)


def is_new(fact: Fact, visit: Visit) -> bool:
    """Whether `fact` is later than what `visit` read of its source."""
    if fact.entry is not None:
        since = visit.changes
    elif fact.kind is Kind.ARRIVED:
        since = visit.arrived
    else:
        since = visit.events
    # A line with no time says that nothing happened.
    return since is not None and bool(fact.clock) and fact.at > since


_LASTING = "Lasting"


def detailed(
    fact: Fact, torrents: Mapping[str, TorrentSnapshot], now: float
) -> Fact:
    """`fact` with what moves while it stays: the figures of the torrent it
    brought, as `torrents` has it, and how long a silence has lasted."""
    if fact.ongoing:
        fact.figures = tuple(
            (title, span(now - fact.at) if title == _LASTING else value)
            for title, value in fact.figures
        )
    if fact.torrent is not None:
        torrent = torrents.get(fact.line, fact.torrent)
        size = amount(torrent.size) if torrent.size > 0 else ""
        figures = [("Size", size)] if size else []
        figures.append(("Ratio", f"{torrent.ratio:.2f}"))
        figures.append(("Category", spelled(torrent.category) or "none"))
        fact.value, fact.figures = size, tuple(figures)
    return fact


def _fact(at: int, kind: Kind, text: str, **more: object) -> Fact:
    moment = datetime.fromtimestamp(at)
    clock = f"{moment.hour:02}:{moment.minute:02}"
    return Fact(at, moment.date(), clock, kind, text, **more)  # type: ignore[arg-type]


class _Library:
    """The torrents there now, found by what a fact kept of them."""

    def __init__(self, torrents: Iterable[TorrentSnapshot]) -> None:
        self._torrents = tuple(torrents)

    @cached_property
    def hashes(self) -> dict[str, TorrentSnapshot]:
        return {torrent.hash: torrent for torrent in self._torrents}

    @cached_property
    def added(self) -> dict[tuple[str, int], TorrentSnapshot]:
        return {
            (torrent.name, int(torrent.added_at.timestamp())): torrent
            for torrent in self._torrents
            if torrent.added_at is not None
        }

    @cached_property
    def named(self) -> dict[str, list[TorrentSnapshot]]:
        named: dict[str, list[TorrentSnapshot]] = {}
        for torrent in self._torrents:
            named.setdefault(torrent.name, []).append(torrent)
        return named


def facts_of(
    report: HistoryReport,
    state: RecorderState | None,
    journal: Sequence[JournalEntry],
    torrents: Iterable[TorrentSnapshot],
    now: float,
) -> tuple[Fact, ...]:
    """Everything dated within the year of `report`, newest first."""
    library = _Library(torrents)
    changes = [
        fact
        for entry in journal
        if (fact := _change(entry, library)) is not None
        and report.since <= fact.day <= report.until
    ]
    facts = [
        *_events(report.events, state, library, now),
        *_left(report.events, changes),
        *changes,
    ]
    facts.sort(key=lambda fact: fact.at, reverse=True)
    seen: dict[str, int] = {}
    for fact in facts:
        key = fact.entry.id if fact.entry else f"{fact.at} {fact.text}"
        number = seen[key] = seen.get(key, 0) + 1
        fact.key = f"{key} {number}"
    return tuple(facts)


def _events(
    events: Sequence[HistoryEvent],
    state: RecorderState | None,
    library: _Library,
    now: float,
) -> Iterable[Fact]:
    # A silence that ended is one fact, told where it began.
    ended = {
        (event.kind.split("_")[0], event.subject, event.at - event.seconds)
        for event in events
        if event.kind.endswith("_back") and event.seconds is not None
    }
    unregistered: dict[tuple[int, str], list[HistoryEvent]] = {}
    for event in events:
        match event.kind:
            case "arrived":
                yield _arrival(event, library)
            case "unregistered":
                key = (event.at, event.host)
                unregistered.setdefault(key, []).append(event)
            case "tracker_back" | "instance_back":
                yield _ended(event)
            case "tracker_silent" | "instance_silent":
                source = event.kind.split("_")[0]
                if (source, event.subject, event.at) not in ended:
                    yield _silent(event, state, now)
    for (at, host), gone in unregistered.items():
        yield _gone(at, host, gone, library)


def _left(
    events: Sequence[HistoryEvent], changes: Sequence[Fact]
) -> Iterable[Fact]:
    """The torrents a reading no longer found, one fact a reading, without
    those a deletion of the journal already tells.

    A deletion tells the first departure of each of its torrents seen after
    it, unless a torrent of that name arrived in between.
    """
    gone = sorted(
        (event for event in events if event.kind == "removed"),
        key=lambda event: event.at,
    )
    if not gone:
        return
    deleted: dict[str, list[int]] = {}
    for fact in changes:
        if fact.kind is Kind.REMOVED and fact.entry and fact.entry.record:
            for torrent in fact.entry.record.torrents:
                name = _same_name(torrent.name or torrent.hash)
                deleted.setdefault(name, []).append(fact.at)
    arrived: dict[str, list[int]] = {}
    for event in events:
        if event.kind == "arrived":
            arrived.setdefault(_same_name(event.subject), []).append(event.at)
    for times in (*deleted.values(), *arrived.values()):
        times.sort(reverse=True)

    since: dict[str, int] = {}
    readings: dict[int, list[str]] = {}
    for event in gone:
        name = _same_name(event.subject)
        arrivals = arrived.get(name, [])
        while arrivals and arrivals[-1] <= event.at:
            since[name] = arrivals.pop()
        deletions = deleted.get(name, [])
        while deletions and deletions[-1] < since.get(name, 0):
            deletions.pop()
        if deletions and deletions[-1] <= event.at:
            deletions.pop()
        else:
            readings.setdefault(event.at, []).append(
                torrent_name(event.subject)
            )
    for at, names in readings.items():
        text, phrase = f"{names[0]} removed", ""
        if len(names) > 1:
            text = f"{plural(len(names), 'torrent')} removed"
            phrase = ", ".join(names[:5])
        figures = (("Torrents", counted(len(names))),)
        yield _fact(at, Kind.REMOVED, text, phrase=phrase, figures=figures)


@lru_cache(maxsize=1 << 16)
def _same_name(name: str) -> str:
    """`name` as the journal and the history both can hold it: each hides
    a link its own way, and has hidden more names than it does now.

    Kept: every name of the year comes back each time the facts are read.
    """
    if name == "(link)" or not is_recordable_text(name):
        return "<redacted>"
    return name


def _arrival(event: HistoryEvent, library: _Library) -> Fact:
    torrent = library.added.get((event.subject, event.at))
    name = torrent_name(event.subject)
    if torrent is None:
        return _fact(event.at, Kind.ARRIVED, name)
    return _fact(
        event.at,
        Kind.ARRIVED,
        name,
        target="Torrents",
        line=torrent.hash,
        torrent=torrent,
    )


def _subject(event: HistoryEvent) -> str:
    if event.kind.startswith("instance"):
        return "qBittorrent"
    return tracker_host(event.subject)


def _tracker_link(event: HistoryEvent) -> dict[str, object]:
    if event.kind.startswith("instance"):
        return {}
    value = plural(event.torrents, "torrent") if event.torrents else ""
    return {"value": value, "target": "Trackers", "line": event.subject}


def _ended(event: HistoryEvent) -> Fact:
    lasted = span(event.seconds or 0)
    at = event.at - (event.seconds or 0)
    phrase = "It came back by itself."
    if not event.observed:
        phrase = "It came back. qbit-ops did not watch all of it."
    return _fact(
        at,
        Kind.PROBLEM,
        f"{_subject(event)} did not answer for {lasted}",
        phrase=phrase,
        figures=(
            ("Lasted", lasted),
            ("Back At", f"{datetime.fromtimestamp(event.at):%H:%M}"),
        ),
        **_tracker_link(event),
    )


def _silent(
    event: HistoryEvent, state: RecorderState | None, now: float
) -> Fact:
    silence, dated = None, True
    if state is not None:
        if event.kind == "instance_silent":
            silence = state.silence
        else:
            silence = state.silent_trackers.get(event.subject)
            # Silent when first read: it may be far older than its date.
            dated = state.saw_start(event.subject)
    still = silence is not None and silence.since == event.at
    figures = []
    if event.torrents:
        figures.append(("Torrents", counted(event.torrents)))
    phrase = ""
    if still and dated:
        figures.append((_LASTING, span(now - event.at)))
        phrase = "It still does not answer."
    elif still:
        phrase = "It still does not answer. qbit-ops did not see it stop."
    return _fact(
        event.at,
        Kind.PROBLEM,
        f"{_subject(event)} stopped answering",
        phrase=phrase,
        figures=tuple(figures),
        ongoing=still,
        **_tracker_link(event),
    )


def _gone(
    at: int, host: str, gone: Sequence[HistoryEvent], library: _Library
) -> Fact:
    said = [torrent_name(event.subject) for event in gone]
    found = library.named.get(gone[0].subject, [])
    line = found[0].hash if len(found) == 1 else ""
    many = plural(len(gone), "torrent")
    text = f"{said[0]} is no longer registered on its tracker"
    phrase = ""
    if len(gone) > 1:
        text = f"{many} are no longer registered"
        phrase = ", ".join(said[:5])
    if host:
        text = f"{tracker_host(host)} no longer knows {many}"
        phrase = said[0]
        if len(gone) > 1:
            phrase = "Seeding them brings nothing there any more."
    figures = [("Torrents", counted(len(gone)))]
    sizes = [event.size for event in gone if event.size is not None]
    size = amount(sum(sizes)) if len(sizes) == len(gone) else ""
    if size:
        figures.append(("Size", size))
    return _fact(
        at,
        Kind.PROBLEM,
        text,
        value=size,
        phrase=phrase,
        figures=tuple(figures),
        target="Torrents" if line else "",
        line=line,
    )


#: What each change did, `{}` standing for what it did it to.
_DONE = {
    MutationOperation.TORRENTS_PAUSE: "Paused {}",
    MutationOperation.TORRENTS_RESUME: "Resumed {}",
    MutationOperation.TORRENTS_START: "Started {}",
    MutationOperation.TORRENTS_DELETE: "Deleted {}",
    MutationOperation.TORRENTS_IMPORT: "Imported {}",
    MutationOperation.TORRENTS_ADD: "Added {}",
    MutationOperation.TORRENTS_CATEGORY_SET: "Set the category of {}",
    MutationOperation.TORRENTS_CATEGORY_CLEAR: "Cleared the category of {}",
    MutationOperation.TORRENTS_TAG_ADD: "Tags added to {}",
    MutationOperation.TORRENTS_TAG_REMOVE: "Tags removed from {}",
    MutationOperation.TORRENTS_THROTTLE: "Limits set on {}",
    MutationOperation.BACKUP_RESTORE: "Restored a backup over {}",
    MutationOperation.TRACKERS_ADD_IF_PRESENT: "Added a tracker to {}",
    MutationOperation.TRACKERS_REMOVE: "Removed a tracker from {}",
    MutationOperation.TRACKERS_REPLACE: "Replaced a tracker on {}",
    MutationOperation.TRACKERS_REPLACE_PASSKEY: "Passkey changed on {}",
    MutationOperation.UNDO: "Undid a change on {}",
}


def moment_of(entry: JournalEntry) -> int | None:
    try:
        return int(datetime.fromisoformat(entry.at).timestamp())
    except (ValueError, OverflowError, OSError):
        return None


def _change(entry: JournalEntry, library: _Library) -> Fact | None:
    at = moment_of(entry)
    if at is None:
        return None
    record = entry.record
    if record is None:
        return _fact(
            at,
            Kind.CHANGE,
            "A change that can't be read",
            phrase=cannot_undo(entry),
            entry=entry,
            unfinished=True,
        )
    try:
        operation = MutationOperation(record.action)
    except ValueError:
        operation = None
    who = plural(record.count, "torrent")
    if record.count == 1 and len(record.torrents) == 1:
        who = torrent_name(record.torrents[0].name) or who
    text = (
        _DONE.get(operation, "Changed {}").format(who)
        if operation
        else (f"Changed {who}")
    )
    moved = _values(record, "category")
    if operation is MutationOperation.TORRENTS_CATEGORY_SET and moved:
        text = f"Moved {who} to {moved[1]}"
    value = ""
    if operation is MutationOperation.TRACKERS_REPLACE:
        if hosts := _hosts(record):
            text = f"Replaced {hosts[0]} with {hosts[1]}"
            value = plural(record.count, "torrent")
    figures = _figures(record)
    removed = operation is MutationOperation.TORRENTS_DELETE
    # A change that was not seen through says nothing of the whole.
    if entry.state == "applied":
        if removed:
            more, value, files = _removal(record)
            text += more
            figures += files
        if operation is MutationOperation.TORRENTS_IMPORT:
            if record.stopped:
                text += ", stopped"
            if record.size_bytes is not None:
                value = amount(record.size_bytes)
                figures += (("Size", value),)
    if entry.undone_at is not None:
        value = "partly undone" if record.kept else "undone"
    there = next(
        (one.hash for one in record.torrents if one.hash in library.hashes),
        "",
    )
    return _fact(
        at,
        Kind.REMOVED if removed else Kind.CHANGE,
        text,
        value=value,
        phrase=_note(entry),
        figures=figures,
        target="Torrents" if there else "",
        line=there,
        entry=entry,
        unfinished=_unfinished(entry),
    )


def title_of(entry: JournalEntry, torrents: Iterable[TorrentSnapshot]) -> str:
    """The line History gives `entry`."""
    fact = _change(entry, _Library(torrents))
    return "A change" if fact is None else fact.text


def _removal(
    record: ChangeRecord,
) -> tuple[str, str, tuple[tuple[str, str], ...]]:
    """What a removal says of the files: the end of its line, its value and
    its figures. Nothing for a record that does not know."""
    if record.files == "kept":
        return ", files kept", "", (("Files", "kept"),)
    if record.files != "deleted":
        return "", "", ()
    more = " and its files" if record.count == 1 else " and their files"
    value, figures = "", [("Files", "deleted")]
    if record.freed_bytes:
        value = f"{amount(record.freed_bytes)} freed"
        figures = [("Freed", amount(record.freed_bytes))]
    if record.shared:
        figures.append(("Shared Files", f"{counted(record.shared)} kept"))
    return more, value, tuple(figures)


UNDOABLE = "Press u to put it back as it was."
UNFINISHED = "Did not finish."


def cannot_undo(entry: JournalEntry) -> str:
    """Why `entry` is not offered for undoing, empty when it is."""
    record = entry.record
    if record is None:
        return "This entry cannot be read."
    if entry.undone_at is not None:
        return "Partly undone since." if record.kept else "Undone since."
    try:
        operation = MutationOperation(record.action)
    except ValueError:
        return "This change can't be undone."
    if reason := irreversible_reason(operation):
        return reason
    if not any(torrent.changes for torrent in record.torrents):
        return " ".join(map(spelled, record.kept)) or "Nothing to put back."
    return ""


def _unfinished(entry: JournalEntry) -> bool:
    if entry.record is None or entry.undone_at is not None:
        return False
    return entry.state != "applied"


def _note(entry: JournalEntry) -> str:
    """What is to know about a change now."""
    said = cannot_undo(entry) or UNDOABLE
    return f"{UNFINISHED} {said}" if _unfinished(entry) else said


def change_words(torrent: RecordedTorrent) -> str:
    """What undoing puts back on one torrent, in a few words."""
    said = []
    for change in torrent.changes:
        match change.kind:
            case "run":
                said.append("start it" if change.after else "stop it")
            case "category":
                said.append(f"category {_category(change.after)}")
            case "tag":
                verb = "add" if change.after else "remove"
                said.append(f"{verb} tag {spelled(change.key)}")
            case "download_limit":
                said.append(f"download {_limit(change.after)}")
            case "upload_limit":
                said.append(f"upload {_limit(change.after)}")
            case "tracker":
                # A recorded URL is bare, and still never shown.
                said.append("its tracker")
            case "present":
                pass
    return ", ".join(said)


class Said(NamedTuple):
    """A line of the preview of an undo, and whether it warns."""

    text: str
    warns: bool = False
    #: Of a line of names: the first ones, and how many there are.
    names: tuple[str, ...] = ()
    count: int = 0
    #: Of a line of an instance which was not read: its name, and why.
    unread: str = ""
    why: str = ""
    #: Of a line of what failed on one instance of several: its name.
    on: str = ""
    #: Of a line of a change the journal of `on` did not keep.
    unrecorded: bool = False


def _by(
    words: Iterable[tuple[str, str]],
) -> Iterable[tuple[str, Sequence[str]]]:
    """`(what, name)` pairs as one line a `what`, with its names."""
    groups: dict[str, list[str]] = {}
    for what, name in words:
        groups.setdefault(what, []).append(spelled(name))
    for number, (what, names) in enumerate(groups.items()):
        if number == _GROUPS:
            rest = list(groups.values())[number:]
            count = plural(sum(map(len, rest)), "other torrent")
            yield f"And {count}, with other values", ()
            return
        yield f"{what}: {plural(len(names), 'torrent')}", names


_GROUPS, _NAMES = 4, 3


def _more(rest: int) -> str:
    return f" and {counted(rest)} more" if rest else ""


def _named(names: Sequence[str]) -> Said:
    """The first names of a line, and how many are left."""
    first = tuple(names[:_NAMES])
    text = f"  {', '.join(first)}{_more(len(names) - len(first))}"
    return Said(text, names=first, count=len(names))


def named_within(
    names: Sequence[str], count: int, width: int, *, lead: str, joint: str
) -> str:
    """`lead` and the first of `names` which fit in `width` cells, then how
    many more of `count`, written in full. A first name too long is cut."""
    used, shown = width_of(lead) - width_of(joint), 0
    for number, name in enumerate(names, 1):
        used += width_of(joint) + width_of(name)
        if used + width_of(_more(count - number)) <= width:
            shown = number
    if shown:
        return f"{lead}{joint.join(names[:shown])}{_more(count - shown)}"
    more = _more(count - 1)
    room = width - width_of(lead) - width_of(more)
    return f"{lead}{clipped(names[0], room)}{more}"


def preview_of(entry: JournalEntry, plan: UndoPlan) -> tuple[Said, ...]:
    """What undoing `entry` would send, and what it would leave."""
    record = entry.record
    assert record is not None
    said = []
    if entry.state != "applied":
        said.append(Said(UNFINISHED, True))
    said += [Said(spelled(kept), True) for kept in record.kept]
    if any(c.kind == "category" for t in plan.changes for c in t.changes):
        said.append(Said(_CATEGORY_MOVES, True))
        said.append(Said(_CATEGORY_MOVES_END, True))
    if not plan.changes:
        said.append(Said("Nothing to put back."))
    for head, names in _by((change_words(t), t.name) for t in plan.changes):
        said.append(Said(head[:1].upper() + head[1:]))
        if names:
            said.append(_named(names))
    left = ((f"Left as is, {one.reason}", one.name) for one in plan.left)
    for head, names in _by(left):
        said.append(Said(spelled(head), True))
        if names:
            said.append(_named(names))
    if plan.gone:
        said.append(Said(f"{counted(len(plan.gone))} no longer there.", True))
    if plan.already:
        said.append(Said(f"{counted(plan.already)} already as before."))
    return tuple(said)


def left_behind(record: ChangeRecord, plan: UndoPlan) -> str:
    """What an undo just carried out put back and left, empty when it put
    everything back. A torrent with one value put back and another left is
    counted once, as put back in part."""
    changed = {one.hash for one in plan.changes}
    left = {one.hash for one in plan.left}
    if not (record.kept or left or plan.gone):
        return ""
    whole, part = len(changed - left), len(changed & left)
    said = []
    if whole or not part:
        said.append(f"{plural(whole, 'torrent')} put back")
    if part:
        many = counted(part) if said else plural(part, "torrent")
        said.append(f"{many} put back in part")
    if left := left - changed:
        said.append(f"{counted(len(left))} left as is")
    if plan.gone:
        said.append(f"{counted(len(plan.gone))} no longer there")
    return f"Partly undone: {', '.join(said)}"


def fitted(lines: Sequence[Said], width: int, room: int) -> Sequence[Said]:
    """`lines` in at most `room` rows of `width` cells. A warning takes the
    rows it needs, and is the last to give one up. Names too long for a row
    give way to the count of the rest."""
    rows = []
    for line in lines:
        if line.warns:
            rows += (Said(text, True) for text in wrapped(line.text, width))
        elif line.count and width_of(line.text) > width:
            names = named_within(
                line.names, line.count, width, lead="  ", joint=", "
            )
            rows.append(Said(names))
        else:
            rows.append(Said(line.text))
    if len(rows) <= room:
        return rows
    spare = room - 1 - sum(row.warns for row in rows)
    kept = []
    for row in rows:
        if not row.warns:
            if spare <= 0:
                continue
            spare -= 1
        kept.append(row)
    return (*kept[: room - 1], Said("…", True))


_CATEGORY_MOVES = "Restoring a category may move files"
_CATEGORY_MOVES_END = "under Automatic Torrent Management."


def _limit(rate: object) -> str:
    if not isinstance(rate, int) or rate <= 0:
        return "no limit"
    return rounded(format_byte_rate(rate))


def _hosts(record: ChangeRecord) -> tuple[str, str] | None:
    """The tracker a replacement took off and the one it put in, when the
    journal names one host of each for all its torrents."""
    old: set[str] = set()
    new: set[str] = set()
    for torrent in record.torrents:
        changes = [one for one in torrent.changes if one.kind == "tracker"]
        if not changes:
            return None
        old.update(one.key for one in changes)
        new.update(one.into for one in changes if one.into)
    before = set(map(tracker_host_or_none, old))
    after = set(map(tracker_host_or_none, new))
    if len(record.torrents) != record.count or before == after:
        return None
    if len(before) != 1 or len(after) != 1:
        return None
    first, second = before.pop(), after.pop()
    if first is None or second is None:
        return None
    return tracker_host(first), tracker_host(second)


def _values(record: ChangeRecord, kind: str) -> tuple[str, str] | None:
    """Before and after of `kind`, when one pair says it for every torrent.
    `before` is empty when the torrents did not all have the same.
    """
    befores: set[object] = set()
    afters: set[object] = set()
    for torrent in record.torrents:
        for change in torrent.changes:
            if change.kind == kind:
                befores.add(change.before)
                afters.add(change.after)
    if len(afters) != 1:
        return None
    say = _limit if kind.endswith("limit") else _category
    before = say(befores.pop()) if len(befores) == 1 else ""
    return before, say(afters.pop())


def _category(name: object) -> str:
    return spelled(str(name)) if name else "none"


def _tags(torrents: Sequence[RecordedTorrent]) -> str:
    keys = {
        change.key
        for torrent in torrents
        for change in torrent.changes
        if change.kind == "tag"
    }
    return ", ".join(sorted(map(spelled, keys)))


def _figures(record: ChangeRecord) -> tuple[tuple[str, str], ...]:
    figures = [("Torrents", counted(record.count))]
    for kind, title in (
        ("category", "Category"),
        ("upload_limit", "Upload"),
        ("download_limit", "Download"),
    ):
        pair = _values(record, kind)
        if pair is not None:
            before, after = pair
            figures.append((title, f"{before} → {after}" if before else after))
    if tags := _tags(record.torrents):
        figures.append(("Tags", tags))
    return tuple(figures)


NOTHING_THAT_DAY = "Nothing recorded that day"


def nothing_on(day: date) -> Fact:
    """The line a chosen day keeps with nothing to tell: it has no clock."""
    text = f"{NOTHING_THAT_DAY}."
    return Fact(0, day, "", Kind.CHANGE, text, key=f"nothing {day}")


def why_nothing(day: HistoryDay, view: int) -> str:
    if day.sent is None:
        return "qbit-ops was not recording, or nothing happened."
    return "Nothing of this kind." if view else "Nothing arrived or changed."


def shown_facts(facts: Sequence[Fact], view: int) -> tuple[Fact, ...]:
    """The facts of a view. In the first one, the arrivals of a day take
    one line."""
    if view:
        kinds = VIEWS[view].kinds
        return tuple(fact for fact in facts if fact.kind in kinds)
    arrivals: dict[date, list[Fact]] = {}
    for fact in facts:
        if fact.kind is Kind.ARRIVED:
            arrivals.setdefault(fact.day, []).append(fact)
    shown: list[Fact] = []
    for fact in facts:
        if fact.kind is not Kind.ARRIVED or len(arrivals[fact.day]) < 2:
            shown.append(fact)
        elif fact is arrivals[fact.day][0]:
            shown.append(_together(arrivals[fact.day]))
    return tuple(shown)


def _together(arrivals: Sequence[Fact]) -> Fact:
    """Several arrivals as one, at the time of the latest."""
    latest = arrivals[0]
    number = counted(len(arrivals))
    found = [one.torrent.size for one in arrivals if one.torrent]
    known = len(found) == len(arrivals) and all(size > 0 for size in found)
    size = amount(sum(found)) if known else ""
    figures = [("Torrents", number), *([("Size", size)] if size else [])]
    return replace(
        latest,
        text=f"{number} torrents arrived",
        value=size,
        phrase=", ".join(one.text for one in arrivals[:5]),
        figures=tuple(figures),
        target="Torrents" if found else "",
        line=next((one.line for one in arrivals if one.line), ""),
        key=f"arrived {latest.day}",
        torrent=None,
        # Said only when they all come from it.
        instance=(
            latest.instance
            if all(one.instance == latest.instance for one in arrivals)
            else ""
        ),
    )


# -- all together ------------------------------------------------------------


class InstanceHistory(NamedTuple):
    """What was read of one instance."""

    instance: str
    history: RecordedHistory
    journal: Sequence[JournalEntry]
    torrents: Iterable[TorrentSnapshot]


def told_by(one: InstanceHistory) -> tuple[object, ...]:
    """All that `facts_of` reads of `one`: while it is equal, so are the
    facts, but for what `detailed` writes."""
    state = one.history.state
    silences = None
    if state is not None:
        silences = (
            state.silence and state.silence.since,
            {
                host: (silence.since, state.saw_start(host))
                for host, silence in state.silent_trackers.items()
            },
        )
    torrents = [
        (torrent.hash, torrent.name, torrent.added_at, torrent.size)
        for torrent in one.torrents
    ]
    return one.instance, silences, torrents, one.journal, one.history.events


def days_together(
    reports: Sequence[HistoryReport], unread: int
) -> tuple[HistoryReport, bool]:
    """The years of several instances as one. `unread` counts those not read
    yet. The last value says one of them is left out of it."""
    days = [
        _day_together(same, unread)
        for same in zip(*(report.days for report in reports), strict=True)
    ]
    sent_of = [one.sent for one in reports if one.sent is not None]
    received_of = [one.received for one in reports if one.received is not None]
    report = replace(
        reports[0],
        days=tuple(days),
        sent=sum(sent_of) if sent_of else None,
        received=sum(received_of) if received_of else None,
        events=(),
    )
    return report, bool(unread) or len(sent_of) < len(reports)


def facts_together(
    readings: Sequence[InstanceHistory],
    reports: Sequence[HistoryReport],
    now: float,
) -> tuple[Fact, ...]:
    """The facts of several instances by date, each naming its own."""
    facts: list[Fact] = []
    for one, own in zip(readings, reports, strict=True):
        found = facts_of(own, one.history.state, one.journal, one.torrents, now)
        for fact in found:
            fact.instance = one.instance
            fact.key = f"{fact.key}\0{one.instance}"
            if fact.target == "Torrents" and fact.line:
                fact.line = together.key(one.instance, fact.line)
        facts += found
    facts.sort(key=lambda fact: fact.at, reverse=True)
    return tuple(facts)

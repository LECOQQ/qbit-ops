"""The history file of each instance, and the recorder that fills it.

One file per instance under `$XDG_STATE_HOME/qbit-ops/history/`, named
after a digest of its address: no credential, no announce URL and no
address of a peer is ever written to it.

`HistoryRecorder` only keeps the latest reading and writes it from time
to time: qBittorrent's counters are cumulative, so the readings in
between add nothing. The files hold the counters the next amount starts
from, which is why two recorders cannot count the same amount twice.

A write adds one line to the `.journal` beside the file: what that
reading changed. The file itself is written whole by the first write of
a recorder, the first of a day, and once the journal is full. Each line
carries the mark of the file it follows, so a journal left by an older
file is never counted again, and a line cut off is skipped.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, tzinfo
from enum import StrEnum
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from qbit_core.features.history import (
    Bucket,
    Counter,
    HistoryEvent,
    Label,
    LibraryReading,
    RecordedHistory,
    RecorderState,
    Silence,
    Step,
    TorrentReading,
    Transfer,
    add_amount,
    advance,
    kept_host,
    local_day,
    record,
)
from qbit_core.shared.private_file import write_private_text
from qbit_ops.config import address_spellings, xdg_base_directory
from qbit_ops.tui_preferences import (
    MAX_HISTORY_MEGABYTES,
    load_tui_preferences,
    misread_history_choices,
)

__all__ = [
    "DEFAULT_KEEP_HISTORY",
    "DEFAULT_MAX_MEGABYTES",
    "FORMAT_VERSION",
    "KEEP_HISTORY_DAYS",
    "HistoryFileError",
    "HistoryRecorder",
    "HistoryWrite",
    "PendingReading",
    "chosen_keep_history",
    "history_path",
    "load_history",
    "record_once",
    "recorder_for",
]

FORMAT_VERSION = 1
DEFAULT_KEEP_HISTORY = "1year"
DEFAULT_MAX_MEGABYTES = 20
#: How many days each "Keep History" choice keeps; `off` records nothing.
KEEP_HISTORY_DAYS = {"off": 0, "3months": 92, "1year": 366, "3years": 1096}
#: Days that keep their own per-torrent amounts before folding by month.
DETAIL_DAYS = 31
WRITE_EVERY = timedelta(seconds=60)
#: A file ahead of the clock by more than this was written by a wrong one.
CLOCK_TOLERANCE_SECONDS = 86400
#: What the journal may hold before the file is written whole again; a
#: fifth of the size limit when that is less.
JOURNAL_BYTES = 4_000_000
#: How often, and how many times, a lone reading asks for a file in use.
LOCK_WAIT_SECONDS = 0.25
LOCK_WAITS = 20
#: What a file or a journal line of another shape raises.
_MALFORMED = (
    AttributeError,
    IndexError,
    KeyError,
    OverflowError,
    RecursionError,
    TypeError,
    ValueError,
)


class HistoryWrite(StrEnum):
    """What became of one write."""

    WRITTEN = "written"
    #: Another qbit-ops is writing: a later reading will carry the amount.
    BUSY = "busy"
    #: A newer reading is already in the file.
    STALE = "stale"
    #: The damaged file was set aside and a new one started.
    RESTARTED = "restarted"
    UNREADABLE = "unreadable"
    NEWER = "newer"
    UNWRITABLE = "unwritable"


class HistoryFileError(Exception):
    """The file exists but cannot be used as history.

    `reason` is `damaged`, `newer` or `unreadable`.
    """

    def __init__(self, reason: str, path: Path) -> None:
        super().__init__(f"{reason}: {path}")
        self.reason = reason
        self.path = path


def history_path(host: str) -> Path:
    """The file of the instance at `host`, however its address is written.

    The name is a digest of the address without its userinfo: it names no
    credential, and stays when the instance is given a name. A file that an
    earlier version named after another spelling stays in use.
    """
    written = _path_named_after(host)
    paths = [_path_named_after(each) for each in address_spellings(host)]
    return next(
        (path for path in (written, *paths) if _is_kept(path)),
        paths[0] if paths else written,
    )


def _is_kept(path: Path) -> bool:
    # `os.path.exists`: a directory closed to us raises nothing here.
    return any(map(os.path.exists, (path, path.with_suffix(".visit"))))


def _path_named_after(host: str) -> Path:
    text = host.strip()
    parts = urlsplit(text if "://" in text else f"http://{text}")
    address = parts.netloc.rpartition("@")[2].lower()
    identity = f"{parts.scheme}://{address}{parts.path.rstrip('/')}"
    digest = hashlib.sha256(identity.encode("utf-8", "replace")).hexdigest()
    root = xdg_base_directory("XDG_STATE_HOME", ".local/state")
    return root / "qbit-ops" / "history" / f"{digest[:16]}.json"


def load_history(path: Path) -> RecordedHistory:
    """Read `path` and its journal; an empty history when there is no file.

    Raises `HistoryFileError` for a file this version must not rewrite as
    it is.
    """
    return _load(path)[0]


def _load(path: Path) -> tuple[RecordedHistory, str | None]:
    """The history, and the mark the lines of its journal carry."""
    # The journal first: were the file rewritten in between, its new mark
    # sets these lines aside, and it holds what they said.
    try:
        journal = _journal(path).read_bytes()
    except FileNotFoundError:
        journal = b""
    except OSError:
        raise HistoryFileError("unreadable", path) from None
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return RecordedHistory(), None
    except UnicodeDecodeError:
        raise HistoryFileError("damaged", path) from None
    except OSError:
        raise HistoryFileError("unreadable", path) from None
    try:
        found = json.loads(text)
        version = found["version"]
        if type(version) is not int or version < 1:
            raise HistoryFileError("damaged", path)
        if version > FORMAT_VERSION:
            raise HistoryFileError("newer", path)
        history = _decode(found)
        mark = found.get("journal")
        if mark is not None:
            _replay(history, journal, _text(mark))
    except _MALFORMED:
        raise HistoryFileError("damaged", path) from None
    return history, mark


def _journal(path: Path) -> Path:
    return path.with_suffix(".journal")


def _replay(history: RecordedHistory, journal: bytes, mark: str) -> None:
    """Add to `history` what the lines of the journal marked `mark` say.

    A line that cannot be read, one cut off above all, loses only what it
    said: the next write counted from the files without it.
    """
    state = history.state
    counters = {} if state is None else dict(state.counters)
    for line in journal.split(b"\n"):
        try:
            found = json.loads(line)
            if found["of"] != mark:
                continue
            gone = _texts(found["gone"])
            step = _decode_step(found)
        except _MALFORMED:
            continue
        record(history, step)
        state = step.state
        counters.update(state.counters)
        for key in gone:
            counters.pop(key, None)
    if state is not None:
        history.state = replace(state, counters=counters)


def chosen_keep_history() -> str:
    return load_tui_preferences().keep_history or DEFAULT_KEEP_HISTORY


class Visit(NamedTuple):
    """Up to when each source was read the last time the history was looked
    at, `None` for one never read: a fact dated later was not shown.

    `arrived` is the last reading that counted the library, `events` the
    last reading of any kind, `changes` the reading of the journal.
    """

    arrived: int | None = None
    events: int | None = None
    changes: int | None = None


#: What starts the fourth word of a visit file: the last backup.
_BACKUP = b"backup="


def _read_marks(host: str) -> tuple[Visit, int | None] | None:
    """The visit and the last backup kept for `host`, `None` when the file
    is not there or not readable."""
    try:
        with history_path(host).with_suffix(".visit").open("rb") as kept:
            words = kept.read(96).split()
        backup = None
        if len(words) == 4 and words[3].startswith(_BACKUP):
            backup = int(words.pop().removeprefix(_BACKUP))
        arrived, events, changes = (
            None if word == b"-" else int(word) for word in words
        )
    except (OSError, ValueError):
        return None
    visit = Visit(arrived, events, changes)
    if not all(
        at is None or 0 <= at <= 32_503_680_000 for at in (*visit, backup)
    ):
        return None
    return visit, backup


def _keep_marks(host: str, visit: Visit, backup: int | None) -> None:
    path = history_path(host).with_suffix(".visit")
    words = " ".join("-" if at is None else str(at) for at in visit)
    if backup is not None:
        words = f"{words} {_BACKUP.decode()}{backup}"
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_private_text(path, f"{words}\n", temp_prefix=".visit-")
    except OSError:
        return


def read_visit(host: str) -> Visit | None:
    """The last visit of the history of `host`, `None` when not known."""
    marks = _read_marks(host)
    if marks is None:
        return None
    visit, backup = marks
    # A file that only holds a backup says of no visit.
    return None if backup is not None and visit == Visit() else visit


def note_visit(host: str, visit: Visit) -> None:
    """Keep what was last looked at in the history of `host`, unless no
    history is kept. A place that cannot be written costs the mark alone."""
    if chosen_keep_history() == "off":
        return
    marks = _read_marks(host)
    _keep_marks(host, visit, None if marks is None else marks[1])


def read_backup(host: str) -> int | None:
    """When `host` was last backed up, `None` when not known or when no
    history is kept."""
    if chosen_keep_history() == "off":
        return None
    marks = _read_marks(host)
    return None if marks is None else marks[1]


def note_backup(host: str, at: int) -> None:
    """Keep that `host` was backed up `at`, beside its history and past
    what the history keeps, unless no history is kept."""
    if chosen_keep_history() == "off":
        return
    marks = _read_marks(host)
    _keep_marks(host, Visit() if marks is None else marks[0], at)


def recorder_for(host: str) -> HistoryRecorder:
    """The recorder of the instance at `host`, with the settings chosen.

    A setting that is not understood must not cost what was recorded: it
    drops nothing by age, or by size short of the largest limit.
    """
    preferences = load_tui_preferences()
    misread = misread_history_choices()
    keep = preferences.keep_history or DEFAULT_KEEP_HISTORY
    megabytes = preferences.history_max_megabytes or DEFAULT_MAX_MEGABYTES
    if "history_max_megabytes" in misread:
        megabytes = MAX_HISTORY_MEGABYTES
    return HistoryRecorder(
        history_path(host),
        keep=None if "keep_history" in misread else keep,
        max_bytes=megabytes * 1_000_000,
    )


def record_once(host: str, reading: LibraryReading) -> HistoryWrite | None:
    """Add this one reading to the history of the instance at `host`, once
    another qbit-ops writing it is done. `None` when no history is kept."""
    recorder = recorder_for(host)
    recorder.resume()
    recorder.observe(reading)
    for _ in range(LOCK_WAITS):
        if recorder.outcome is not HistoryWrite.BUSY:
            break
        time.sleep(LOCK_WAIT_SECONDS)
        recorder.close()
    return recorder.outcome


@dataclass(frozen=True)
class PendingReading:
    """A `LibraryReading` the recorder builds only when it writes it.

    The other fields are what decides when that is, and say the same as
    those of the reading; `answered` is `False` when its `torrents` are
    `None`. What `build` reads must not change until then.
    """

    at: datetime
    build: Callable[[], LibraryReading] = field(repr=False)
    answered: bool = True
    tracker_answers: Mapping[str, bool] = field(default_factory=dict)
    unregistered: frozenset[str] | None = None


class _Tried(NamedTuple):
    """What the last write tried was about, without its torrents."""

    at: datetime
    answered: bool
    tracker_answers: Mapping[str, bool]
    unregistered: frozenset[str] | None
    written: bool


class HistoryRecorder:
    """Fill the history file from the readings it is shown.

    `observe` reads nothing and calls no API. It writes the file at most
    once a minute, and at once when a tracker or the instance changes
    state or a day ends; a write that failed waits the minute. `close`
    writes what is still pending. `keep=None` drops nothing by age.
    """

    def __init__(
        self,
        path: Path,
        *,
        keep: str | None = "1year",
        max_bytes: int = DEFAULT_MAX_MEGABYTES * 1_000_000,
        zone: tzinfo | None = None,
    ) -> None:
        self.path = path
        self.keep_days = None if keep is None else KEEP_HISTORY_DAYS[keep]
        self.max_bytes = max_bytes
        self.zone = zone
        #: The outcome of the last write, for the caller to report.
        self.outcome: HistoryWrite | None = None
        #: The history as the last write that read the file left it.
        self.history: RecordedHistory | None = None
        #: The latest reading, until it is written.
        self._held: PendingReading | None = None
        self._tried: _Tried | None = None
        #: What the last write left, so the next need not read it again.
        self._kept: _Kept | None = None
        #: The day this recorder last wrote the file whole.
        self._whole_on: date | None = None

    def resume(self) -> None:
        """Go on from the last recorder: the file, only ever written whole,
        dates from the day it was. The next write then adds to the journal
        when that is today, as it would had this recorder lasted."""
        try:
            written = self.path.stat().st_mtime
        except OSError:
            return
        self._whole_on = local_day(written, self.zone)

    def observe(self, reading: LibraryReading | PendingReading) -> None:
        if self.keep_days == 0:
            return
        if isinstance(reading, LibraryReading):
            reading = _already_built(reading)
        previous, self._held = self._held, reading
        if previous is not None and self._day(previous) != self._day(reading):
            self._write(previous)
        if self._is_due(reading):
            self._write(reading)

    def close(self) -> None:
        if self._held is not None:
            self._write(self._held)

    def _day(self, reading: PendingReading) -> date:
        return local_day(reading.at.timestamp(), self.zone)

    def _is_due(self, reading: PendingReading) -> bool:
        tried = self._tried
        if tried is None:
            return True
        # A clock put back must not wait for the time it once showed.
        if not timedelta() <= reading.at - tried.at < WRITE_EVERY:
            return True
        # A write that failed is tried again no sooner for a change.
        return tried.written and (
            reading.answered != tried.answered
            or reading.tracker_answers != tried.tracker_answers
            or (
                reading.unregistered is not None
                and reading.unregistered != tried.unregistered
            )
        )

    def _write(self, reading: PendingReading) -> None:
        built = reading.build()
        # Not `reading` itself: it holds the whole listing it is built from.
        tried = self._tried = _Tried(
            reading.at,
            reading.answered,
            reading.tracker_answers,
            reading.unregistered,
            written=False,
        )
        self.outcome, history = self._apply(built)
        if history is not None:
            self.history = history
        if self.outcome in (HistoryWrite.WRITTEN, HistoryWrite.RESTARTED):
            self._tried = tried._replace(written=True)
            if self._held is reading:
                self._held = None

    def _apply(
        self, reading: LibraryReading
    ) -> tuple[HistoryWrite, RecordedHistory | None]:
        """Add `reading` to the files, one writer at a time.

        Returns what became of it and what they hold, when they were read.
        """
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with _locked(self.path.with_suffix(".lock")) as held:
                if not held:
                    return HistoryWrite.BUSY, None
                return self._add(reading)
        except OSError:
            return HistoryWrite.UNWRITABLE, None

    def _add(
        self, reading: LibraryReading
    ) -> tuple[HistoryWrite, RecordedHistory | None]:
        """What `_apply` does, the lock held."""
        outcome = HistoryWrite.WRITTEN
        kept = self._kept
        if kept is not None and kept.files != _files(self.path):
            # Another writer's: read it again.
            kept = None
        try:
            if kept is None:
                history, mark = _load(self.path)
            else:
                history, mark = kept.history, kept.mark
        except HistoryFileError as error:
            if error.reason == "newer":
                return HistoryWrite.NEWER, None
            if error.reason != "damaged":
                return HistoryWrite.UNREADABLE, None
            _set_aside(self.path)
            history, mark = RecordedHistory(), None
            outcome = HistoryWrite.RESTARTED
        state = history.state
        at = int(reading.at.timestamp())
        # The file dates to the second. Unchanged since this recorder wrote
        # it, a reading of that second is a later one, not another's.
        if state is not None and (
            at < state.seen_at or (at == state.seen_at and kept is None)
        ):
            if state.seen_at - at <= CLOCK_TOLERANCE_SECONDS:
                return HistoryWrite.STALE, history
            state = None
        step = advance(state, reading, zone=self.zone)
        today = local_day(at, self.zone)
        allowance = min(JOURNAL_BYTES, self.max_bytes // 5)
        if mark is not None and state is not None and self._whole_on == today:
            line = _line(mark, state, step)
            if _size(_journal(self.path)) + len(line) <= allowance:
                history = _fork(history, step)
                record(history, step)
                _append(_journal(self.path), line)
                self._kept = _Kept(history, mark, _files(self.path))
                return outcome, history
        if kept is not None:
            # What is kept has been shown: change a fresh read instead.
            try:
                history = load_history(self.path)
            except HistoryFileError:
                # Again without what is kept: the read above says why.
                self._kept = None
                return self._add(reading)
        record(history, step)
        self._write_whole(history, today, self.max_bytes - allowance)
        return outcome, history

    def _write_whole(
        self, history: RecordedHistory, today: date, limit: int
    ) -> None:
        """Replace the file with `history`, and start its journal again."""
        if self.keep_days is not None:
            first = today - timedelta(days=self.keep_days - 1)
            _forget(history, first, self.zone)
        _fold(history, today - timedelta(days=DETAIL_DAYS - 1))
        # A write cut off by a quit leaves its temporary file: the lock
        # says no writer of this instance owns one now.
        temp_prefix = f".history-{self.path.stem}-"
        for left in self.path.parent.glob(f"{temp_prefix}*.tmp"):
            left.unlink(missing_ok=True)
        mark = secrets.token_hex(8)
        write_private_text(
            self.path,
            _bounded(history, limit, mark),
            temp_prefix=temp_prefix,
        )
        # Its lines carry the mark just replaced: a cut here counts nothing
        # twice.
        _journal(self.path).unlink(missing_ok=True)
        self._whole_on = today
        self._kept = _Kept(history, mark, _files(self.path))


def _already_built(reading: LibraryReading) -> PendingReading:
    return PendingReading(
        at=reading.at,
        build=lambda: reading,
        answered=reading.torrents is not None,
        tracker_answers=reading.tracker_answers,
        unregistered=reading.unregistered,
    )


@dataclass(frozen=True)
class _Kept:
    """The history the files hold, while `files` says they have not changed."""

    history: RecordedHistory
    mark: str
    files: tuple[tuple[int, int, int] | None, ...]


def _files(path: Path) -> tuple[tuple[int, int, int] | None, ...]:
    """What tells the file and its journal apart from others."""
    found: list[tuple[int, int, int] | None] = []
    for one in (path, _journal(path)):
        try:
            stat = one.stat()
        except FileNotFoundError:
            found.append(None)
        else:
            found.append((stat.st_ino, stat.st_size, stat.st_mtime_ns))
    return tuple(found)


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def _append(path: Path, line: bytes) -> None:
    """Add `line` to the journal, readable by its owner only."""
    flags = os.O_RDWR | os.O_APPEND | os.O_CREAT
    # No translation of line ends on Windows, and no link followed.
    flags |= getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        size = os.fstat(descriptor).st_size
        if size:
            os.lseek(descriptor, size - 1, os.SEEK_SET)
            # After a line cut off, start on a new one.
            if os.read(descriptor, 1) != b"\n":
                line = b"\n" + line
        rest = memoryview(line)
        while rest:
            rest = rest[os.write(descriptor, rest) :]
    finally:
        os.close(descriptor)


def _fork(history: RecordedHistory, step: Step) -> RecordedHistory:
    """A copy `record` can add `step` to without changing `history`."""
    forked = replace(
        history,
        days=dict(history.days),
        away=dict(history.away),
        names=dict(history.names),
        labels=dict(history.labels),
        events=list(history.events),
    )
    if step.day is not None:
        if step.day in forked.days:
            forked.days[step.day] = _copied(forked.days[step.day])
    elif step.since is not None and step.until is not None:
        span = (step.since, step.until)
        if span in forked.away:
            forked.away[span] = _copied(forked.away[span])
    return forked


def _copied(bucket: Bucket) -> Bucket:
    return Bucket(
        sent=bucket.sent,
        received=bucket.received,
        groups={key: list(amount) for key, amount in bucket.groups.items()},
        torrents={key: list(amount) for key, amount in bucket.torrents.items()},
    )


def _line(mark: str, before: RecorderState, step: Step) -> bytes:
    """One journal line: what `step` changed in `before`."""
    counters = step.state.counters
    old = before.counters
    changed = {
        key: counter
        for key, counter in counters.items()
        if old.get(key) != counter
    }
    measured = None
    if step.measured and step.since is not None and step.until is not None:
        day = None if step.day is None else step.day.isoformat()
        measured = [day, step.since.isoformat(), step.until.isoformat()]
    line = json.dumps(
        {
            "of": mark,
            "state": _state_shape(replace(step.state, counters=changed)),
            "gone": [key for key in old if key not in counters],
            "measured": measured,
            "transfers": [
                [
                    moved.torrent.hash,
                    moved.torrent.name,
                    moved.torrent.trackers,
                    moved.torrent.category,
                    moved.torrent.tags,
                    moved.sent,
                    moved.received,
                ]
                for moved in step.transfers
            ],
        }
        | _events_shape(step.events),
        separators=(",", ":"),
    )
    return f"{line}\n".encode("ascii")


def _decode_step(found: Any) -> Step:
    """Rebuild what `_line` wrote; any other shape raises."""
    measured = found["measured"]
    day = since = until = None
    if measured is not None:
        day_text, since_text, until_text = measured
        day = None if day_text is None else date.fromisoformat(day_text)
        since = date.fromisoformat(since_text)
        until = date.fromisoformat(until_text)
    transfers = []
    for key, name, trackers, category, tags, sent, received in found[
        "transfers"
    ]:
        torrent = TorrentReading(
            hash=_text(key),
            name=_text(name),
            uploaded=None,
            downloaded=None,
            added_at=None,
            trackers=_texts(trackers),
            category=_text(category),
            tags=_texts(tags),
        )
        transfers.append(Transfer(torrent, _number(sent), _number(received)))
    return Step(
        state=_decode_state(found["state"]),
        measured=measured is not None,
        day=day,
        since=since,
        until=until,
        transfers=tuple(transfers),
        events=tuple(_events(found)),
    )


def _set_aside(path: Path) -> None:
    """Move a damaged file and its journal to a free name, else the last
    one: the oldest are kept and recording goes on.
    """
    names = [path.with_suffix(f".damaged{n}") for n in ("", "-2", "-3")]
    aside = next((name for name in names if not name.exists()), names[-1])
    os.replace(path, aside)
    lines = aside.with_name(f"{aside.name}.journal")
    try:
        os.replace(_journal(path), lines)
    except FileNotFoundError:
        lines.unlink(missing_ok=True)


@contextmanager
def _locked(path: Path) -> Iterator[bool]:
    """Yield whether this process now holds the lock; never waits."""
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        yield _try_lock(descriptor)
    finally:
        os.close(descriptor)


def _try_lock(descriptor: int) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(  # pyright: ignore[reportAttributeAccessIssue]
                descriptor,
                msvcrt.LK_NBLCK,  # pyright: ignore[reportAttributeAccessIssue]
                1,
            )
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _forget(history: RecordedHistory, first: date, zone: tzinfo | None) -> None:
    """Drop everything older than the days kept."""
    history.days = {
        day: bucket for day, bucket in history.days.items() if day >= first
    }
    history.away = {
        span: bucket
        for span, bucket in history.away.items()
        if span[1] >= first
    }
    # A month holding a day that is gone goes too: it cannot be cut.
    month = f"{first:%Y-%m}"
    history.months = {
        key: amounts
        for key, amounts in history.months.items()
        if key > month or (key == month and first.day == 1)
    }
    start = datetime(first.year, first.month, first.day, tzinfo=zone)
    oldest = start.timestamp()
    history.events = [event for event in history.events if event.at >= oldest]


def _fold(history: RecordedHistory, first: date) -> None:
    """Keep per-torrent amounts by day from `first` on, by month before.

    A stretch with nothing read keeps its own dates and totals, which a
    report from a later day needs; its per-torrent amounts move to the
    month it started in.
    """
    old = [(day, b) for day, b in history.days.items() if day < first]
    old += [
        (since, b)
        for (since, until), b in history.away.items()
        if until < first
    ]
    for day, bucket in old:
        if bucket.torrents:
            month = history.months.setdefault(f"{day:%Y-%m}", {})
            for torrent_hash, (sent, received) in bucket.torrents.items():
                add_amount(month, torrent_hash, sent, received)
            bucket.torrents = {}


def _bounded(history: RecordedHistory, max_bytes: int, mark: str) -> str:
    """Serialize `history`, letting the oldest detail go until it fits.

    Daily totals go last. The counters the next amount starts from are
    never let go, so a limit smaller than them is exceeded.
    """
    text = _encode(history, mark)
    steps = [_fold_all, _drop_months, _drop_torrents, _drop_groups]
    steps += [_drop_events, _drop_days]
    step = 0
    while len(text) > max_bytes and step < len(steps):
        if not steps[step](history):
            step += 1
            continue
        text = _encode(history, mark)
    return text


def _older_half(keys: list[Any]) -> list[Any]:
    """The oldest half of `keys`, the newest one never included."""
    ordered = sorted(keys)
    return ordered[: len(ordered) // 2]


def _fold_all(history: RecordedHistory) -> bool:
    days = [day for day, bucket in history.days.items() if bucket.torrents]
    if len(days) <= 1:
        return False
    _fold(history, max(days))
    return True


def _drop_months(history: RecordedHistory) -> bool:
    ordered = sorted(history.months)
    for key in ordered[: (len(ordered) + 1) // 2]:
        del history.months[key]
    return bool(ordered)


def _drop_torrents(history: RecordedHistory) -> bool:
    detailed = [
        bucket
        for bucket in (*history.away.values(), *history.days.values())
        if bucket.torrents
    ]
    for bucket in detailed:
        bucket.torrents = {}
    return bool(detailed)


def _drop_groups(history: RecordedHistory) -> bool:
    old = _older_half([d for d, b in history.days.items() if b.groups])
    for day in old:
        history.days[day].groups = {}
    spans = _older_half([s for s, b in history.away.items() if b.groups])
    for span in spans:
        history.away[span].groups = {}
    return bool(old or spans)


def _drop_events(history: RecordedHistory) -> bool:
    count = (len(history.events) + 1) // 2
    del history.events[:count]
    return bool(count)


def _drop_days(history: RecordedHistory) -> bool:
    # By the day each ends on, a stretch after the day it ends with: no
    # day kept then loses a stretch that makes it partial.
    ends: list[tuple[date, int, Any]] = [(day, 0, day) for day in history.days]
    ends += [(span[1], 1, span) for span in history.away]
    old = _older_half(ends)
    for _, away, key in old:
        del (history.away if away else history.days)[key]
    return bool(old)


def _encode(history: RecordedHistory, mark: str | None = None) -> str:
    labels: dict[Label, int] = {}

    def bucket_of(bucket: Bucket) -> list[Any]:
        groups = [
            [labels.setdefault(label, len(labels)), *amount]
            for label, amount in bucket.groups.items()
        ]
        return [bucket.sent, bucket.received, groups, bucket.torrents]

    days = {day.isoformat(): bucket_of(b) for day, b in history.days.items()}
    away = [
        [since.isoformat(), until.isoformat(), *bucket_of(bucket)]
        for (since, until), bucket in history.away.items()
    ]
    named: set[str] = set()
    for bucket in (*history.days.values(), *history.away.values()):
        named.update(bucket.torrents)
    for amounts in history.months.values():
        named.update(amounts)
    carried = {
        key: labels.setdefault(label, len(labels))
        for key, label in history.labels.items()
        if key in named
    }
    names = {key: name for key, name in history.names.items() if key in named}
    state = history.state
    return json.dumps(
        {
            "version": FORMAT_VERSION,
            "days": days,
            "away": away,
            "months": history.months,
            "labels": list(labels),
            "names": names,
            "state": None if state is None else _state_shape(state, names),
        }
        | _events_shape(history.events)
        | ({"first": history.first.isoformat()} if history.first else {})
        | ({"carried": carried} if carried else {})
        | ({} if mark is None else {"journal": mark}),
        separators=(",", ":"),
    )


def _state_shape(
    state: RecorderState, names: Mapping[str, str] | None = None
) -> dict[str, Any]:
    """`names` are those written beside the state, not repeated in it."""
    written = names or {}
    titles = {
        key: c.name
        for key, c in state.counters.items()
        if c.name != written.get(key, "")
    }
    # The hosts of the silences no event told, "" for the instance.
    silences = {**state.silent_trackers, "": state.silence}
    untold = [key for key, one in silences.items() if one and not one.told]
    return {
        "seen_at": state.seen_at,
        "counted_at": state.counted_at,
        "counters": {
            key: [c.uploaded, c.downloaded, c.added_at, c.trackers]
            for key, c in state.counters.items()
        },
        "silent_trackers": {
            key: _silence_shape(value)
            for key, value in state.silent_trackers.items()
        },
        "unregistered": sorted(state.unregistered or ()),
        "silence": state.silence and _silence_shape(state.silence),
        "newest_added": state.newest_added,
    } | (
        # What an earlier version does not know stays beside what it reads.
        ({"titles": titles} if titles else {})
        | ({"answered": dict(state.answered)} if state.answered else {})
        | ({"untold": untold} if untold else {})
        | ({"registered_unread": True} if state.unregistered is None else {})
    )


def _silence_shape(silence: Silence) -> list[Any]:
    return [silence.since, silence.last, silence.watched]


def _decode(found: Any) -> RecordedHistory:
    """Rebuild what `_encode` wrote; any other shape raises."""
    labels: list[Label] = [
        (_texts(trackers), _text(category), _texts(tags))
        for trackers, category, tags in found["labels"]
    ]

    def bucket_of(sent: Any, received: Any, groups: Any, torrents: Any):
        return Bucket(
            sent=_number(sent),
            received=_number(received),
            groups={
                labels[_number(index)]: [_number(up), _number(down)]
                for index, up, down in groups
            },
            torrents=_amounts(torrents),
        )

    names = {key: _text(name) for key, name in found["names"].items()}
    saved = found["state"]
    state = None if saved is None else _decode_state(saved, names)
    days = {
        date.fromisoformat(day): bucket_of(*values)
        for day, values in found["days"].items()
    }
    away = {
        (
            date.fromisoformat(since),
            date.fromisoformat(until),
        ): bucket_of(*values)
        for since, until, *values in found["away"]
    }
    first = found.get("first")
    return RecordedHistory(
        state=state,
        days=days,
        away=away,
        months={
            _month(key): _amounts(amounts)
            for key, amounts in found["months"].items()
        },
        names=names,
        labels={
            key: labels[_number(index)]
            for key, index in found.get("carried", {}).items()
        },
        events=_events(found),
        # An earlier version did not write it: the oldest day it kept.
        first=(
            min([*days, *(since for since, _ in away)], default=None)
            if first is None
            else date.fromisoformat(first)
        ),
    )


def _decode_state(
    saved: Any, names: Mapping[str, str] | None = None
) -> RecorderState:
    written = names or {}
    titles = saved.get("titles", {})
    untold = _texts(saved.get("untold", []))
    unregistered = frozenset(_texts(saved["unregistered"]))
    return RecorderState(
        seen_at=_moment(saved["seen_at"]),
        counted_at=(
            None
            if saved["counted_at"] is None
            else _moment(saved["counted_at"])
        ),
        counters={
            key: Counter(
                _optional(up),
                _optional(down),
                _optional(added),
                _texts(trackers),
                _text(titles.get(key, written.get(key, ""))),
            )
            for key, (up, down, added, trackers) in saved["counters"].items()
        },
        silent_trackers={
            key: _silence(value, told=key not in untold)
            for key, value in saved["silent_trackers"].items()
        },
        unregistered=(
            None if saved.get("registered_unread") is True else unregistered
        ),
        silence=(
            None
            if saved["silence"] is None
            else _silence(saved["silence"], told="" not in untold)
        ),
        newest_added=_optional(saved["newest_added"]),
        answered={
            key: _moment(value)
            for key, value in saved.get("answered", {}).items()
        },
    )


def _events_shape(events: Sequence[HistoryEvent]) -> dict[str, Any]:
    """The events as written: six values each, and what a later version
    added beside them, which an earlier one leaves alone.
    """
    gone = [
        [index, event.host, event.size]
        for index, event in enumerate(events)
        if event.host or event.size is not None
    ]
    return {
        "events": [
            [
                event.at,
                event.kind,
                event.subject,
                event.torrents,
                event.seconds,
                event.observed,
            ]
            for event in events
        ]
    } | ({"gone_from": gone} if gone else {})


def _events(found: Any) -> list[HistoryEvent]:
    events = [_event(*event) for event in found["events"]]
    for index, host, size in found.get("gone_from", []):
        if _number(index) < 0:
            raise ValueError("not an event")
        size = _optional(size)
        if size is not None and size < 0:
            raise ValueError("not a size")
        events[index] = replace(
            events[index], host=kept_host(_text(host)), size=size
        )
    return events


def _event(
    at: Any,
    kind: Any,
    subject: Any,
    torrents: Any,
    seconds: Any,
    observed: Any,
) -> HistoryEvent:
    return HistoryEvent(
        at=_moment(at),
        kind=_text(kind),
        subject=_text(subject),
        torrents=_number(torrents),
        seconds=_optional(seconds),
        observed=observed is True,
    )


def _silence(found: Any, *, told: bool) -> Silence:
    since, last, watched = found
    return Silence(_moment(since), _moment(last), watched is True, told)


def _amounts(found: Any) -> dict[str, list[int]]:
    return {
        key: [_number(sent), _number(received)]
        for key, (sent, received) in found.items()
    }


def _number(value: Any) -> int:
    if type(value) is not int or not -(2**62) < value < 2**62:
        raise ValueError("not a number")
    return value


def _optional(value: Any) -> int | None:
    return None if value is None else _number(value)


def _moment(value: Any) -> int:
    """A time a calendar can name: up to the year 3000."""
    if not 0 <= _number(value) <= 32_503_680_000:
        raise ValueError("not a time")
    return value


def _month(value: Any) -> str:
    text = _text(value)
    date.fromisoformat(f"{text}-01")
    return text


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("not a text")
    return value


def _texts(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ValueError("not a list")
    return tuple(_text(item) for item in value)

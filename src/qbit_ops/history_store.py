"""The history file of each instance, and the recorder that fills it.

One file per instance under `$XDG_STATE_HOME/qbit-ops/history/`, named
after a digest of its address: no credential, no announce URL and no
address of a peer is ever written to it.

`HistoryRecorder` only keeps the latest reading and writes it from time
to time: qBittorrent's counters are cumulative, so the readings in
between add nothing. The file holds the counters the next amount starts
from, which is why two recorders cannot count the same amount twice.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import astuple
from datetime import date, datetime, timedelta, tzinfo
from enum import StrEnum
from pathlib import Path
from typing import Any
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
    add_amount,
    advance,
    local_day,
    record,
)
from qbit_core.shared.private_file import write_private_text
from qbit_ops.config import xdg_base_directory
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
    "chosen_keep_history",
    "history_path",
    "load_history",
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
    """The file of the instance at `host`.

    The name is a digest of the address without its userinfo: it names no
    credential, and stays when the instance is given a name.
    """
    text = host.strip()
    parts = urlsplit(text if "://" in text else f"http://{text}")
    address = parts.netloc.rpartition("@")[2].lower()
    identity = f"{parts.scheme}://{address}{parts.path.rstrip('/')}"
    digest = hashlib.sha256(identity.encode("utf-8", "replace")).hexdigest()
    root = xdg_base_directory("XDG_STATE_HOME", ".local/state")
    return root / "qbit-ops" / "history" / f"{digest[:16]}.json"


def load_history(path: Path) -> RecordedHistory:
    """Read `path`; an empty history when there is no file.

    Raises `HistoryFileError` for a file this version must not rewrite as
    it is.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return RecordedHistory()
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
        return _decode(found)
    except (
        AttributeError,
        IndexError,
        KeyError,
        OverflowError,
        RecursionError,
        TypeError,
        ValueError,
    ):
        raise HistoryFileError("damaged", path) from None


def chosen_keep_history() -> str:
    return load_tui_preferences().keep_history or DEFAULT_KEEP_HISTORY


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
        self._latest: LibraryReading | None = None
        self._written: LibraryReading | None = None
        self._tried: LibraryReading | None = None

    def observe(self, reading: LibraryReading) -> None:
        if self.keep_days == 0:
            return
        previous = self._latest
        self._latest = reading
        if (
            previous is not None
            and previous is not self._written
            and self._day(previous) != self._day(reading)
        ):
            self._write(previous)
        if self._is_due(reading):
            self._write(reading)

    def close(self) -> None:
        latest = self._latest
        if latest is not None and latest is not self._written:
            self._write(latest)

    def _day(self, reading: LibraryReading) -> date:
        return local_day(reading.at.timestamp(), self.zone)

    def _is_due(self, reading: LibraryReading) -> bool:
        tried = self._tried
        if tried is None:
            return True
        # A clock put back must not wait for the time it once showed.
        if not timedelta() <= reading.at - tried.at < WRITE_EVERY:
            return True
        # A write that failed is tried again no sooner for a change.
        return tried is self._written and (
            (reading.torrents is None) != (tried.torrents is None)
            or reading.tracker_answers != tried.tracker_answers
            or (
                reading.unregistered is not None
                and reading.unregistered != tried.unregistered
            )
        )

    def _write(self, reading: LibraryReading) -> None:
        self._tried = reading
        self.outcome, history = _apply(
            self.path,
            reading,
            keep_days=self.keep_days,
            max_bytes=self.max_bytes,
            zone=self.zone,
        )
        if history is not None:
            self.history = history
        if self.outcome in (HistoryWrite.WRITTEN, HistoryWrite.RESTARTED):
            self._written = reading


def _apply(
    path: Path,
    reading: LibraryReading,
    *,
    keep_days: int | None,
    max_bytes: int,
    zone: tzinfo | None,
) -> tuple[HistoryWrite, RecordedHistory | None]:
    """Read the file, add `reading` and replace it, one writer at a time.

    Returns what became of it and what the file holds, when it was read.
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with _locked(path.with_suffix(".lock")) as held:
            if not held:
                return HistoryWrite.BUSY, None
            outcome = HistoryWrite.WRITTEN
            try:
                history = load_history(path)
            except HistoryFileError as error:
                if error.reason == "newer":
                    return HistoryWrite.NEWER, None
                if error.reason != "damaged":
                    return HistoryWrite.UNREADABLE, None
                os.replace(path, _aside(path))
                history = RecordedHistory()
                outcome = HistoryWrite.RESTARTED
            state = history.state
            at = int(reading.at.timestamp())
            if state is not None and at <= state.seen_at:
                if state.seen_at - at <= CLOCK_TOLERANCE_SECONDS:
                    return HistoryWrite.STALE, history
                state = None
            record(history, advance(state, reading, zone=zone))
            today = local_day(at, zone)
            if keep_days is not None:
                first = today - timedelta(days=keep_days - 1)
                _forget(history, first, zone)
            _fold(history, today - timedelta(days=DETAIL_DAYS - 1))
            # A write cut off by a quit leaves its temporary file: the
            # lock says no writer of this instance owns one now.
            temp_prefix = f".history-{path.stem}-"
            for left in path.parent.glob(f"{temp_prefix}*.tmp"):
                left.unlink(missing_ok=True)
            write_private_text(
                path,
                _bounded(history, max_bytes),
                temp_prefix=temp_prefix,
            )
            return outcome, history
    except OSError:
        return HistoryWrite.UNWRITABLE, None


def _aside(path: Path) -> Path:
    """Where a damaged file goes: a free name, else the last one, so the
    oldest are kept and recording goes on.
    """
    names = [path.with_suffix(f".damaged{n}") for n in ("", "-2", "-3")]
    return next((name for name in names if not name.exists()), names[-1])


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


def _bounded(history: RecordedHistory, max_bytes: int) -> str:
    """Serialize `history`, letting the oldest detail go until it fits.

    Daily totals go last. The counters the next amount starts from are
    never let go, so a limit smaller than them is exceeded.
    """
    text = _encode(history)
    steps = [_fold_all, _drop_months, _drop_torrents, _drop_groups]
    steps += [_drop_events, _drop_days]
    step = 0
    while len(text) > max_bytes and step < len(steps):
        if not steps[step](history):
            step += 1
            continue
        text = _encode(history)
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


def _encode(history: RecordedHistory) -> str:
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
    state = history.state
    return json.dumps(
        {
            "version": FORMAT_VERSION,
            "days": days,
            "away": away,
            "months": history.months,
            "labels": list(labels),
            "names": {
                key: name for key, name in history.names.items() if key in named
            },
            "events": [list(astuple(event)) for event in history.events],
            "state": (
                None
                if state is None
                else {
                    "seen_at": state.seen_at,
                    "counted_at": state.counted_at,
                    "counters": {
                        key: [c.uploaded, c.downloaded, c.added_at, c.trackers]
                        for key, c in state.counters.items()
                    },
                    "silent_trackers": {
                        key: astuple(value)
                        for key, value in state.silent_trackers.items()
                    },
                    "unregistered": sorted(state.unregistered),
                    "silence": state.silence and astuple(state.silence),
                    "newest_added": state.newest_added,
                }
            ),
        },
        separators=(",", ":"),
    )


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

    saved = found["state"]
    state = None
    if saved is not None:
        state = RecorderState(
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
                )
                for key, (up, down, added, trackers) in saved[
                    "counters"
                ].items()
            },
            silent_trackers={
                key: _silence(value)
                for key, value in saved["silent_trackers"].items()
            },
            unregistered=frozenset(_texts(saved["unregistered"])),
            silence=(
                None if saved["silence"] is None else _silence(saved["silence"])
            ),
            newest_added=_optional(saved["newest_added"]),
        )
    return RecordedHistory(
        state=state,
        days={
            date.fromisoformat(day): bucket_of(*values)
            for day, values in found["days"].items()
        },
        away={
            (
                date.fromisoformat(since),
                date.fromisoformat(until),
            ): bucket_of(*values)
            for since, until, *values in found["away"]
        },
        months={
            _month(key): _amounts(amounts)
            for key, amounts in found["months"].items()
        },
        names={key: _text(name) for key, name in found["names"].items()},
        events=[
            HistoryEvent(
                at=_moment(at),
                kind=_text(kind),
                subject=_text(subject),
                torrents=_number(torrents),
                seconds=_optional(seconds),
                observed=observed is True,
            )
            for at, kind, subject, torrents, seconds, observed in found[
                "events"
            ]
        ],
    )


def _silence(found: Any) -> Silence:
    since, last, watched = found
    return Silence(_moment(since), _moment(last), watched is True)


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

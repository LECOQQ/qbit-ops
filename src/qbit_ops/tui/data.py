"""What the canvas reads besides the library, each datum known or not.

Every figure comes from the function the command that shows it uses.
Nothing here touches a connection: `TuiController` hands in what may be
read.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any

from qbit_core.features.history import library_reading
from qbit_core.features.tracker_status import (
    TrackerStatusReport,
    collect_tracker_status,
)
from qbit_core.features.trackers import sanitize_tracker_text
from qbit_core.qbit.client import failure_text
from qbit_core.shared.selection import TorrentFilter
from qbit_ops.app_services import classify_recoverable_qbit_failure
from qbit_ops.changes_store import (
    JournalEntry,
    changes_directory,
    read_journal,
)
from qbit_ops.history_store import HistoryFileError

#: How often each datum is read while its instance is on screen. History
#: calls a tracker watched only when it hears of it every five minutes, and
#: a server that embeds no tracker list costs one call per torrent.
TRACKERS_SECONDS = 240.0
#: One call per save path, 32 at most.
FREE_SPACE_SECONDS = 300.0
#: No API call: the listing already read, and the journal on disk.
SPACE_SECONDS = 60.0
CHANGES_SECONDS = 60.0

_HISTORY_FAILURES = {
    "damaged": "The history file is damaged.",
    "newer": "The history file was written by a newer qbit-ops.",
    "unreadable": "The history file cannot be read.",
}


@dataclass(frozen=True)
class Reading[T]:
    """Not read yet (neither field), read, or unreadable and why.

    A read that fails after one that worked keeps the value: `failure`
    says it is no longer current.
    """

    value: T | None = None
    failure: str | None = None

    def failed(self, failure: str) -> Reading[T]:
        return replace(self, failure=failure)

    @property
    def current(self) -> T | None:
        """The value, unless the last read failed."""
        return None if self.failure is not None else self.value


def read_failure(error: Exception) -> str:
    """Why a read failed, safe to show."""
    if isinstance(error, HistoryFileError):
        return _HISTORY_FAILURES[error.reason]
    failure = classify_recoverable_qbit_failure(error)
    if failure is not None:
        return failure.message
    return sanitize_tracker_text(failure_text(error))


@dataclass(frozen=True)
class TrackerReading:
    """The trackers of the whole library, and what history keeps of them."""

    report: TrackerStatusReport
    #: Torrents no tracker registers any more, among those read.
    unregistered: frozenset[str]
    #: Whether each tracker host answers. A `False` is kept only when every
    #: torrent was read: one left unread may have had a reply.
    answers: Mapping[str, bool]
    #: `torrents_trackers()` calls made, on a server that lists none.
    lookups: int

    @property
    def partial(self) -> bool:
        return bool(
            self.report.unread_torrents or self.report.collection_errors
        )


class _Capture:
    """Pass the two tracker reads through, keeping what they answer."""

    def __init__(self, reader: Any) -> None:
        self._reader = reader
        self._listed: list[Any] = []
        self._looked_up: dict[str, list[Any]] = {}
        self.lookups = 0

    def torrents_info(self, **kwargs: Any) -> list[Any]:
        self._listed = self._reader.torrents_info(**kwargs)
        return self._listed

    def torrents_trackers(self, torrent_hash: str) -> list[Any]:
        self.lookups += 1
        found = self._reader.torrents_trackers(torrent_hash)
        self._looked_up[torrent_hash] = found
        return found

    def with_trackers(self) -> Iterator[Any]:
        """The listed torrents whose trackers were read, carrying them."""
        for item in self._listed:
            found = self._looked_up.get(item.get("hash"), item.get("trackers"))
            if found is not None:
                yield {**item, "trackers": found}


def read_trackers(reader: Any) -> TrackerReading:
    """`trackers status` over the whole library.

    One `torrents_info()`, plus one `torrents_trackers()` per torrent on a
    server that embeds no list, within its own bound.
    """
    capture = _Capture(reader)
    report = collect_tracker_status(capture, TorrentFilter())
    # History's own reading of that listing: the hosts it may write, and
    # the torrents its trackers no longer register.
    listed = library_reading(capture.with_trackers(), at=report.generated_at)
    hosts = {host for each in listed.torrents or () for host in each.trackers}
    partial = bool(report.unread_torrents or report.collection_errors)
    return TrackerReading(
        report=report,
        unregistered=listed.unregistered or frozenset(),
        answers={
            tracker.identity: tracker.answering
            for tracker in report.trackers
            if tracker.answering is not None
            and tracker.identity in hosts
            and (tracker.answering or not partial)
        },
        lookups=capture.lookups,
    )


def read_changes(instance: str) -> tuple[JournalEntry, ...]:
    """The journal's changes to `instance`, and the unreadable ones.

    Raises `OSError` for a journal that cannot be listed: `read_journal`
    reads it as empty.
    """
    try:
        next(changes_directory().iterdir(), None)
    except FileNotFoundError:
        return ()
    return tuple(
        entry
        for entry in read_journal()
        if entry.record is None or entry.instance == instance
    )

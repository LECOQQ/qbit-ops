"""What the canvas reads besides the library, each datum known or not.

Every figure comes from the function the command that shows it uses.
Nothing here touches a connection: `TuiController` hands in what may be
read.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

from qbit_core.features.history import library_reading
from qbit_core.features.torrents import (
    compute_torrent_tracker_health,
    get_safe_tracker_details,
)
from qbit_core.features.tracker_status import (
    LentTrackerReads,
    TrackerStatusReport,
    collect_tracker_status,
)
from qbit_core.features.trackers import (
    TrackerHealth,
    compared_and_shown_host,
    sanitize_tracker_text,
    tracker_host_or_none,
)
from qbit_core.qbit.client import failure_text
from qbit_core.qbit.fields import get_active_tracker_urls
from qbit_core.shared.inspection import has_seed_report
from qbit_core.shared.selection import TorrentFilter
from qbit_ops.app_services import (
    classify_recoverable_qbit_failure,
    tracker_answers,
)
from qbit_ops.changes_store import (
    JournalEntry,
    changes_directory,
    read_journal,
)
from qbit_ops.history_store import HistoryFileError

#: How often each datum is read while its instance is on screen. A page says
#: since when a tracker is silent only when it heard of it in the last five
#: minutes, and a server that embeds no tracker list costs one call per
#: torrent.
TRACKERS_SECONDS = 240.0
#: No API call: the listing already read, and the journal on disk.
SPACE_SECONDS = 60.0
CHANGES_SECONDS = 60.0


class ChangesRead(NamedTuple):
    """The undo journal as it was at `at`."""

    at: float
    entries: tuple[JournalEntry, ...]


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


#: What is said of a failure that has no words for a reader.
UNEXPECTED = "an unexpected error"
#: Their words are Python's own, and name its classes.
DEFECTS = (AttributeError, LookupError, TypeError)


def read_failure(error: Exception) -> str:
    """Why a read failed, safe to show."""
    if isinstance(error, HistoryFileError):
        return _HISTORY_FAILURES[error.reason]
    failure = classify_recoverable_qbit_failure(error)
    if failure is not None:
        return failure.message
    if isinstance(error, DEFECTS):
        return UNEXPECTED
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
    #: Torrents whose every tracker fails, those of which one works, and
    #: those of which one counted the seeds.
    failing: frozenset[str] = frozenset()
    heard: frozenset[str] = frozenset()
    counted: frozenset[str] = frozenset()
    #: The hosts each torrent announces to, those a screen may write.
    hosts: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    #: The active announce addresses of each torrent read, for a filter to
    #: judge. They hold passkeys: nothing shows them.
    active: Mapping[str, list[str]] = field(default_factory=dict, repr=False)
    #: How many torrents have such an address on each host, as a filter
    #: compares hosts: never shown, a host may hold a key.
    announcing: Mapping[str, int] = field(default_factory=dict, repr=False)

    @property
    def partial(self) -> bool:
        return bool(
            self.report.unread_torrents or self.report.collection_errors
        )


def read_trackers(
    lend: Callable[[], AbstractContextManager[Any]],
) -> TrackerReading:
    """`trackers status` over the whole library.

    One `torrents_info()`, plus one `torrents_trackers()` per torrent on a
    server that embeds no list, within its own bound.
    """
    reads = LentTrackerReads(lend)
    report = collect_tracker_status(reads, TorrentFilter())
    # History's own reading of that listing: the hosts it may write, and
    # the torrents its trackers no longer register.
    listed = library_reading(reads.with_trackers(), at=report.generated_at)
    answers = tracker_answers(report, listed)
    complete = {
        each.hash: each.trackers
        for each in listed.torrents or ()
        if each.every_tracker
    }
    active: dict[str, list[str]] = {}
    failing, heard, counted = set[str](), set[str](), set[str]()
    for item in reads.with_trackers():
        key, trackers = str(item["hash"]), item["trackers"]
        active[key] = get_active_tracker_urls(trackers)
        # The endpoints `explain` judges, and its rule.
        endpoints = get_safe_tracker_details(trackers)
        if compute_torrent_tracker_health(endpoints) is TrackerHealth.CRITICAL:
            failing.add(key)
        if any(each["health"] == TrackerHealth.HEALTHY for each in endpoints):
            heard.add(key)
        if has_seed_report(trackers):
            counted.add(key)
    announced_to = {
        key: frozenset(map(tracker_host_or_none, urls))
        for key, urls in active.items()
    }
    return TrackerReading(
        report=report,
        unregistered=listed.unregistered or frozenset(),
        answers=answers,
        failing=frozenset(failing),
        heard=frozenset(heard),
        counted=frozenset(counted),
        hosts={
            key: tuple(h for h in known if h in announced_to.get(key, ()))
            for key, known in complete.items()
        },
        active=active,
        announcing=Counter(
            host for urls in active.values() for host in _compared_hosts(urls)
        ),
    )


def _compared_hosts(urls: list[str]) -> set[str]:
    """The hosts of the addresses, as a filter compares them."""
    pairs = map(compared_and_shown_host, urls)
    return {pair[0] for pair in pairs if pair}


def read_changes(instance: tuple[str, ...]) -> tuple[JournalEntry, ...]:
    """The journal's changes to the instance of these keys, and the
    unreadable ones.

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
        if entry.record is None or entry.instance in instance
    )

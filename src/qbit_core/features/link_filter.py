"""Select the torrents whose files have no hardlink outside the libraries."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from qbit_core.errors import QbitCoreError
from qbit_core.features.hardlinks import (
    HardlinkScan,
    LinkLibrary,
    LinkState,
    TorrentKey,
    UnknownLinks,
    reread_links,
    scan_hardlinks,
)
from qbit_core.features.shared_files import DeleteFilesReport

__all__ = [
    "NoFileFoundError",
    "NotHardlinked",
    "Together",
    "is_not_hardlinked",
]


class NoFileFoundError(QbitCoreError, RuntimeError):
    """Not one file of the library was found where qBittorrent and the path
    map put them."""


def is_not_hardlinked(scan: HardlinkScan, key: TorrentKey) -> bool:
    """Whether the files of `key` were read and no big one has a link outside
    the libraries read. A torrent not read never is."""
    found = scan.torrents.get(key)
    return found is not None and found.state is LinkState.NOT_LINKED


@dataclass
class Together:
    """What the instances of one command share when read together."""

    #: The torrents whose files each one is to remove, in the order of the
    #: sends: what a preview counts on.
    going: dict[str, list[TorrentKey]] = field(default_factory=dict)
    #: Those whose files a send has removed: a send counts on these alone.
    gone: list[TorrentKey] = field(default_factory=list)
    #: The links as read before anything is sent.
    before_sending: HardlinkScan | None = None


class NotHardlinked:
    """The `not hardlinked` criterion of one instance, judged against every
    library read with its own: a link one of them holds is inside.

    `libraries` is given the library of that instance, and whether this is
    the read before a send; it returns the name the instance has among those
    read, and them all. `together` is `None` for one instance alone.
    """

    def __init__(
        self,
        libraries: Callable[
            [Sequence[Any], bool], tuple[str, Sequence[LinkLibrary]]
        ],
        tell: Callable[[HardlinkScan, int, int, int], None],
        together: Callable[[], Together | None] = lambda: None,
    ) -> None:
        self._libraries = libraries
        self._tell = tell
        self._together = together
        self._member = ""
        self._scan: HardlinkScan | None = None

    def __call__(
        self, library: Sequence[Any], candidates: Sequence[str]
    ) -> Collection[str]:
        """The `candidates` which are not hardlinked. `tell` is given the
        scan, how many of them were not read, how many of those sit on a
        disk without any hardlink, and how many there are.

        Raises `NoFileFoundError` when the paths are found for no torrent.
        """
        self._member, libraries = self._libraries(library, False)
        return self._judged(scan_hardlinks(libraries), candidates)

    def again(
        self, library: Sequence[Any], candidates: Sequence[str]
    ) -> Collection[str]:
        """The same, before the send. Instances read together are read once,
        before the first one receives anything: what it removes would
        otherwise change the links of the others."""
        together = self._together()
        if together is None:
            return self(library, candidates)
        if together.before_sending is None:
            self._member, libraries = self._libraries(library, True)
            together.before_sending = scan_hardlinks(libraries)
        return self._judged(together.before_sending, candidates)

    def _judged(
        self, scan: HardlinkScan, candidates: Sequence[str]
    ) -> set[str]:
        self._scan = scan
        if not scan.found(self._member) and any(
            torrent.unknown_because is UnknownLinks.NOT_FOUND
            for (member, _), torrent in scan.torrents.items()
            if member == self._member
        ):
            raise NoFileFoundError(
                "No file of this qBittorrent was found here."
            )
        unread = bare = 0
        kept = set[str]()
        for torrent_hash in candidates:
            key = (self._member, torrent_hash.lower())
            found = scan.torrents.get(key)
            if found is None or found.state is LinkState.UNKNOWN:
                unread += 1
                if found is not None:
                    bare += found.unknown_because is UnknownLinks.NO_LINK_COUNTS
            elif is_not_hardlinked(scan, key):
                kept.add(torrent_hash)
        self._tell(scan, unread, bare, len(candidates))
        return kept

    def sent(self, going: Sequence[str]) -> None:
        """qBittorrent took the request which removes the files of `going`."""
        together = self._together()
        if together is not None:
            together.gone += [(self._member, value.lower()) for value in going]

    def count_links(
        self, report: DeleteFilesReport, going: Sequence[str]
    ) -> tuple[DeleteFilesReport, bool]:
        """`report` without what deleting the files of `going` would not give
        back for a link elsewhere, and whether the last call read them all.

        Read together, an instance frees what remains once those sent before
        it have removed theirs: what they are to remove in a preview, what
        they have removed before a send.
        """
        if self._scan is None:
            return report, False
        keys = [(self._member, value.lower()) for value in going]
        earlier: list[TorrentKey] = []
        together = self._together()
        if together is not None:
            if together.before_sending is None:
                for member, planned in together.going.items():
                    if member == self._member:
                        break
                    earlier += planned
                together.going[self._member] = keys
            else:
                earlier = list(together.gone)
        removed = earlier + keys
        # A send follows: a link may be gone since the scan, which was long.
        scan = reread_links(self._scan, keys, removed=earlier)
        if scan is None:
            return report, False
        freed = scan.freed_bytes(removed)
        freed_earlier = scan.freed_bytes(earlier)
        held = scan.held_bytes(keys)
        # A figure which may fall short of what goes proves nothing.
        if (
            freed is None
            or freed_earlier is None
            or held is None
            or report.freed_bytes is None
            or scan.only_a_floor(removed)
            or report.disproved_by(freed - freed_earlier)
        ):
            return report, False
        freed -= freed_earlier
        if freed < report.freed_bytes:
            # The rest of the difference is shared between the chosen ones.
            # A floor cannot say how much of it the links keep.
            report = replace(
                report,
                freed_bytes=freed,
                hardlinked_bytes=(
                    0
                    if report.freed_is_minimum
                    else min(held, report.freed_bytes - freed)
                ),
            )
        return report, True

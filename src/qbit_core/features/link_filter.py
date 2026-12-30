"""Select the torrents whose files have no hardlink outside the library."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from typing import Any

from qbit_core.errors import QbitCoreError
from qbit_core.features.hardlinks import (
    HardlinkScan,
    LinkLibrary,
    LinkState,
    PathMap,
    TorrentKey,
    UnknownLinks,
    scan_hardlinks,
)
from qbit_core.features.shared_files import DeleteFilesReport

__all__ = ["NoFileFoundError", "NotHardlinked", "is_not_hardlinked"]


class NoFileFoundError(QbitCoreError, RuntimeError):
    """Not one file of the library was found where qBittorrent and the path
    map put them."""


def is_not_hardlinked(scan: HardlinkScan, key: TorrentKey) -> bool:
    """Whether the files of `key` were read and no big one has a link outside
    the libraries read. A torrent not read never is."""
    found = scan.torrents.get(key)
    return found is not None and found.state is LinkState.NOT_LINKED


class NotHardlinked:
    """The `not hardlinked` criterion of one command. Each call reads the disk
    again and judges against the whole library it is given."""

    def __init__(
        self,
        path_map: Callable[[], PathMap],
        tell: Callable[[HardlinkScan, int, int, int], None],
    ) -> None:
        self._path_map = path_map
        self._tell = tell
        self._scan: HardlinkScan | None = None

    def __call__(
        self, library: Sequence[Any], candidates: Sequence[str]
    ) -> Collection[str]:
        """The `candidates` which are not hardlinked. `tell` is given the
        scan, how many of them were not read, how many of those sit on a
        disk without any hardlink, and how many there are.

        Raises `NoFileFoundError` when the paths are found for no torrent.
        """
        scan = scan_hardlinks([LinkLibrary("", library, self._path_map())])
        self._scan = scan
        if not scan.found("") and any(
            torrent.unknown_because is UnknownLinks.NOT_FOUND
            for torrent in scan.torrents.values()
        ):
            raise NoFileFoundError(
                "No file of this qBittorrent was found here."
            )
        unread = bare = 0
        kept = set[str]()
        for torrent_hash in candidates:
            key = ("", torrent_hash.lower())
            found = scan.torrents.get(key)
            if found is None or found.state is LinkState.UNKNOWN:
                unread += 1
                if found is not None:
                    bare += found.unknown_because is UnknownLinks.NO_LINK_COUNTS
            elif is_not_hardlinked(scan, key):
                kept.add(torrent_hash)
        self._tell(scan, unread, bare, len(candidates))
        return kept

    def count_links(
        self, report: DeleteFilesReport, going: Sequence[str]
    ) -> tuple[DeleteFilesReport, bool]:
        """`report` without what deleting the files of `going` would not give
        back for a link elsewhere, and whether the last call read them all."""
        if self._scan is None:
            return report, False
        keys = [("", value.lower()) for value in going]
        freed = self._scan.freed_bytes(keys)
        held = self._scan.held_bytes(keys)
        # A figure which may fall short of what goes proves nothing.
        if (
            freed is None
            or held is None
            or report.freed_bytes is None
            or self._scan.only_a_floor(keys)
        ):
            return report, False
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

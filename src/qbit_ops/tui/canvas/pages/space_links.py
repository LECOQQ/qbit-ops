"""What the Space page knows of the links to the files of its torrents: core
reads them from the disk, away from the image; what is said of them is here.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from functools import partial
from typing import Any, NamedTuple

from qbit_core.features.hardlinks import (
    HardlinkScan,
    LinkLibrary,
    LinkState,
    TorrentKey,
    qbittorrent_folders,
    scan_hardlinks,
)
from qbit_core.features.shared_files import DeleteFilesReport
from qbit_core.features.space import DiskFreeSpace
from qbit_ops.config import ConfigError, load_path_map
from qbit_ops.tui.canvas import together
from qbit_ops.tui.canvas.figures import counted

#: The folders Find the Files asks about at once: those with the most
#: torrents.
MOST_FOLDERS = 4
#: What is said of the links of a torrent which were not read.
UNREAD_LINKS = "unknown"
_LINKED = (LinkState.LINKED, LinkState.PARTLY)
_WORDS = {
    LinkState.LINKED: "yes",
    LinkState.PARTLY: "partly",
    LinkState.NOT_LINKED: "no",
    LinkState.UNKNOWN: UNREAD_LINKS,
}


class Source(NamedTuple):
    """The torrents of one instance, as it last listed them."""

    #: What the page calls the instance, empty when one is on screen.
    member: str
    #: Its configured name, `None` for the one the command selects.
    instance: str | None
    torrents: tuple[Any, ...]
    #: What the instance has told of its folders.
    free_space: tuple[DiskFreeSpace, ...] = ()


class Found(NamedTuple):
    scan: HardlinkScan
    #: Why the settings of one instance could not be used, when they could
    #: not: none of its files is then read.
    refused: ConfigError | None
    #: The instances which have the files of one folder here, and not those of
    #: another.
    partly: frozenset[str]


def _misses_a_folder(
    scan: HardlinkScan,
    library: LinkLibrary,
    free_space: tuple[DiskFreeSpace, ...],
) -> bool:
    missed = partial(scan.missed, library.instance)
    if not scan.found(library.instance):
        return False
    folders = qbittorrent_folders(
        library.torrents,
        free_space=free_space,
        placed=[there for there, _ in library.path_map.pairs],
        missed=missed,
    )
    return any(map(missed, list(folders.values())[:MOST_FOLDERS]))


def read(sources: Sequence[Source]) -> Found:
    """The links of every torrent of `sources`."""
    libraries, spaces = [], []
    refused = None
    for source in sources:
        try:
            path_map = load_path_map(source.instance)
        except ConfigError as error:
            refused = refused or error
        else:
            spaces.append(source.free_space)
            libraries.append(
                LinkLibrary(
                    source.member,
                    source.torrents,
                    path_map,
                    folders=tuple(
                        one.path
                        for one in source.free_space
                        if one.free_bytes is not None
                    ),
                )
            )
    scan = scan_hardlinks(libraries)
    partly = frozenset(
        library.instance
        for library, free_space in zip(libraries, spaces, strict=True)
        if _misses_a_folder(scan, library, free_space)
    )
    return Found(scan, refused, partly)


def link_key(name: str) -> TorrentKey:
    """The torrent `together.key` names, as the scan does."""
    instance, torrent_hash = together.split(name)
    return instance, torrent_hash.lower()


def _state(scan: HardlinkScan, key: TorrentKey) -> LinkState:
    found = scan.torrents.get(key)
    return LinkState.UNKNOWN if found is None else found.state


def disk_of(scan: HardlinkScan, names: Sequence[str]) -> int | None:
    """The one disk the files of all the torrents `names` are on, `None` when
    they are on several, or one of them was not read."""
    found: set[int | None] = set()
    for name in names:
        links = scan.torrents.get(link_key(name))
        found.add(None if links is None else links.disk)
    return found.pop() if len(found) == 1 else None


def said_of(
    scan: HardlinkScan | None, names: Sequence[str]
) -> tuple[str, bool] | None:
    """What "Hardlinked" says of the torrents `names`, and whether that is to
    be noticed; `None` while nothing was read."""
    if scan is None or not names:
        return None
    states = [_state(scan, link_key(name)) for name in names]
    if len(states) == 1:
        return _WORDS[states[0]], states[0] in _LINKED
    linked = sum(state in _LINKED for state in states)
    unknown = LinkState.UNKNOWN in states
    if linked:
        # No space: the frame reads what follows one as a unit.
        return f"{'≥' if unknown else ''}{counted(linked)}", True
    return (UNREAD_LINKS if unknown else "none"), False


def without_links(
    report: DeleteFilesReport | None,
    names: Sequence[str],
    kept: set[TorrentKey],
    scan: HardlinkScan | None,
) -> tuple[DeleteFilesReport | None, bool]:
    """`report` without what deleting `names` would not give back for a file
    linked elsewhere, and whether links are what holds it back: only when
    every torrent whose files go is known to be linked. With one unknown the
    figure is a floor. `kept` are those whose files stay."""
    if report is None or scan is None or not report.freed_bytes:
        return report, False
    # Only those the report frees: the scan counts as given back a file a
    # torrent left out serves at the same path.
    gone = [key for key in map(link_key, names) if key not in kept]
    freed = scan.freed_bytes(gone)
    states = [_state(scan, key) for key in gone]
    if freed is None:
        # One of them is linked, and another was not read: no figure holds.
        if any(state in _LINKED for state in states):
            return replace(report, freed_bytes=None), False
        return report, False
    whole = freed >= report.freed_bytes
    # Files beside the torrents may leave no figure to claim, not even the
    # listed one, which counts once what they may hold one each. A listed
    # minimum which the links leave whole stays true. Nor does a figure hold
    # which the files exceed.
    if report.disproved_by(freed) or (
        not (whole and report.freed_is_minimum) and scan.only_a_floor(gone)
    ):
        return replace(report, freed_bytes=None), False
    if whole:
        return report, False
    # An unknown torrent has a figure too, a floor which may well be 0.
    if LinkState.UNKNOWN in states:
        floor = replace(report, freed_bytes=freed, freed_is_minimum=True)
        return floor, False
    linked = all(state in _LINKED for state in states)
    return replace(report, freed_bytes=freed), linked

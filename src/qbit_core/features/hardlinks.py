"""Which torrents hold data that nothing outside qBittorrent links to.

Read from the file system with `lstat` and folder listings alone: no file is
opened, nothing is written and no symbolic link is followed. What cannot be
proven is unknown. No message or `repr` holds a path. A result gives back only
the folders it was asked about, and keeps, unshown, those of the files to read
their links again.
"""

from __future__ import annotations

import contextlib
import os
import re
import stat
import threading
import time
import unicodedata
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field, replace
from enum import StrEnum
from itertools import pairwise
from operator import itemgetter
from typing import Any

from qbit_core.errors import InvalidInputError
from qbit_core.features.shared_files import bytes_on_disk
from qbit_core.features.space import DiskFreeSpace, free_space_by_disk
from qbit_core.qbit.fields import get_field_as_string, get_optional_field
from qbit_core.shared.torrent_states import is_checking_state

__all__ = [
    "BIG_FILE_SHARE",
    "REREAD_TIME_LIMIT_SECONDS",
    "SCAN_TIME_LIMIT_SECONDS",
    "HardlinkScan",
    "LinkLibrary",
    "LinkState",
    "PathMap",
    "TorrentKey",
    "TorrentLinks",
    "UnknownLinks",
    "add_path_pair",
    "holds_known_torrent",
    "parse_path_map",
    "qbittorrent_folders",
    "reread_links",
    "scan_hardlinks",
    "without_path_pair",
]

# A file counts from a tenth of the torrent's largest one: artwork, subtitles
# and samples are below, the episodes of a pack are all above.
BIG_FILE_SHARE = 10
SCAN_TIME_LIMIT_SECONDS = 30.0
# Of the files of a few torrents, while a question waits on the answer.
REREAD_TIME_LIMIT_SECONDS = 2.0
#: More folders than this side by side are taken for those of one disk.
_FEW_FOLDERS = 4

#: An instance name and a lowercase torrent hash.
TorrentKey = tuple[str, str]
_Segments = tuple[str, ...]

_WINDOWS_PATH = re.compile(r"^(?:[A-Za-z]:(?:[\\/]|$)|\\\\)")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


class LinkState(StrEnum):
    """Of the big files of a torrent: all, some or none has a link outside."""

    LINKED = "linked"
    PARTLY = "partly"
    NOT_LINKED = "not_linked"
    UNKNOWN = "unknown"


class UnknownLinks(StrEnum):
    """Why the links of a torrent are not known."""

    NOT_COMPLETE = "not_complete"
    # No content path to go by: empty, relative, with `..`, or a root.
    NO_PATH = "no_path"
    NOT_FOUND = "not_found"
    UNREADABLE = "unreadable"
    SYMLINK = "symlink"
    # The content path is a folder which holds the files of others.
    SHARED_FOLDER = "shared_folder"
    # Not the bytes qBittorrent says are on disk.
    OTHER_DATA = "other_data"
    # No file read on that device has two links: it may never count them.
    NO_LINK_COUNTS = "no_link_counts"
    TIME_LIMIT = "time_limit"


@dataclass(frozen=True)
class PathMap:
    """Where the folders qBittorrent names are found here: pairs of its path
    and ours, tried when its own path does not hold the data."""

    pairs: tuple[tuple[str, str], ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class LinkLibrary:
    """One instance: its `torrents_info()` listing and its path map."""

    instance: str
    torrents: Iterable[Any] = field(repr=False)
    path_map: PathMap = PathMap()
    # Folders, as qBittorrent names them, whose free space the caller knows.
    folders: tuple[str, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class TorrentLinks:
    state: LinkState
    unknown_because: UnknownLinks | None = None
    # The device all its files are on, when they were all read and are on one.
    disk: int | None = None


@dataclass(frozen=True)
class _File:
    entry: int
    inode: tuple[int, int]
    links: int
    size: int
    path: str = field(default="", repr=False)


@dataclass(frozen=True)
class _Read:
    """What was read of one torrent: its files, or why there are none."""

    key: TorrentKey
    files: tuple[_File, ...] = ()
    because: UnknownLinks | None = None
    on_disk: int = 0
    # The place its files were read at, as compared; blank when none was.
    at: str = field(default="", repr=False)
    # The same for the torrents whose files are read at one place.
    root: int = 0
    # The content path qBittorrent gave then.
    content: str = field(default="", repr=False)


def _beyond(members: Sequence[_Read]) -> int:
    """The bytes a folder holds beyond those of its torrents."""
    held = sum(file.size for file in members[0].files)
    return max(held - max(member.on_disk for member in members), 0)


def _going(
    files: Iterable[_File], entries: Mapping[tuple[int, int], set[int]]
) -> dict[tuple[int, int], int]:
    """The size of each file of `files` whose every link is in `entries`."""
    return {
        file.inode: file.size
        for file in files
        if file.links <= len(entries[file.inode])
    }


def _given_back(
    folders: Iterable[Sequence[_Read]],
    entries: Mapping[tuple[int, int], set[int]],
) -> int:
    """The bytes surely gone once the torrents of `folders` are removed, of
    the files whose every link is in `entries`."""
    going: dict[tuple[int, int], int] = {}
    doubtful: dict[tuple[int, int], int] = {}
    stays = 0
    for members in folders:
        here = _going(members[0].files, entries)
        going.update(here)
        # What a folder holds beyond its torrents may not be theirs to
        # remove: at most so much of what it would give back stays, in
        # whole files.
        if beyond := _beyond(members):
            small = {inode: s for inode, s in here.items() if s <= beyond}
            doubtful.update(small)
            stays += min(beyond, sum(small.values()))
    # A file which several folders may keep stays once, not once for each.
    return sum(going.values()) - min(stays, sum(doubtful.values()))


def _may_stay(
    members: Sequence[_Read], entries: Mapping[tuple[int, int], set[int]]
) -> dict[tuple[int, int], int]:
    """The size of files of one folder, of those whose every link is in
    `entries`, which may all stay: they add up to just what the folder holds
    beyond its torrents. None when no such files are found."""
    left = _beyond(members)
    # Torrents of one folder may hold different files of it, unless what it
    # holds beyond them is small beside each.
    if not left or (
        len(members) > 1
        and left * BIG_FILE_SHARE >= min(m.on_disk for m in members)
    ):
        return {}
    found: dict[tuple[int, int], int] = {}
    here = _going(members[0].files, entries)
    small = [each for each in here.items() if each[1] <= left]
    for inode, size in sorted(small, key=itemgetter(1), reverse=True):
        if size <= left:
            found[inode] = size
            left -= size
    return {} if left else found


@dataclass(frozen=True)
class HardlinkScan:
    """What one `scan_hardlinks` found, of every torrent it was given.

    `complete` says that the time limit cut no torrent short. `disks` gives
    the device of each instance's folder asked about which could be read.
    """

    torrents: Mapping[TorrentKey, TorrentLinks]
    complete: bool = True
    disks: Mapping[tuple[str, str], int] = field(
        default_factory=dict, repr=False
    )
    _reads: Mapping[TorrentKey, _Read] = field(default_factory=dict, repr=False)
    _devices: frozenset[int] = field(default=frozenset(), repr=False)

    def found(
        self, instance: str, torrents: Iterable[Any] | None = None
    ) -> bool:
        """Whether the files of at least one torrent of `instance`, among
        `torrents` when given, were read: with none, it is its paths that
        are not found here."""
        if torrents is None:
            return any(
                key[0] == instance and read.files
                for key, read in self._reads.items()
            )
        return any(read.files for read in self._reads_of(instance, torrents))

    def missed(self, instance: str, torrents: Iterable[Any]) -> bool:
        """Whether no file of `torrents`, of `instance`, was read, those of
        one at least not being where its path says. A scan cut short does not
        tell."""
        reads = self._reads_of(instance, torrents)
        return (
            self.complete
            and not any(read.files for read in reads)
            and any(read.because is UnknownLinks.NOT_FOUND for read in reads)
        )

    def _reads_of(self, instance: str, torrents: Iterable[Any]) -> list[_Read]:
        hashes = (get_field_as_string(t, "hash").lower() for t in torrents)
        keys = [(instance, torrent_hash) for torrent_hash in hashes]
        return [self._reads[key] for key in keys if key in self._reads]

    def freed_bytes(self, deleted: Iterable[TorrentKey]) -> int | None:
        """The bytes that removing the files of `deleted`, all together,
        gives back at least: a file with a link elsewhere gives none.

        Pass the torrents whose files go, as `judge_delete_files` settles
        it. `None` unless the links of every one of them were read.
        """
        removed = self._removed(deleted)
        if removed is None:
            return None
        roots, entries, _ = removed
        return _given_back(roots.values(), entries)

    def held_bytes(self, deleted: Iterable[TorrentKey]) -> int | None:
        """The bytes of the files of `deleted` which a link elsewhere keeps:
        outside them, not between them. `None` unless all was read."""
        removed = self._removed(deleted)
        if removed is None:
            return None
        _, entries, files = removed
        return sum(
            file.size
            for inode, file in files.items()
            if file.links > len(entries[inode])
        )

    def only_a_floor(self, deleted: Iterable[TorrentKey]) -> bool:
        """Whether no figure is to be claimed from `freed_bytes(deleted)`.

        Which files of a folder holding more than its torrents are theirs is
        not told. The figure is claimed when it counts every file that could
        go, or when files are found, in such folders, which may stay and leave
        just that figure to go: no more then goes for sure. It is not
        otherwise, nor when only some of such a folder is linked elsewhere,
        the figure is nothing although a file may go, or one folder read is
        inside another.
        """
        removed = self._removed(deleted)
        if removed is None:
            return False
        roots, entries, files = removed
        larger = [members for members in roots.values() if _beyond(members)]
        if not larger:
            return False
        for members in larger:
            read = members[0].files
            held = sum(file.size for file in read)
            kept = sum(
                file.size
                for file in read
                if file.links > len(entries[file.inode])
            )
            if 0 < kept < held:
                return True
        freed = _given_back(roots.values(), entries)
        going = sum(_going(files.values(), entries).values())
        if freed == going:
            return False
        if not freed:
            return True
        # One folder read under two spellings is one folder.
        folders: dict[frozenset[int], list[_Read]] = {}
        for members in roots.values():
            names = frozenset(file.entry for file in members[0].files)
            folders.setdefault(names, []).extend(members)
        # A name read in two folders is one folder inside another: which of
        # their torrents its file is of is not told.
        if sum(map(len, folders)) > len(frozenset[int]().union(*folders)):
            return True
        stay: dict[tuple[int, int], int] = {}
        for members in folders.values():
            stay.update(_may_stay(members, entries))
        return going - sum(stay.values()) > freed

    def since_moved(self, listed: Mapping[str, Iterable[Any]]) -> HardlinkScan:
        """This scan, the torrents whose content path is no longer the one
        read taken as not read, links and disk. `listed` holds the torrents
        of each instance as last listed."""
        moved: dict[TorrentKey, _Read] = {}
        for instance, torrents in listed.items():
            for item in torrents:
                torrent_hash = get_field_as_string(item, "hash").lower()
                key = (instance, torrent_hash)
                read = self._reads.get(key)
                if read is None or not read.files:
                    continue
                if read.content != get_field_as_string(item, "content_path"):
                    moved[key] = replace(read, because=UnknownLinks.NOT_FOUND)
        if not moved:
            return self
        unknown = TorrentLinks(LinkState.UNKNOWN, UnknownLinks.NOT_FOUND)
        return replace(
            self,
            torrents={**self.torrents, **dict.fromkeys(moved, unknown)},
            _reads={**self._reads, **moved},
        )

    def _removed(self, deleted: Iterable[TorrentKey]) -> (
        tuple[
            dict[int, list[_Read]],
            dict[tuple[int, int], set[int]],
            dict[tuple[int, int], _File],
        ]
        | None
    ):
        """What was read of `deleted`: its torrents by folder read, the names
        which go of each file, and the files. `None` unless all was read."""
        roots: dict[int, list[_Read]] = {}
        entries: dict[tuple[int, int], set[int]] = {}
        files: dict[tuple[int, int], _File] = {}
        for name, torrent_hash in deleted:
            read = self._reads.get((name, torrent_hash.lower()))
            if read is None or read.because is not None:
                return None
            roots.setdefault(read.root, []).append(read)
            for file in read.files:
                if file.inode[0] not in self._devices:
                    return None
                entries.setdefault(file.inode, set()).add(file.entry)
                files[file.inode] = file
        return roots, entries, files


def _server_segments(path: str) -> _Segments | None:
    """The parts of a path qBittorrent reports, `None` when it is not an
    absolute path below a root which can be followed part by part."""
    if _CONTROL.search(path):
        return None
    if _WINDOWS_PATH.match(path):
        first, *rest = path.replace("\\", "/").lstrip("/").split("/")
        head = "//" + first if path.startswith("\\\\") else first
        parts = [head, *(part for part in rest if part)]
    elif path.startswith("/"):
        parts = ["/", *(part for part in path.split("/") if part)]
    else:
        return None
    if len(parts) < 2 or any(part in (".", "..") for part in parts):
        return None
    return tuple(parts)


def _folded(segments: _Segments) -> _Segments:
    """Windows paths ignore case."""
    if segments[0] == "/":
        return segments
    return tuple(part.casefold() for part in segments)


def parse_path_map(value: str, variable: str) -> PathMap:
    """Read the setting `variable`: `theirs=here` pairs separated by commas,
    so neither path holds a comma or an equals sign. Blank is an empty map.
    Raises `InvalidInputError`, which names the variable and quotes nothing.
    """
    if not value.strip():
        return PathMap()
    pairs: list[tuple[str, str]] = []
    named: set[_Segments] = set()
    for position, entry in enumerate(value.split(","), start=1):
        sides = [side.strip() for side in entry.split("=")]
        there = _server_segments(sides[0])
        if (
            len(sides) != 2
            or there is None
            or not os.path.isabs(sides[1])
            or _CONTROL.search(sides[1])
            or _folded(there) in named
        ):
            raise InvalidInputError(
                f"{variable}, entry {position}: write qBittorrent's folder, "
                "'=', then the folder here, both absolute and each of "
                "qBittorrent's once; separate entries with commas."
            )
        named.add(_folded(there))
        pairs.append((sides[0], sides[1]))
    return PathMap(tuple(pairs))


def add_path_pair(value: str, variable: str, there: str, here: str) -> str:
    """The setting `value` with `there` found at `here`, its other pairs
    kept. Raises `InvalidInputError` as `parse_path_map` does, and for a path
    the setting cannot hold."""
    if any(mark in there + here for mark in ",="):
        raise InvalidInputError(
            f"{variable} cannot hold a path with a comma or an equals sign."
        )
    try:
        (there + here).encode()
    except UnicodeEncodeError:
        # Its own message quotes the path.
        raise InvalidInputError(
            f"{variable} cannot hold a path which is not valid text."
        ) from None
    added = "=".join(parse_path_map(f"{there}={here}", variable).pairs[0])
    kept = without_path_pair(value, variable, there)
    return f"{kept},{added}" if kept else added


def without_path_pair(value: str, variable: str, there: str) -> str:
    """The setting `value` which no longer says where `there` is, its other
    pairs kept. Raises `InvalidInputError` as `parse_path_map` does."""
    gone = _folded(_server_segments(there.strip()) or ("",))
    return ",".join(
        "=".join(pair)
        for pair in parse_path_map(value, variable).pairs
        if _folded(_server_segments(pair[0]) or ()) != gone
    )


@dataclass(frozen=True, repr=False)
class _Place:
    """One place where a torrent's content may be here."""

    path: str
    # The folder of the map it is under, `None` when read as reported.
    base: str | None = None
    parts: _Segments = ()


def _mapped(segments: _Segments, path_map: PathMap) -> _Place | None:
    """Under the longest folder of the map which holds `segments`."""
    wanted = _folded(segments)
    best: tuple[int, str] | None = None
    for there, here in path_map.pairs:
        prefix = _server_segments(there)
        if prefix is None or wanted[: len(prefix)] != _folded(prefix):
            continue
        if best is None or len(prefix) > best[0]:
            best = len(prefix), here
    if best is None:
        return None
    parts = segments[best[0] :]
    # A part holding a separator of this system would leave the folder.
    if any(os.sep in p or os.path.splitdrive(p)[0] for p in parts):
        return None
    base = os.path.normpath(best[1])
    return _Place(os.path.join(base, *parts), base, parts)


def _folder_place(folder: str, path_map: PathMap) -> _Place | None:
    """Where the folder `folder` is looked for: where the map has it, else as
    reported. Nothing in a folder proves it is the one, unlike the files of a
    torrent, so the word of the map comes first."""
    segments = _server_segments(folder)
    if segments is None:
        return None
    if (mapped := _mapped(segments, path_map)) is not None:
        return mapped
    return _Place(os.path.normpath(folder)) if os.path.isabs(folder) else None


def _through_link(place: _Place) -> bool:
    """Whether a folder between the map's and `place` is a symbolic link."""
    folder = place.base
    for part in place.parts[:-1]:
        assert folder is not None
        folder = os.path.join(folder, part)
        if stat.S_ISLNK(os.lstat(folder).st_mode):
            return True
    return False


def _device(place: _Place) -> int | None:
    """The device of the folder at `place`, `None` when it cannot be told."""
    try:
        if _through_link(place):
            return None
        # The folder of the map itself is followed, as for what is under it.
        mapped_folder = place.base is not None and not place.parts
        found = (os.stat if mapped_folder else os.lstat)(place.path)
    except (OSError, ValueError):
        return None
    return found.st_dev if stat.S_ISDIR(found.st_mode) else None


def _compared(path: str) -> str:
    """Leaning towards "same": two names that differ by case are taken for
    one, which only makes more unknown. Parts are separated by NUL, which no
    name holds: what is under a folder sorts right after it."""
    normal = unicodedata.normalize("NFC", path).casefold()
    return normal.replace(os.sep, "\0")


@dataclass(frozen=True)
class _Torrent:
    key: TorrentKey
    # As qBittorrent reports it first, then as the map has it.
    places: tuple[_Place, ...] = field(repr=False)
    because: UnknownLinks | None
    on_disk: int
    content: str = field(repr=False)
    # Of the files selected: the same content has the same one.
    size: Any
    # No root folder: its content path is the whole download folder.
    rootless: bool
    # Being moved: where its files are read is not where they will be.
    moving: bool


def _torrent(instance: str, path_map: PathMap, item: Any) -> _Torrent:
    content = get_field_as_string(item, "content_path")
    segments = _server_segments(content)
    places: list[_Place] = []
    if segments is not None:
        if os.path.isabs(content):
            places.append(_Place(os.path.normpath(content)))
        if (mapped := _mapped(segments, path_map)) is not None:
            places.append(mapped)

    state = get_field_as_string(item, "state")
    on_disk = bytes_on_disk(item)
    complete = (
        get_optional_field(item, "progress") == 1
        and state not in ("", "moving", "missingFiles")
        and not is_checking_state(state)
        and bool(on_disk)
    )
    because = None
    if not complete:
        because = UnknownLinks.NOT_COMPLETE
    elif segments is None:
        because = UnknownLinks.NO_PATH
    elif not places:
        because = UnknownLinks.NOT_FOUND

    folders = {
        _server_segments(get_field_as_string(item, name))
        for name in ("save_path", "download_path")
    }
    return _Torrent(
        key=(instance, get_field_as_string(item, "hash").lower()),
        places=tuple(places),
        because=because,
        on_disk=on_disk or 0,
        content=content,
        size=get_optional_field(item, "size"),
        rootless=segments is not None and segments in folders,
        moving=state == "moving",
    )


class _Walk:
    """Reads the places given to it, numbering each directory entry once."""

    def __init__(self, deadline: float, stop: threading.Event) -> None:
        self._deadline = deadline
        self._stop = stop
        self._entries: dict[tuple[int, int, str], int] = {}
        # The first name read for each key of `_entries`.
        self._names: dict[tuple[int, int, str], str] = {}
        self._folders: dict[str, os.stat_result] = {}
        # Listed only where two names compare equal.
        self._listings: dict[str, frozenset[str]] = {}
        # Per place, whether it is a single file, and its files.
        self._places: dict[
            str, tuple[bool, tuple[_File, ...], UnknownLinks | None]
        ] = {}
        # Whether a read was cut short, whatever is then said of the torrent.
        self.cut = False
        # Whether the work ended, no read of it being cut short.
        self.over = False

    def __call__(
        self, place: _Place, on_disk: int | None
    ) -> tuple[tuple[_File, ...], UnknownLinks | None]:
        """The files at `place`, and why they cannot be taken for the
        `on_disk` bytes of a torrent, `None` when they can. `on_disk=None`
        takes whatever is there."""
        read = self._places.get(place.path)
        if read is None:
            read = self._places[place.path] = self._read(place)
        single, files, because = read
        if because is None and on_disk is not None:
            held = sum(file.size for file in files)
            # A folder may hold more than its torrent; a file may not.
            if held < on_disk or (single and held != on_disk):
                because = UnknownLinks.OTHER_DATA
        return files, because

    def check_time(self) -> None:
        if self._stop.is_set() or time.monotonic() >= self._deadline:
            raise TimeoutError

    def _read(
        self, place: _Place
    ) -> tuple[bool, tuple[_File, ...], UnknownLinks | None]:
        files: list[_File] = []
        single = False
        try:
            self.check_time()
            if _through_link(place):
                return False, (), UnknownLinks.SYMLINK
            waiting = [place.path]
            while waiting:
                path = waiting.pop()
                self.check_time()
                found = os.lstat(path)
                if stat.S_ISLNK(found.st_mode):
                    return False, (), UnknownLinks.SYMLINK
                if stat.S_ISDIR(found.st_mode):
                    with os.scandir(path) as entries:
                        waiting.extend(entry.path for entry in entries)
                elif stat.S_ISREG(found.st_mode):
                    # Without an inode number, all files would look like one.
                    if not found.st_ino:
                        return False, (), UnknownLinks.NO_LINK_COUNTS
                    single = path == place.path
                    files.append(self._file(path, found))
        except TimeoutError:
            # A mount may answer this too; either way the file is unread.
            self.cut = True
            return False, (), UnknownLinks.TIME_LIMIT
        except (FileNotFoundError, NotADirectoryError):
            return False, (), UnknownLinks.NOT_FOUND
        except (OSError, ValueError):
            return False, (), UnknownLinks.UNREADABLE
        return single, tuple(files), None

    def _file(self, path: str, found: os.stat_result) -> _File:
        parent, name = os.path.split(path)
        folder = self._folders.get(parent)
        if folder is None:
            folder = self._folders[parent] = os.stat(parent)
        # Two spellings of one entry, through a bind mount, a linked folder or
        # a mount which ignores case, are one link.
        entry = (folder.st_dev, folder.st_ino, _compared(name))
        first = self._names.setdefault(entry, name)
        if name != first and {first, name} <= self._listed(parent):
            # Two names one folder lists are two links. No compared name
            # holds a separator.
            entry = (folder.st_dev, folder.st_ino, os.sep + name)
        return _File(
            entry=self._entries.setdefault(entry, len(self._entries)),
            inode=(found.st_dev, found.st_ino),
            links=found.st_nlink,
            size=found.st_size,
            path=path,
        )

    def _listed(self, folder: str) -> frozenset[str]:
        listed = self._listings.get(folder)
        if listed is None:
            listed = self._listings[folder] = frozenset(os.listdir(folder))
        return listed


# Readers given up on, each inside a call of a mount which may never answer:
# past this many of one folder, none is started until one comes back.
_STUCK_READERS = 2
_given_up: list[tuple[str, threading.Thread]] = []


def _within(
    time_limit: float, work: Callable[[_Walk], None], *, folder: str = ""
) -> _Walk:
    """Run `work` for `time_limit` seconds at most, on a daemon thread, which
    neither a mount that no longer answers nor the end of the program waits
    for. What `work` raised in time is raised. With too many readers of
    `folder` still stuck, `work` is not run: another folder may answer."""
    stop = threading.Event()
    walk = _Walk(time.monotonic() + time_limit, stop)
    _given_up[:] = [each for each in _given_up if each[1].is_alive()]
    if sum(stuck == folder for stuck, _ in _given_up) >= _STUCK_READERS:
        return walk
    failures: list[BaseException] = []

    def run() -> None:
        try:
            work(walk)
            walk.over = not walk.cut
        except BaseException as error:  # noqa: BLE001 - raised to the caller
            failures.append(error)

    reader = threading.Thread(target=run, daemon=True)
    reader.start()
    reader.join(time_limit)
    stop.set()
    if reader.is_alive():
        _given_up.append((folder, reader))
    if failures:
        raise failures[0]
    return walk


def _holding_others(torrents: Iterable[_Torrent], walk: _Walk) -> set[str]:
    """The places with the files of another torrent: its content sits under
    them, or it saves there without a root folder."""
    paths: list[str] = []
    holding: set[str] = set()
    for torrent in torrents:
        walk.check_time()
        places = [_compared(place.path) for place in torrent.places]
        paths.extend(places)
        if torrent.rootless:
            holding.update(places)
    paths.sort()
    for path, following in pairwise(paths):
        walk.check_time()
        if following.startswith(path + "\0"):
            holding.add(path)
    return holding


def _read_one(
    torrent: _Torrent, holding: set[str], walk: _Walk
) -> tuple[str, tuple[_File, ...], UnknownLinks | None]:
    """The first place holding the data of `torrent`: where it is, its files,
    and why they are not its own when no place does."""
    failed: UnknownLinks | None = None
    for place in torrent.places:
        if _compared(place.path) in holding:
            failed = UnknownLinks.SHARED_FOLDER
            continue
        # Nothing is said of a torrent not judged: its files are only links.
        files, because = walk(
            place, None if torrent.because else torrent.on_disk
        )
        if because is None:
            return place.path, files, None
        if failed is None or because is not UnknownLinks.NOT_FOUND:
            failed = because
    return "", (), failed


def _read_all(
    torrents: list[_Torrent], walk: _Walk, reads: list[_Read]
) -> None:
    try:
        holding = _holding_others(torrents, walk)
    except TimeoutError:
        return
    roots: dict[str, int] = {}
    for torrent in torrents:
        path, files, failed = "", (), None
        # A torrent not judged is still read: its files are links too. Never
        # a rootless one, whose folder may hold a library.
        if not torrent.rootless:
            path, files, failed = _read_one(torrent, holding, walk)
        because = torrent.because or failed
        if torrent.rootless and because is None:
            because = UnknownLinks.SHARED_FOLDER
        reads.append(
            _Read(
                key=torrent.key,
                files=files,
                because=because,
                on_disk=torrent.on_disk,
                at=_compared(path),
                root=roots.setdefault(path, len(roots)),
                content=torrent.content,
            )
        )


def _two_contents(
    torrents: list[_Torrent], reads: list[_Read]
) -> set[TorrentKey]:
    """The torrents which share a place with one of another size, where more
    is held than any of them explains: two contents under one name, and no
    telling whose files are whose. Cross-seeds which differ by a small file
    are within what the largest has. A torrent with no place read is taken to
    be at any of its own."""
    read_at = {read.key: read.at for read in reads}
    # Once per folder read: the torrents of one share its files.
    folders = {read.root: read for read in reads if read.files}
    held: dict[str, int] = {}
    for read in folders.values():
        total = sum(file.size for file in read.files)
        held[read.at] = max(held.get(read.at, 0), total)
    sharing: dict[str, list[_Torrent]] = {}
    for torrent in torrents:
        if torrent.rootless:
            continue
        found = read_at.get(torrent.key)
        anywhere = [_compared(place.path) for place in torrent.places]
        for path in [found] if found else anywhere:
            sharing.setdefault(path, []).append(torrent)
    return {
        torrent.key
        for path, members in sharing.items()
        if any(member.size != members[0].size for member in members)
        and held.get(path, 0) > max(member.on_disk for member in members)
        for torrent in members
    }


def _read_disks(
    folders: list[tuple[tuple[str, str], _Place]],
    walk: _Walk,
    disks: dict[tuple[str, str], int],
) -> None:
    with contextlib.suppress(TimeoutError):
        for key, place in folders:
            walk.check_time()
            if (device := _device(place)) is not None:
                disks[key] = device


def _one_disk(
    torrents: list[_Torrent], reads: list[_Read]
) -> dict[TorrentKey, int]:
    """The device of each torrent whose files were all read and are on one.
    All is at least the bytes on disk, of a torrent which has some and is not
    being moved."""
    # Once per folder read: the torrents of one share its files.
    folders = {read.root: read for read in reads if read.files}
    found: dict[int, tuple[int, int]] = {}
    for root, read in folders.items():
        devices = {file.inode[0] for file in read.files}
        if len(devices) == 1:
            found[root] = devices.pop(), sum(file.size for file in read.files)
    on_disk = {t.key: t.on_disk for t in torrents if not t.moving}
    disks: dict[TorrentKey, int] = {}
    for read in reads:
        if read.files and read.root in found:
            device, held = found[read.root]
            if 0 < on_disk.get(read.key, 0) <= held:
                disks[read.key] = device
    return disks


def _judge(
    reads: list[_Read],
    complete: bool,
    mixed: set[TorrentKey],
    disks: Mapping[TorrentKey, int],
) -> tuple[dict[TorrentKey, TorrentLinks], frozenset[int]]:
    seen: dict[tuple[int, int], set[int]] = {}
    devices: set[int] = set()
    for read in reads:
        for file in read.files:
            seen.setdefault(file.inode, set()).add(file.entry)
            if file.links > 1:
                devices.add(file.inode[0])

    verdicts: dict[TorrentKey, TorrentLinks] = {}
    for read in reads:
        because = read.because
        if because is None and read.key in mixed:
            because = UnknownLinks.SHARED_FOLDER
        state = LinkState.UNKNOWN
        if because is None:
            largest = max((file.size for file in read.files), default=0)
            big = [f for f in read.files if f.size * BIG_FILE_SHARE >= largest]
            linked = sum(f.links > len(seen[f.inode]) for f in big)
            # A stranger in the folder may be large enough to leave a file
            # of the torrent out of the big ones.
            stranger = sum(f.size for f in read.files) > read.on_disk
            if any(f.inode[0] not in devices for f in big):
                because = UnknownLinks.NO_LINK_COUNTS
            elif (
                not linked
                and stranger
                and any(f.links > len(seen[f.inode]) for f in read.files)
            ):
                because = UnknownLinks.OTHER_DATA
            elif not linked:
                state = LinkState.NOT_LINKED
            elif not complete:
                # A torrent not yet read may be the other link.
                because = UnknownLinks.TIME_LIMIT
            else:
                state = (
                    LinkState.LINKED if linked == len(big) else LinkState.PARTLY
                )
        verdicts[read.key] = TorrentLinks(state, because, disks.get(read.key))
    return verdicts, frozenset(devices)


def scan_hardlinks(
    libraries: Iterable[LinkLibrary],
    *,
    time_limit: float = SCAN_TIME_LIMIT_SECONDS,
) -> HardlinkScan:
    """Read the files of every torrent of `libraries` and say, of each, which
    of its big files have a link outside all of them, and the disk they are
    on. Then the disk of each folder of `libraries`.

    Blocks for `time_limit` seconds at most: call it off the thread which
    draws. What the limit cuts short is unknown.
    """
    libraries = list(libraries)
    torrents = [
        _torrent(library.instance, library.path_map, item)
        for library in libraries
        for item in library.torrents
    ]
    folders = [
        ((library.instance, folder), place)
        for library in libraries
        for folder in library.folders
        if (place := _folder_place(folder, library.path_map)) is not None
    ]
    reads: list[_Read] = []
    disks: dict[tuple[str, str], int] = {}

    def look(walk: _Walk) -> None:
        _read_all(torrents, walk, reads)
        # Last: a folder which does not answer costs no torrent its links.
        _read_disks(folders, walk, disks)

    walk = _within(time_limit, look)
    done = list(reads)

    missing = {torrent.key for torrent in torrents}
    missing.difference_update(read.key for read in done)
    done += [_Read(key, because=UnknownLinks.TIME_LIMIT) for key in missing]
    complete = not walk.cut and not any(
        read.because is UnknownLinks.TIME_LIMIT for read in done
    )
    verdicts, devices = _judge(
        done,
        complete,
        _two_contents(torrents, done),
        _one_disk(torrents, done),
    )
    return HardlinkScan(
        torrents=verdicts,
        complete=complete,
        disks=dict(disks),
        _reads={read.key: read for read in done},
        _devices=devices,
    )


def reread_links(
    scan: HardlinkScan,
    chosen: Iterable[TorrentKey],
    *,
    removed: Iterable[TorrentKey] = (),
    time_limit: float = REREAD_TIME_LIMIT_SECONDS,
) -> HardlinkScan | None:
    """`scan` with the links of the files of `chosen` read again, by one
    `lstat` each and no folder listed. `None` when one of `chosen` was not
    read, or a file of one cannot be read or is no longer the one read. A
    file which one of `removed` names too may be gone, deleted with it: it
    stays as read.

    Blocks for `time_limit` seconds at most: call it off the thread which
    draws.
    """
    reads: dict[TorrentKey, _Read] = {}
    for name, torrent_hash in chosen:
        key = (name, torrent_hash.lower())
        read = scan._reads.get(key)
        if read is None or read.because is not None:
            return None
        reads[key] = read
    fresh: dict[TorrentKey, _Read] = {}
    deleted = {
        file.path
        for name, torrent_hash in removed
        if (read := scan._reads.get((name, torrent_hash.lower()))) is not None
        for file in read.files
    }

    def look(walk: _Walk) -> None:
        # The torrents of one folder name the same files: each is read once.
        links: dict[str, int] = {}
        for key, read in reads.items():
            files: list[_File] = []
            for file in read.files:
                if file.path not in links:
                    walk.check_time()
                    try:
                        found = os.lstat(file.path)
                    except FileNotFoundError:
                        if file.path not in deleted:
                            raise
                        links[file.path] = file.links
                    else:
                        if not (
                            stat.S_ISREG(found.st_mode)
                            and (found.st_dev, found.st_ino) == file.inode
                            and found.st_size == file.size
                        ):
                            return
                        links[file.path] = found.st_nlink
                files.append(replace(file, links=links[file.path]))
            fresh[key] = replace(read, files=tuple(files))

    try:
        _within(time_limit, look)
    except (OSError, ValueError):
        return None
    done = dict(fresh)
    if len(done) != len(reads):
        return None
    return replace(scan, _reads={**scan._reads, **done})


def _as_reported(folder: _Segments) -> str:
    head, *rest = folder
    if head.startswith("//"):
        return "\\\\" + "\\".join((head[2:], *rest))
    return f"{'' if head == '/' else head}/{'/'.join(rest)}"


def _holder(
    folder: _Segments, tops: Collection[_Segments], deepest: int
) -> _Segments | None:
    """The deepest of `tops`, by their folded parts, `deepest` at most, which
    holds `folder`."""
    folded = _folded(folder)
    for parts in range(min(len(folded), deepest), 0, -1):
        if (top := folded[:parts]) in tops:
            return top
    return None


def _told_disks(free_space: Iterable[DiskFreeSpace]) -> dict[_Segments, str]:
    """The folders of the disks the free space tells apart, by their folded
    parts."""
    told = [one for one in free_space if one.free_bytes is not None]
    # An older Web API gives the figure of the default folder alone.
    if len(told) < 2:
        return {}
    tops: dict[_Segments, DiskFreeSpace] = {}
    for one in (*free_space_by_disk(told), *told):
        if (folder := _server_segments(one.path)) is None:
            continue
        top = _holder(folder, tops, len(folder))
        # The name of a disk does not always hold every path of it.
        if top is None or len(free_space_by_disk((tops[top], one))) > 1:
            tops[_folded(folder)] = one
    return {parts: one.path for parts, one in tops.items()}


def _guessed_disks(
    folders: Collection[_Segments], used: Iterable[_Segments]
) -> dict[_Segments, str]:
    """The folders which hold `folders`, by their folded parts, when only
    their paths tell the disks: those side by side under the folder they
    share, or that one when they are many. qBittorrent also saves in `used`:
    nothing is mounted under a folder it saves in."""
    beside: dict[_Segments, dict[_Segments, _Segments]] = {}
    top: _Segments = ()
    for folder in sorted({*folders, *used}, key=_folded):
        if not top or _folded(folder[: len(top)]) != _folded(top):
            top = folder
        if folder in folders:
            # `/srv` and `/mnt` share nothing which can be found here.
            beside.setdefault(_folded(top)[:2], {})[_folded(top)] = top
    shared: dict[_Segments, str] = {}
    apart: dict[_Segments, str] = {}
    for held in beside.values():
        depth = len(os.path.commonprefix(list(held)))
        for folder in held.values():
            for tops, parts in ((shared, depth), (apart, depth + 1)):
                cut = folder[:parts]
                tops.setdefault(_folded(cut), _as_reported(cut))
    return shared if len(apart) > _FEW_FOLDERS else apart


def qbittorrent_folders(
    torrents: Iterable[Any],
    *,
    free_space: Sequence[DiskFreeSpace] = (),
    placed: Iterable[str] = (),
    missed: Callable[[list[Any]], bool] = lambda torrents: False,
) -> dict[str, list[Any]]:
    """The folders of qBittorrent to find here, one per disk, each with the
    torrents saved under it, those with the most torrents first.

    `free_space` is what `read_free_space` read: `free_space_by_disk` says
    which paths are on one disk. For the others, their paths alone do.
    `placed` are the folders a path map names: each is taken as it is, with
    all it holds. A disk told inside one is given too when `missed` says that
    none of its torrents is found here: the map does not say where it is.
    """
    saved: dict[_Segments, list[Any]] = {}
    for item in torrents:
        if segments := _server_segments(get_field_as_string(item, "save_path")):
            saved.setdefault(segments, []).append(item)
    named = {
        _folded(segments): path
        for path in placed
        if (segments := _server_segments(path)) is not None
    }
    used = filter(None, (_server_segments(one.path) for one in free_space))
    # Of every folder: a disk keeps its name once those beside it are placed.
    told = _told_disks(free_space)
    ranked = [
        (each, max(map(len, each), default=0))
        for each in (named, told, _guessed_disks(saved, used))
    ]
    found: dict[str, list[Any]] = {}
    inside: dict[str, list[Any]] = {}
    for folder, held in saved.items():
        holders = [(each[0], _holder(folder, *each)) for each in ranked]
        name = next(tops[top] for tops, top in holders if top)
        found.setdefault(name, []).extend(held)
        (_, place), (_, disk), _ = holders
        if place and disk and len(disk) > len(place):
            inside.setdefault(told[disk], []).extend(held)
    found |= {disk: held for disk, held in inside.items() if missed(held)}
    return dict(
        sorted(found.items(), key=lambda each: (-len(each[1]), each[0]))
    )


def holds_known_torrent(
    torrents: Iterable[Any],
    there: str,
    here: str,
    *,
    time_limit: float = SCAN_TIME_LIMIT_SECONDS,
) -> bool | None:
    """Whether at least one of `torrents`, saved under `there` by
    qBittorrent, is found with its data under the folder `here`. `None` when
    none is and `here` did not answer in time for all of them.

    Blocks for `time_limit` seconds at most. Raises `InvalidInputError` as
    `add_path_pair` does, which tells whether the pair can be saved.
    """
    add_path_pair("", "The path map", there, here)
    path_map = PathMap(((there, here),))
    candidates = [_torrent("", path_map, item) for item in torrents]
    found = threading.Event()

    def look(walk: _Walk) -> None:
        for torrent in candidates:
            if torrent.because is not None or torrent.rootless:
                continue
            for place in torrent.places:
                if place.base and walk(place, torrent.on_disk)[1] is None:
                    found.set()
                    return

    walk = _within(time_limit, look, folder=here)
    return found.is_set() if found.is_set() or walk.over else None

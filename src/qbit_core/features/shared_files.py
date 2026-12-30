"""Which files a delete with data may remove, and what that leaves in place.

qBittorrent deletes the files a torrent lists, whoever else seeds them. The
rule here leans one way: what cannot be proven unused is kept.
"""

from __future__ import annotations

import heapq
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, cast

from qbit_core.qbit.client import (
    classify_recoverable_qbit_failure,
    is_error_answer,
    is_unreadable_answer,
    send_once,
)
from qbit_core.qbit.fields import get_field_as_string, get_optional_field
from qbit_core.qbit.protocols import QbitTorrentContentReader
from qbit_core.shared.torrent_states import is_checking_state

__all__ = [
    "MAX_FILE_LIST_READS",
    "MAX_USED_BY",
    "DeleteFilesReport",
    "FileLists",
    "FreedEstimate",
    "SharedFiles",
    "SharedReason",
    "TorrentRef",
    "UnknownFreed",
    "bytes_on_disk",
    "bytes_selected",
    "estimate_freed_bytes",
    "estimate_freed_bytes_lent",
    "judge_delete_files",
    "judge_delete_files_lent",
    "judgement_basis",
]

# File lists one judgement may read; past it, the files are kept.
MAX_FILE_LIST_READS = 50
# Sharers named per torrent; the others are only counted.
MAX_USED_BY = 20

_Path = tuple[str, ...]

# A backslash may be part of a Linux name: a `..` next to one leads nowhere
# that can be relied on.
_BACKSLASH_PARENT = re.compile(r"\\\.\.(?:[\\/]|$)|(?:^|[\\/])\.\.\\")

# A listed name that leaves its folder: absolute, with a drive, or `..`.
_ESCAPING_NAME = re.compile(
    r"^(?:[\\/]|[A-Za-z]:)|(?:^|[\\/])\.\. *(?:[\\/]|$)"
)


class SharedReason(StrEnum):
    SHARED = "shared"
    UNPROVEN = "unproven"
    OWN_PATH_UNKNOWN = "own_path_unknown"


@dataclass(frozen=True)
class TorrentRef:
    hash: str
    name: str


@dataclass(frozen=True)
class SharedFiles:
    """One selected torrent whose files are, or may be, used by a torrent
    that stays: outside the selection, or selected and keeping its files.
    `used_by` names up to `MAX_USED_BY` of those torrents and
    `used_by_unnamed` counts the rest; both are empty only when the
    selected torrent's own path is unknown, when the library lists a
    missing or repeated hash, or when `leaves_folder`: its file list
    names a path that may leave its folder and nobody is known to use it."""

    hash: str
    name: str
    reason: SharedReason
    used_by: tuple[TorrentRef, ...] = ()
    used_by_unnamed: int = 0
    leaves_folder: bool = False


@dataclass(frozen=True)
class DeleteFilesReport:
    """`shared` lists the selected torrents whose files others use or may.

    The byte counts are `None` when unknown, never `0`. `freed_bytes`
    ignores hardlinks; `freed_is_minimum` says it may be higher.
    `pathless` lists the outside torrents without a path when they are
    why files are kept; `read_limit_reached` says files are kept while
    more than `MAX_FILE_LIST_READS` lists were needed.

    `selected_bytes` less `freed_bytes` is `kept_bytes`,
    `not_downloaded_bytes`, `counted_once_bytes` and `hardlinked_bytes`
    together. Only a reader of hardlinks sets the last one, when it lowers
    `freed_bytes`.
    """

    shared: tuple[SharedFiles, ...] = ()
    selected_bytes: int | None = 0
    freed_bytes: int | None = 0
    freed_is_minimum: bool = False
    pathless: tuple[TorrentRef, ...] = ()
    read_limit_reached: bool = False
    # The size of the selected torrents that keep their files.
    kept_bytes: int | None = 0
    # What the others hold on disk, each counted whole.
    deleted_on_disk_bytes: int | None = 0
    # What hardlinks keep of it: linked elsewhere, or counted once.
    hardlinked_bytes: int = 0

    def disproved_by(self, freed: int | None) -> bool:
        """Whether `freed`, found on the disk, is more than a figure given as
        exact here, which then is not one: the listing counts once two folders
        whose names differ only by case."""
        if self.freed_is_minimum or freed is None or self.freed_bytes is None:
            return False
        return freed > self.freed_bytes

    @property
    def counted_once_bytes(self) -> int | None:
        """What several deleted torrents each hold and is freed once."""
        on_disk, freed = self.deleted_on_disk_bytes, self.freed_bytes
        if self.freed_is_minimum or on_disk is None or freed is None:
            return None
        return on_disk - freed - self.hardlinked_bytes

    @property
    def not_downloaded_bytes(self) -> int | None:
        """What the deleted torrents have yet to download."""
        selected, kept = self.selected_bytes, self.kept_bytes
        on_disk = self.deleted_on_disk_bytes
        if self.freed_is_minimum or self.freed_bytes is None:
            return None
        if selected is None or kept is None or on_disk is None:
            return None
        return max(selected - kept - on_disk, 0)


class UnknownFreed(StrEnum):
    """Why the space a delete would free is unknown."""

    NO_PATH = "no_path"
    FILE_LIST = "file_list"
    SIZE_ON_DISK = "size_on_disk"
    LISTING = "listing"


@dataclass(frozen=True)
class FreedEstimate:
    """Bytes a delete with data of each torrent alone would free, keyed by
    lowercase hash: `0` when others use its files, `None` when unknown.

    `at_least` holds the torrents that may free more,
    `unknown_because` says why each `None` is one, and `shared` tells a
    `0` owed to others from one with nothing on disk.
    """

    freed: dict[str, int | None]
    at_least: frozenset[str] = frozenset()
    unknown_because: Mapping[str, UnknownFreed] = field(default_factory=dict)
    shared: frozenset[str] = frozenset()


@dataclass(frozen=True)
class _Entry:
    key: str
    ref: TorrentRef
    path: _Path | None
    # The content path as reported, even when `path` cannot rely on it.
    reported: _Path | None
    rootless: bool
    size: int | None
    on_disk: int | None
    # Deselected files may be on disk beyond what `on_disk` counts.
    partial: bool


def _segments(path: str) -> _Path:
    """Compare paths leaning towards "same": either separator, any case,
    any Unicode form, the trailing dots and spaces Windows ignores, its
    long path prefix, and the incomplete-file suffix."""
    caseless = unicodedata.normalize("NFD", path).casefold()
    folded = unicodedata.normalize("NFC", caseless).replace("\\", "/")
    folded = folded.removeprefix("//?/unc").removeprefix("//?/")
    parts: list[str] = []
    for part in folded.split("/"):
        if part.rstrip(" ") == "..":
            del parts[-1:]
        elif name := part.rstrip(". ").removesuffix(".!qb").rstrip(". "):
            parts.append(name)
    return tuple(parts)


def _text(item: Any, field_name: str) -> str | None:
    value = get_optional_field(item, field_name)
    return value if isinstance(value, str) and value else None


def _count(item: Any, field_name: str) -> int | None:
    value = get_optional_field(item, field_name)
    return value if type(value) is int and value >= 0 else None


def bytes_selected(item: Any) -> int | None:
    """The size of one listed torrent's selected files, `None` when unknown."""
    return _count(item, "size")


def bytes_on_disk(item: Any) -> int | None:
    """The downloaded bytes of one listed torrent that are on disk, `None`
    when its files are missing or a check has not seen them all yet."""
    state = _text(item, "state")
    on_disk = None if state == "missingFiles" else _count(item, "completed")
    # A check counts `completed` up from nothing until it has seen every piece.
    if on_disk is not None and state and is_checking_state(state):
        size = _count(item, "size")
        if size is None or on_disk < size:
            return None
    return on_disk


def _entry(item: Any) -> _Entry:
    torrent_hash = get_field_as_string(item, "hash")
    state = _text(item, "state")
    content = _text(item, "content_path")
    if content is not None and _BACKSLASH_PARENT.search(content):
        content = None
    # A torrent being moved reports a path its files may have left, and one
    # without a state may be.
    reported = None if content is None else _segments(content)
    path = None if state is None or state == "moving" else reported
    folders = (_text(item, "save_path"), _text(item, "download_path"))
    size = bytes_selected(item)
    total_size = _count(item, "total_size")
    on_disk = bytes_on_disk(item)
    return _Entry(
        key=torrent_hash.lower(),
        ref=TorrentRef(torrent_hash, get_field_as_string(item, "name")),
        path=path,
        reported=reported,
        # No root folder: the content path is the whole download folder.
        rootless=path in {_segments(folder) for folder in folders if folder},
        size=size,
        on_disk=on_disk,
        partial=(
            size is not None and total_size is not None and total_size > size
        ),
    )


class _Index:
    """Claimed paths, answering which torrents hold, or sit under, one."""

    def __init__(self) -> None:
        self.exact: dict[_Path, set[str]] = {}
        self.below: dict[_Path, set[str]] = {}

    def add(self, key: str, paths: Iterable[_Path]) -> None:
        for path in paths:
            self.exact.setdefault(path, set()).add(key)
            for end in range(len(path)):
                self.below.setdefault(path[:end], set()).add(key)

    def overlapping(self, paths: Iterable[_Path]) -> Iterator[set[str]]:
        for path in paths:
            yield self.below.get(path, set())
            for end in range(len(path) + 1):
                yield self.exact.get(path[:end], set())


def _ancestors(path: _Path) -> Iterator[_Path]:
    return (path[:end] for end in range(len(path)))


def _needing_file_list(
    selected: Sequence[_Entry], outside: Sequence[_Entry]
) -> list[_Entry]:
    """The torrents whose content path is too wide to decide on: a
    download folder with another torrent's files somewhere in it."""
    reached: Counter[_Path] = Counter()
    by_selection: set[_Path] = set()
    for entry in (*selected, *outside):
        if entry.path is not None:
            reached.update((*_ancestors(entry.path), entry.path))
    for entry in selected:
        if entry.path is not None:
            by_selection.update((*_ancestors(entry.path), entry.path))

    folders = {e.path for e in (*selected, *outside) if e.rootless}
    selected_folders = {e.path for e in selected if e.rootless}

    needed = [
        entry
        for entry in outside
        if entry.rootless
        and entry.path is not None
        and (
            entry.path in by_selection
            or any(p in selected_folders for p in _ancestors(entry.path))
        )
    ]
    needed.extend(
        entry
        for entry in selected
        if entry.rootless
        and entry.path is not None
        and (
            reached[entry.path] > 1
            or any(p in folders for p in _ancestors(entry.path))
        )
    )
    return needed


def _target(base: _Path, name: str) -> _Path:
    """Where a listed name that leaves its folder points."""
    if not name.startswith(("/", "\\")) and name[1:2] != ":":
        return _segments("/".join((*base, name)))
    target = _segments(name)
    # A rooted name without a drive stays on the drive of its folder.
    rooted = name[:1] in ("/", "\\") and name[1:2] not in ("/", "\\")
    if rooted and base and base[0].endswith(":"):
        return base[:1] + target
    return target


def _listed_paths(
    client: QbitTorrentContentReader, entry: _Entry, base: _Path
) -> tuple[tuple[_Path, ...] | None, tuple[_Path, ...]]:
    """The paths `entry` lists, `None` when its list cannot be relied on,
    and where the names that leave its folder point."""
    try:
        files = list(client.torrents_files(torrent_hash=entry.ref.hash))
    except Exception:  # noqa: BLE001 - an unreadable list keeps the files
        return None, ()
    names = [_text(file, "name") for file in files]
    leaving = tuple(
        _target(base, name)
        for name in names
        if name and _ESCAPING_NAME.search(name)
    )
    if leaving or not names or None in names:
        return None, leaving
    listed = tuple(base + _segments(name) for name in names if name)
    # A root folder named like the download folder reads as no root folder,
    # and its names would then be joined one folder too low.
    if base and all(path[len(base) :][:1] == base[-1:] for path in listed):
        return None, ()
    return listed, ()


def _indistinct(listing: Sequence[_Entry]) -> bool:
    """Whether a missing or repeated hash leaves a torrent hidden."""
    keys = {entry.key for entry in listing}
    return "" in keys or len(keys) < len(listing)


def _claims(
    client: QbitTorrentContentReader,
    selected: Sequence[_Entry],
    outside: Sequence[_Entry],
) -> tuple[dict[str, tuple[_Path, ...]], set[str], set[str], bool]:
    """The paths each torrent claims, those claiming a whole folder because
    their file list could not be relied on, those among them whose list
    leaves that folder, and whether the read limit left some unread."""
    claims: dict[str, tuple[_Path, ...]] = {
        entry.key: (entry.path,)
        for entry in (*selected, *outside)
        if entry.path is not None
    }
    unread: set[str] = set()
    leaving_folder: set[str] = set()
    needed = _needing_file_list(selected, outside)
    for reads, entry in enumerate(needed):
        assert entry.path is not None
        listed, leaving = (
            _listed_paths(client, entry, entry.path)
            if reads < MAX_FILE_LIST_READS
            else (None, ())
        )
        if listed is None:
            unread.add(entry.key)
        else:
            claims[entry.key] = listed
        if leaving:
            leaving_folder.add(entry.key)
            claims[entry.key] += leaving
    over_limit = len(needed) > MAX_FILE_LIST_READS
    return claims, unread, leaving_folder, over_limit


class _Sharers:
    """Name and count the union of index sets. The large sets are merged
    once per combination, so a crowded folder is not walked again for each
    torrent reaching it."""

    def __init__(self) -> None:
        self._merged: dict[frozenset[int], tuple[set[str], list[str]]] = {}

    def __call__(self, found: Sequence[set[str]]) -> tuple[list[str], int]:
        sets = {id(keys): keys for keys in found}
        large = frozenset(
            key for key, keys in sets.items() if len(keys) > MAX_USED_BY
        )
        if large not in self._merged:
            merged = set[str]().union(*(sets[key] for key in large))
            first = heapq.nsmallest(MAX_USED_BY, merged)
            self._merged[large] = merged, first
        merged, first = self._merged[large]
        small = (keys for key, keys in sets.items() if key not in large)
        others = set[str]().union(*small) - merged
        named = heapq.nsmallest(MAX_USED_BY, (*first, *others))
        return named, len(merged) + len(others)


def _shared_with_outside(
    selected: Sequence[_Entry],
    outside: Sequence[_Entry],
    claims: Mapping[str, tuple[_Path, ...]],
    unread: set[str],
) -> tuple[dict[str, SharedFiles], bool]:
    """The selected torrents to keep, and whether a torrent without a path
    is one of the reasons."""
    if not outside:
        return {}, False
    proven, unproven = _Index(), _Index()
    for entry in outside:
        index = unproven if entry.key in unread else proven
        index.add(entry.key, claims.get(entry.key, ()))
    refs = {entry.key: entry.ref for entry in outside}
    pathless = {entry.key for entry in outside if entry.path is None}

    sharers = _Sharers()
    blocked = False
    shared: dict[str, SharedFiles] = {}
    for entry in selected:
        if entry.path is None:
            shared[entry.key] = SharedFiles(
                entry.ref.hash,
                entry.ref.name,
                SharedReason.OWN_PATH_UNKNOWN,
            )
            continue
        paths = claims[entry.key]
        found = [keys for keys in proven.overlapping(paths) if keys]
        reason = SharedReason.SHARED
        if not found or entry.key in unread:
            found += [keys for keys in unproven.overlapping(paths) if keys]
            if pathless:
                found.append(pathless)
                blocked = True
            if not found:
                continue
            reason = SharedReason.UNPROVEN
        named, count = sharers(found)
        shared[entry.key] = SharedFiles(
            hash=entry.ref.hash,
            name=entry.ref.name,
            reason=reason,
            used_by=tuple(refs[key] for key in named),
            used_by_unnamed=count - len(named),
        )
    return shared, blocked


def _spread_kept(
    selected: Sequence[_Entry],
    shared: dict[str, SharedFiles],
    claims: Mapping[str, tuple[_Path, ...]],
    unread: set[str],
) -> None:
    """A torrent that keeps its files protects them from the rest of the
    selection too. Each selected torrent leaves the waiting index once, and
    is described once every keeper is known."""
    by_key = {entry.key: entry for entry in selected}
    waiting = _Index()
    for entry in selected:
        if entry.key not in shared:
            waiting.add(entry.key, claims.get(entry.key, ()))

    proven, unproven = _Index(), _Index()
    reached: dict[str, _Entry] = {}
    keepers = [entry for entry in selected if entry.key in shared]
    while keepers:
        keeper = keepers.pop()
        reported = () if keeper.reported is None else (keeper.reported,)
        paths = claims.get(keeper.key, reported)
        sound = keeper.path is not None and keeper.key not in unread
        (proven if sound else unproven).add(keeper.key, paths)
        for found in waiting.overlapping(paths):
            while found:
                key = found.pop()
                if key not in reached:
                    reached[key] = by_key[key]
                    keepers.append(by_key[key])

    sharers = _Sharers()
    for key, entry in reached.items():
        found = [keys for keys in proven.overlapping(claims[key]) if keys]
        reason = SharedReason.SHARED
        if key in unread or not _others(found, key):
            found += (k for k in unproven.overlapping(claims[key]) if k)
            reason = SharedReason.UNPROVEN
        named, count = sharers(found)
        used_by = tuple(by_key[other].ref for other in named if other != key)
        others = count - any(key in keys for keys in found)
        shared[key] = SharedFiles(
            hash=entry.ref.hash,
            name=entry.ref.name,
            reason=reason,
            used_by=used_by,
            used_by_unnamed=others - len(used_by),
        )


def _freed(
    deleted: Sequence[_Entry], claims: Mapping[str, tuple[_Path, ...]]
) -> tuple[int | None, bool]:
    """`(bytes, is_minimum)`: torrents whose files overlap count once,
    for the largest of them."""
    parent = {entry.key: entry.key for entry in deleted}

    def root(key: str) -> str:
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    owner: dict[_Path, str] = {}
    for entry in deleted:
        for path in claims.get(entry.key, ()):
            owner.setdefault(path, entry.key)
    for entry in deleted:
        for path in claims.get(entry.key, ()):
            for end in range(len(path) + 1):
                if (other := owner.get(path[:end])) is not None:
                    parent[root(entry.key)] = root(other)

    groups: dict[str, list[_Entry]] = {}
    for entry in deleted:
        groups.setdefault(root(entry.key), []).append(entry)

    total: int | None = 0 if not deleted else None
    minimum = False
    for members in groups.values():
        # Without a path, two torrents might be the same files twice.
        sizes = [e.on_disk for e in members if e.path is not None]
        known = [size for size in sizes if size is not None]
        if known:
            total = (total or 0) + max(known)
        if (
            len(known) < len(members)
            or any(e.partial for e in members)
            or len({(claims[e.key], e.on_disk) for e in members}) > 1
        ):
            minimum = True
    return total, minimum and total is not None


def _sum_all(values: Iterable[int | None]) -> int | None:
    """The sum, `None` when one of the values is unknown."""
    total = 0
    for value in values:
        if value is None:
            return None
        total += value
    return total


def _others(found: Iterable[set[str]], key: str) -> bool:
    return any(len(keys) > 1 or (keys and key not in keys) for keys in found)


def estimate_freed_bytes(
    client: QbitTorrentContentReader,
) -> FreedEstimate:
    """Estimate what a delete with data of each torrent alone would free.

    Reads the library once, then at most `MAX_FILE_LIST_READS` file lists.
    """
    return _estimate(client, [_entry(item) for item in client.torrents_info()])


def _estimate(
    client: QbitTorrentContentReader, entries: Sequence[_Entry]
) -> FreedEstimate:
    if _indistinct(entries):
        return FreedEstimate(
            freed={entry.key: None for entry in entries},
            unknown_because={
                entry.key: UnknownFreed.LISTING for entry in entries
            },
        )
    # By hash, so that past the read limit two listings in another order
    # leave the same lists unread.
    claims, unread, leaving_folder, _ = _claims(
        client, sorted(entries, key=lambda entry: entry.key), ()
    )
    proven, unproven = _Index(), _Index()
    pathless: set[str] = set()
    for entry in entries:
        if entry.path is None:
            pathless.add(entry.key)
        index = unproven if entry.key in unread else proven
        index.add(entry.key, claims.get(entry.key, ()))

    freed: dict[str, int | None] = {}
    at_least: set[str] = set()
    because: dict[str, UnknownFreed] = {}
    shared: set[str] = set()
    for entry in entries:
        paths = claims.get(entry.key, ())
        if entry.path is None or _others((pathless,), entry.key):
            unknown = UnknownFreed.NO_PATH
        else:
            unknown = UnknownFreed.FILE_LIST
        if entry.path is not None and entry.key not in unread:
            if _others(proven.overlapping(paths), entry.key):
                freed[entry.key] = 0
                shared.add(entry.key)
                continue
        if (
            entry.path is None
            or entry.key in leaving_folder
            or _others((pathless, *proven.overlapping(paths)), entry.key)
            or _others(unproven.overlapping(paths), entry.key)
        ):
            freed[entry.key] = None
            because[entry.key] = unknown
            continue
        freed[entry.key] = entry.on_disk
        if entry.on_disk is None:
            because[entry.key] = UnknownFreed.SIZE_ON_DISK
        elif entry.partial:
            at_least.add(entry.key)
    return FreedEstimate(freed, frozenset(at_least), because, frozenset(shared))


class _LentFileReads:
    """The file lists `judge_delete_files` reads, each lent the client for
    itself alone. Once one gets no answer or is refused, or once `lend`
    raises, no other is sent: `stopped` says why, and `unlent` is what
    `lend` raised."""

    def __init__(self, lend: Callable[[], AbstractContextManager[Any]]) -> None:
        self._lend = lend
        self.stopped: Exception | None = None
        self.unlent: Exception | None = None

    def torrents_files(self, torrent_hash: str) -> list[Any]:
        if self.stopped is not None:
            raise self.stopped
        lent = False
        try:
            with self._lend() as client:
                lent = True
                with send_once(client):
                    return list(
                        client.torrents_files(torrent_hash=torrent_hash)
                    )
        except Exception as error:
            if not lent:
                self.stopped = self.unlent = error
                raise
            # Sent once, a 5xx or a cut connection comes wrapped.
            cause = error.__cause__
            if not isinstance(cause, Exception):
                cause = error
            failure = classify_recoverable_qbit_failure(cause)
            answered = is_error_answer(cause) or is_unreadable_answer(cause)
            if failure is not None and not (
                failure.code == "qbittorrent_unavailable" and answered
            ):
                self.stopped = cause
            raise


#: Per torrent hash, what its file list was asked about, what it answered,
#: `None` for an error, when to ask again and when it was asked.
FileLists = dict[str, tuple[object, list[Any] | None, float, float]]


class _KeptFileReads:
    """The reads of `files`, each answer kept in `kept` and asked again once
    the content path or the total size of its torrent changed, or once the
    answer is `keep_for` old: a file renamed changes neither. Once `files`
    stopped, an answer stands until it is older than `keep_for`."""

    def __init__(
        self,
        files: _LentFileReads,
        library: list[Any],
        kept: FileLists,
        now: float,
        keep_for: float,
    ) -> None:
        self._files, self._kept = files, kept
        self._now, self._keep_for = now, keep_for
        self._answers = 0
        self._asked = {
            get_field_as_string(item, "hash"): (
                _text(item, "content_path"),
                _count(item, "total_size"),
            )
            for item in library
        }

    def torrents_files(self, torrent_hash: str) -> list[Any]:
        asked = self._asked[torrent_hash]
        held = self._kept.get(torrent_hash)
        if (
            held is None
            or held[0] != asked
            or (held[2] <= self._now and self._files.stopped is None)
        ):
            sent = self._files.stopped is None
            try:
                listed = self._files.torrents_files(torrent_hash)
            except Exception:
                # Kept even without an answer: the next listing asks the
                # others first.
                if sent and self._files.unlent is None:
                    self._keep(torrent_hash, asked, None)
                raise
            held = self._keep(torrent_hash, asked, listed)
        if held[1] is None or self._now - held[3] > self._keep_for:
            raise LookupError(torrent_hash)
        return held[1]

    def _keep(
        self, torrent_hash: str, asked: object, listed: list[Any] | None
    ) -> tuple[object, list[Any] | None, float, float]:
        # Lists read together age apart, over the second half of `keep_for`,
        # so that they are not all asked again at once.
        early = self._answers / (2 * MAX_FILE_LIST_READS)
        self._answers += 1
        due = self._now + self._keep_for * (1 - early)
        held = self._kept[torrent_hash] = asked, listed, due, self._now
        return held


def estimate_freed_bytes_lent(
    lend: Callable[[], AbstractContextManager[Any]],
    library: Iterable[Any],
    kept: FileLists,
    *,
    now: float,
    keep_for: float,
) -> FreedEstimate:
    """`estimate_freed_bytes` of a listing already held, for a caller which
    asks again at each listing: `kept` spares each file list read less than
    `keep_for` seconds before `now`, a monotonic time, and each other is lent
    a client as in `judge_delete_files_lent`. A list which fails leaves
    unknown its torrent and those it decides: only what `lend` raised is
    raised."""
    listed = list(library)
    files = _LentFileReads(lend)
    reads = _KeptFileReads(files, listed, kept, now, keep_for)
    estimate = _estimate(
        cast(QbitTorrentContentReader, reads),
        [_entry(item) for item in listed],
    )
    if files.unlent is not None:
        raise files.unlent
    return estimate


def judge_delete_files_lent(
    lend: Callable[[], AbstractContextManager[Any]],
    library: Iterable[Any],
    selected_hashes: Iterable[str],
) -> DeleteFilesReport:
    """`judge_delete_files`, each file list lent a client from `lend` for
    itself alone, so that other reads go out between two. A list that gets
    no answer or is refused, and whatever `lend` raises, ends the reads and
    is raised."""
    files = _LentFileReads(lend)
    report = judge_delete_files(
        cast(QbitTorrentContentReader, files), library, selected_hashes
    )
    if files.stopped is not None:
        raise files.stopped
    return report


def judgement_basis(
    library: Iterable[Any], selected_hashes: Iterable[str]
) -> object:
    """What of `library` a `judge_delete_files` of `selected_hashes` rests
    on. While it compares equal, a caller may keep the report it has: of the
    other torrents, only where their files are counts, not how far they got.
    """
    selected = {value.lower() for value in selected_hashes}
    facts: list[object] = []
    for item in library:
        torrent_hash = get_field_as_string(item, "hash")
        if torrent_hash.lower() in selected:
            facts.append(_entry(item))
            continue
        facts.append(
            (
                torrent_hash,
                get_field_as_string(item, "name"),
                _text(item, "content_path"),
                _text(item, "save_path"),
                _text(item, "download_path"),
                _text(item, "state") in (None, "moving"),
            )
        )
    return len(facts), frozenset(facts)


def judge_delete_files(
    client: QbitTorrentContentReader,
    library: Iterable[Any],
    selected_hashes: Iterable[str],
    *,
    delete_shared_files: bool = False,
    already_kept: Sequence[SharedFiles] = (),
) -> DeleteFilesReport:
    """Judge a delete with data against the whole `library` listing.

    Reads at most `MAX_FILE_LIST_READS` file lists, only for torrents
    without a root folder that the decision depends on. A selected torrent
    absent from `library`, and every one in `already_kept`, stays listed.
    """
    listing = [_entry(item) for item in library]
    indistinct = _indistinct(listing)
    entries = {entry.key: entry for entry in listing}
    wanted = dict.fromkeys(value.lower() for value in selected_hashes)
    selected = [entries[key] for key in wanted if key in entries]
    outside = [entry for key, entry in entries.items() if key not in wanted]
    claims, unread, leaving_folder, over_limit = _claims(
        client, selected, outside
    )

    blocked = False
    if indistinct:
        shared = {
            entry.key: SharedFiles(
                entry.ref.hash, entry.ref.name, SharedReason.UNPROVEN
            )
            for entry in selected
        }
    else:
        shared, blocked = _shared_with_outside(
            selected, outside, claims, unread
        )
        for entry in selected:
            if entry.key in leaving_folder and entry.key not in shared:
                shared[entry.key] = SharedFiles(
                    entry.ref.hash,
                    entry.ref.name,
                    SharedReason.UNPROVEN,
                    leaves_folder=True,
                )
    for key in wanted:
        if key not in entries:
            shared[key] = SharedFiles(key, key, SharedReason.OWN_PATH_UNKNOWN)
    for previous in already_kept:
        shared.setdefault(previous.hash.lower(), previous)
    if not delete_shared_files:
        _spread_kept(selected, shared, claims, unread)

    deleted = [
        entry
        for entry in selected
        if delete_shared_files or entry.key not in shared
    ]
    freed, minimum = _freed(deleted, claims)
    if indistinct and deleted:
        freed, minimum = None, False
    kept = (
        []
        if delete_shared_files
        else [entry for entry in selected if entry.key in shared]
    )
    all_listed = len(selected) == len(wanted)
    return DeleteFilesReport(
        shared=tuple(shared[key] for key in wanted if key in shared),
        selected_bytes=(
            _sum_all(entry.size for entry in selected) if all_listed else None
        ),
        kept_bytes=(
            _sum_all(entry.size for entry in kept) if all_listed else None
        ),
        deleted_on_disk_bytes=_sum_all(entry.on_disk for entry in deleted),
        freed_bytes=freed,
        freed_is_minimum=minimum,
        pathless=(
            tuple(entry.ref for entry in outside if entry.path is None)
            if blocked
            else ()
        ),
        read_limit_reached=(
            over_limit
            and not indistinct
            and any(
                entry.reason is SharedReason.UNPROVEN
                for entry in shared.values()
            )
        ),
    )

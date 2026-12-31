"""What fills the disks: by save path, then category folder, then torrent,
and the free space left under each path.

qBittorrent reports no mount point, so a disk here is one distinct save
path as reported: two paths are never merged, even when they may share a
disk, but by `free_space_by_disk` and `free_space_of`. Nor does it report a
total size.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from functools import partial
from typing import Any

from packaging.version import InvalidVersion, Version

from qbit_core.features.shared_files import bytes_on_disk, bytes_selected
from qbit_core.qbit.client import (
    classify_recoverable_qbit_failure,
    is_error_answer,
    is_failed_login,
    is_unreadable_answer,
    send_once,
)
from qbit_core.qbit.fields import get_field_as_string
from qbit_core.qbit.protocols import QbitDiskSpaceReader
from qbit_core.shared.torrent_states import (
    TorrentStateGroup,
    build_torrent_snapshot,
)

__all__ = [
    "FREE_SPACE_SECONDS",
    "MAX_FREE_SPACE_READS",
    "DiskFreeSpace",
    "SpaceDisk",
    "SpaceFolder",
    "SpaceRest",
    "SpaceTorrent",
    "SpaceUsage",
    "build_space_usage",
    "disk_path",
    "free_space_by_disk",
    "free_space_of",
    "read_free_space",
    "read_free_space_lent",
    "split_smallest",
    "unread_paths",
]

_FREE_SPACE_AT_PATH_VERSION = Version("2.15.2")
# A save path per torrent would otherwise mean a call per torrent.
MAX_FREE_SPACE_READS = 32
#: How long a surface that refreshes shows the figures it read.
FREE_SPACE_SECONDS = 300.0
#: What may be written to a disk, or freed on it, while its paths are read.
_DRIFT = 256 * 1024**2
#: The widest folder of a path that may be a disk: a drive, a network share,
#: or a first folder, as `/` holds them all.
_TOP = re.compile(r"[A-Za-z]:[/\\]|\\\\[^/\\]+\\[^/\\]+|/[^/]+")
_CUTS = {True: re.compile("/"), False: re.compile(r"[/\\]")}


@dataclass(frozen=True)
class DiskFreeSpace:
    """The free space under one save path, `None` when qBittorrent does not
    say. `over_limit`: it was not asked, the path being past
    `MAX_FREE_SPACE_READS`."""

    path: str
    free_bytes: int | None
    over_limit: bool = False


@dataclass(frozen=True)
class SpaceTorrent:
    """One torrent in the tree. `size` is its selected files, `on_disk` what
    of them is downloaded and present; each is `None` when unknown. The
    other fields read as `TorrentSnapshot`'s."""

    hash: str
    name: str
    state: str
    state_group: TorrentStateGroup
    size: int | None
    on_disk: int | None
    progress: float
    download_rate: int
    upload_rate: int


@dataclass(frozen=True)
class SpaceRest:
    """The torrents of a folder grouped because they are small or of unknown
    size; `hashes` selects them all."""

    count: int
    size: int | None
    on_disk: int | None
    on_disk_unknown: int
    hashes: tuple[str, ...]


@dataclass(frozen=True)
class SpaceFolder:
    """The torrents of one category under a save path (`""`: no category),
    largest on disk first, unknown last.

    Totals add the known figures and are `None` when none is known;
    `on_disk_unknown` counts what `on_disk` leaves out. Files shared by
    several torrents are counted once per torrent.
    """

    name: str
    size: int | None
    on_disk: int | None
    on_disk_unknown: int
    torrents: tuple[SpaceTorrent, ...]


@dataclass(frozen=True)
class SpaceDisk:
    """One distinct save path (`None`: not reported) and its folders,
    largest first. Totals read as `SpaceFolder`'s."""

    path: str | None
    size: int | None
    on_disk: int | None
    on_disk_unknown: int
    folders: tuple[SpaceFolder, ...]


@dataclass(frozen=True)
class SpaceUsage:
    """The whole library, its disks largest first.

    Totals read as `SpaceFolder`'s: files shared by several torrents, as
    cross-seeds are, count once per torrent, so a total can exceed what the
    disks hold.
    """

    size: int | None
    on_disk: int | None
    on_disk_unknown: int
    disks: tuple[SpaceDisk, ...]


def disk_path(torrent: Any) -> str | None:
    """The save path a listed torrent counts under, without a trailing
    separator unless it is a root, or `None` when it reports none."""
    return _trimmed(get_field_as_string(torrent, "save_path"))


def unread_paths(
    torrents: Iterable[Any], read: Iterable[DiskFreeSpace]
) -> set[str]:
    """The save paths `torrents` use and `read` does not hold: a surface that
    keeps its figures for `FREE_SPACE_SECONDS` asks for these at once."""
    used = {path for path in map(disk_path, torrents) if path}
    return used - {disk.path for disk in read}


def _trimmed(path: str) -> str | None:
    trimmed = path.rstrip("/\\")
    # `C:` alone would be the current folder of the drive, not its root.
    if len(trimmed) == 2 and trimmed[0].isalpha() and trimmed[1] == ":":
        return path[:3]
    return trimmed or path[:1] or None


def _folders(path: str) -> list[str]:
    """The folders that hold `path`, the widest first, then `path`."""
    top = _TOP.match(path)
    if top is None or top.group() == path:
        return [path]
    cuts = _CUTS[path.startswith("/")].finditer(path, top.end() + 1)
    return [top.group(), *(path[: cut.start()] for cut in cuts), path]


def _in_turn(paths: Iterable[str]) -> list[str]:
    """`paths` in an order where, at every level, each folder has one before
    any has two."""
    order = sorted(paths)
    folders = {path: _folders(path) for path in order}
    for level in reversed(range(max(map(len, folders.values()), default=0))):
        seen: Counter[str] = Counter()
        turns = {}
        for path in order:
            held_by = folders[path]
            folder = held_by[min(level, len(held_by) - 1)]
            turns[path] = seen[folder]
            seen[folder] += 1
        order.sort(key=turns.__getitem__)
    return order


def reads_any_path(api_version: str | None) -> bool:
    """Whether the server gives the free space of a path it is asked for,
    and not of the default one alone."""
    try:
        return Version(api_version or "") >= _FREE_SPACE_AT_PATH_VERSION
    except InvalidVersion:
        return False


def _free_bytes(answer: object) -> int | None:
    """`None` for no answer and for the negative one meaning unknown."""
    return answer if isinstance(answer, int) and answer >= 0 else None


def _ask[Answer](
    client: QbitDiskSpaceReader,
    read: Callable[[], Answer],
) -> tuple[Answer | None, bool]:
    """`(answer, go_on)`. A request qBittorrent answered with an error, or
    unreadably, has no answer; one it did not answer also ends the reads, and
    so does a login that failed. A refused credential and a defect are
    raised."""
    try:
        # Sent again, a request that got no answer would be waited for twice.
        with send_once(client):
            return read(), True
    except Exception as error:
        # Sent once, a 5xx or a cut connection comes wrapped in an
        # `APIError`: its cause is judged.
        cause = error.__cause__
        if isinstance(cause, UnicodeError):
            # Never sent: this path costs its own figure alone.
            return None, True
        if not isinstance(cause, Exception):
            cause = error
        failure = classify_recoverable_qbit_failure(cause)
        if failure is None or failure.code != "qbittorrent_unavailable":
            raise cause from cause.__cause__
        go_on = is_error_answer(cause) or is_unreadable_answer(cause)
        # The login's mark is on what it raised, not on the cause of it.
        return None, go_on and not is_failed_login(error)


def read_free_space(
    client: QbitDiskSpaceReader,
    torrents: Iterable[Any],
    *,
    api_version: str | None,
    default_path_free: int | None,
) -> tuple[DiskFreeSpace, ...]:
    """The free space of the default save path, first, then of each other
    path `torrents` use, in path order, those past the limit last.

    One `app_default_save_path()`. From Web API 2.15.2, one
    `app_get_free_space_at_path()` per path, for `MAX_FREE_SPACE_READS` only,
    shared between the folders the paths are in. Before it, qBittorrent
    reports the default path's alone: `default_path_free`, the
    `free_space_on_disk` of the sync data.

    A failed read leaves its figure unknown, and without the default path
    the others are still listed. Once a request gets no answer, or a new
    login fails, no other is sent. A refused credential is raised. A failed
    request is never sent again (see `send_once`).
    """
    return read_free_space_lent(
        lambda: nullcontext(client),
        torrents,
        api_version=api_version,
        default_path_free=default_path_free,
    )


def read_free_space_lent(
    lend: Callable[[], AbstractContextManager[QbitDiskSpaceReader]],
    torrents: Iterable[Any],
    *,
    api_version: str | None,
    default_path_free: int | None,
    kept: Sequence[DiskFreeSpace] = (),
) -> tuple[DiskFreeSpace, ...]:
    """`read_free_space`, each request lent a client from `lend` for itself
    alone, so that others go out between two. What `lend` raises ends the
    reads and is raised. `kept` was read before: it comes first, and only the
    paths it does not hold are asked for."""
    default, answering = None, True
    if not kept:
        with lend() as client:
            answer, answering = _ask(client, client.app_default_save_path)
        default = _trimmed(answer or "")
    others = sorted(unread_paths(torrents, kept) - {default})
    first = [default] if default else []
    paths = [*first, *others]

    if not reads_any_path(api_version):
        known = _free_bytes(default_path_free)
        return (
            *kept,
            *(
                DiskFreeSpace(path, known if path == default else None)
                for path in paths
            ),
        )

    room = MAX_FREE_SPACE_READS - sum(not disk.over_limit for disk in kept)
    if len(paths) > room:
        asked = set(_in_turn(others)[: room - len(first)])
        paths = [*first, *sorted(others, key=lambda path: path not in asked)]
    disks = [*kept]
    for path in paths[:room]:
        free = None
        if answering:
            with lend() as client:
                free, answering = _ask(
                    client, partial(client.app_get_free_space_at_path, path)
                )
        disks.append(DiskFreeSpace(path, _free_bytes(free)))
    disks += [
        DiskFreeSpace(path, None, over_limit=True) for path in paths[room:]
    ]
    return tuple(disks)


def _shared_folder(disks: Sequence[DiskFreeSpace]) -> str:
    """The narrowest folder that holds every path of `disks`, which have
    their widest one in common."""
    levels = zip(*(_folders(disk.path) for disk in disks), strict=False)
    return [level[0] for level in levels if len(set(level)) == 1][-1]


def free_space_by_disk(
    read: Sequence[DiskFreeSpace],
) -> tuple[DiskFreeSpace, ...]:
    """What `read_free_space` read, one line per disk, unknown ones last.

    Nothing says which disk a path is on: those with the same free space, to
    what was written meanwhile, are taken for one, and `path` is the folder
    they share. Without a folder to share they stay apart, for two disks may
    be as full. A path without a figure goes with the folder that holds it.
    """
    figures = {one.free_bytes for one in read if one.free_bytes is not None}
    levels: dict[int, int] = {}
    level = None
    for free in sorted(figures):
        if level is None or free - level > _DRIFT:
            level = free
        levels[free] = level

    disks: dict[tuple[int | None, str], list[DiskFreeSpace]] = {}
    for one in read:
        if one.free_bytes is not None:
            key = levels[one.free_bytes], _folders(one.path)[0]
            disks.setdefault(key, []).append(one)
    known = {_shared_folder(held) for held in disks.values()}
    for one in read:
        folders = _folders(one.path)
        if one.free_bytes is None and known.isdisjoint(folders):
            disks.setdefault((None, folders[0]), []).append(one)

    shared = {key: _shared_folder(held) for key, held in disks.items()}
    named = Counter(shared.values())
    found = []
    for key, held in disks.items():
        # Two disks under one folder: a path of its own tells each apart.
        named[shared[key]] -= 1
        names = (shared[key], *(one.path for one in held))
        name = next((each for each in names if not named[each]), held[0].path)
        named[shared[key]] += 1
        unread = all(one.over_limit for one in held)
        found.append(DiskFreeSpace(name, key[0], over_limit=unread))
    return tuple(found)


def free_space_of(read: Sequence[DiskFreeSpace], path: str) -> int | None:
    """What `read` says is free under `path`, or else on the disk of
    `free_space_by_disk` that holds it. `None` when nothing was read there."""
    for one in read:
        if one.path == path and one.free_bytes is not None:
            return one.free_bytes
    disks = {one.path: one.free_bytes for one in free_space_by_disk(read)}
    holding = (disks.get(folder) for folder in reversed(_folders(path)))
    return next((free for free in holding if free is not None), None)


def _total(values: Iterable[int | None]) -> tuple[int | None, int]:
    """`(sum of the known values, how many are unknown)`; the sum is `None`
    when there are values and none is known."""
    total = known = unknown = 0
    for value in values:
        if value is None:
            unknown += 1
        else:
            total += value
            known += 1
    return (None if unknown and not known else total), unknown


def _space_torrent(torrent: Any) -> SpaceTorrent:
    snapshot = build_torrent_snapshot(torrent)
    return SpaceTorrent(
        hash=snapshot.hash,
        name=snapshot.name,
        state=snapshot.state,
        state_group=snapshot.state_group,
        size=bytes_selected(torrent),
        on_disk=bytes_on_disk(torrent),
        progress=snapshot.progress,
        download_rate=snapshot.download_rate,
        upload_rate=snapshot.upload_rate,
    )


def _largest(on_disk: int | None) -> tuple[bool, int]:
    """Sort key: largest first, unknown last."""
    return on_disk is None, -(on_disk or 0)


def build_space_usage(torrents: Iterable[Any]) -> SpaceUsage:
    """Arrange a `torrents_info()` listing by disk, folder and torrent."""
    grouped: dict[str | None, dict[str, list[SpaceTorrent]]] = {}
    for torrent in torrents:
        folders = grouped.setdefault(disk_path(torrent), {})
        category = get_field_as_string(torrent, "category")
        folders.setdefault(category, []).append(_space_torrent(torrent))

    disks = []
    for path, folders_by_name in grouped.items():
        folders = []
        for name, members in folders_by_name.items():
            members.sort(key=lambda t: (*_largest(t.on_disk), t.name, t.hash))
            on_disk, unknown = _total(t.on_disk for t in members)
            folders.append(
                SpaceFolder(
                    name=name,
                    size=_total(t.size for t in members)[0],
                    on_disk=on_disk,
                    on_disk_unknown=unknown,
                    torrents=tuple(members),
                )
            )
        folders.sort(key=lambda f: (*_largest(f.on_disk), f.name))
        disks.append(
            SpaceDisk(
                path=path,
                size=_total(f.size for f in folders)[0],
                on_disk=_total(f.on_disk for f in folders)[0],
                on_disk_unknown=sum(f.on_disk_unknown for f in folders),
                folders=tuple(folders),
            )
        )
    disks.sort(key=lambda d: (*_largest(d.on_disk), d.path or ""))
    return SpaceUsage(
        size=_total(d.size for d in disks)[0],
        on_disk=_total(d.on_disk for d in disks)[0],
        on_disk_unknown=sum(d.on_disk_unknown for d in disks),
        disks=tuple(disks),
    )


def split_smallest(
    torrents: Iterable[SpaceTorrent], below: int
) -> tuple[tuple[SpaceTorrent, ...], SpaceRest | None]:
    """`(kept, rest)`: the torrents of at least `below` bytes, by `size`,
    in order, and the others together, `None` when there are none."""
    kept: list[SpaceTorrent] = []
    small: list[SpaceTorrent] = []
    for torrent in torrents:
        large = torrent.size is not None and torrent.size >= below
        (kept if large else small).append(torrent)
    if not small:
        return tuple(kept), None
    on_disk, unknown = _total(t.on_disk for t in small)
    return tuple(kept), SpaceRest(
        count=len(small),
        size=_total(t.size for t in small)[0],
        on_disk=on_disk,
        on_disk_unknown=unknown,
        hashes=tuple(t.hash for t in small),
    )

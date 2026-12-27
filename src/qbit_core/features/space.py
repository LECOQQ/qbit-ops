"""What fills the disks: by save path, then category folder, then torrent.

qBittorrent reports no mount point, so a disk here is one distinct save
path as reported: two paths are never merged, even when they may share a
disk. Every figure comes from an already-read library, with no API call.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from qbit_core.features.shared_files import bytes_on_disk, bytes_selected
from qbit_core.qbit.fields import get_field_as_string
from qbit_core.shared.torrent_states import (
    TorrentStateGroup,
    build_torrent_snapshot,
)

__all__ = [
    "SpaceDisk",
    "SpaceFolder",
    "SpaceRest",
    "SpaceTorrent",
    "SpaceUsage",
    "build_space_usage",
    "disk_path",
    "split_smallest",
]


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
    """The whole library, its disks largest first."""

    size: int | None
    on_disk: int | None
    on_disk_unknown: int
    disks: tuple[SpaceDisk, ...]


def disk_path(torrent: Any) -> str | None:
    """The save path a listed torrent counts under, without a trailing
    separator, or `None` when it reports none."""
    path = get_field_as_string(torrent, "save_path")
    return path.rstrip("/\\") or path[:1] or None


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
    """`(kept, rest)`: the torrents holding at least `below` bytes on disk,
    in order, and the others together, `None` when there are none."""
    kept: list[SpaceTorrent] = []
    small: list[SpaceTorrent] = []
    for torrent in torrents:
        large = torrent.on_disk is not None and torrent.on_disk >= below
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

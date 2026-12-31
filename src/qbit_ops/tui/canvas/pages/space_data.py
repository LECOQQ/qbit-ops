"""What the Space page says and where its blocks go, without drawing any.

A folder is core's: the torrents of one category under a save path. A
torrent is as large as its selected files, and drawn full only for what of
them is on disk. One of unknown size is told, never counted as empty.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import replace
from datetime import datetime
from enum import Enum, IntEnum
from functools import partial
from os.path import commonprefix
from typing import NamedTuple

from qbit_core.features.hardlinks import HardlinkScan
from qbit_core.features.link_filter import is_not_hardlinked
from qbit_core.features.shared_files import DeleteFilesReport, SharedReason
from qbit_core.features.space import (
    DiskFreeSpace,
    SpaceDisk,
    SpaceFolder,
    SpaceTorrent,
    SpaceUsage,
    free_space_of,
    split_smallest,
)
from qbit_core.shared.parsers import format_bytes
from qbit_core.shared.selection import format_category_label
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas import together
from qbit_ops.tui.canvas.figures import counted, plural
from qbit_ops.tui.canvas.frame import (
    clipped,
    spelled,
    torrent_name,
    width_of,
)
from qbit_ops.tui.canvas.mosaic import Tile, mosaic
from qbit_ops.tui.canvas.pages.space_links import (
    UNREAD_LINKS,
    disk_of,
    link_key,
    said_of,
)
from qbit_ops.tui.canvas.pages.torrents_data import (
    Mood,
    condition,
    seeds_of,
    since,
)

UNKNOWN = "unknown"
#: A figure still being read.
PENDING = "…"
#: A torrent is drawn alone from this many cells.
_CELLS_ALONE = 4
#: A folder has its part of the whole disk from this many cells.
_CELLS_FOLDER = 40
_LABEL_WIDTH = 24
#: A word this short is never cut in two.
_PLAIN_WORD = 14
#: The key of the block of the small ones: no hash holds a null.
_REST = "\0"
#: The tag of what is not to be deleted, in any case.
_KEEP = "keep"
#: Days without activity: from these a torrent is quiet, and from these the
#: frame says for how long.
_QUIET_DAYS, _UNASKED_DAYS = 90, 30
_SEEDING = ("uploading", "stalledUP", "forcedUP")


# -- what a torrent is doing --------------------------------------------------


class Kind(IntEnum):
    """In the order of the legend. A block shows the first of its torrents'."""

    FAILING = 0
    LOST = 1
    SENDING = 2
    RECEIVING = 3
    QUIET = 4
    STOPPED = 5


LEGEND: Mapping[Kind, tuple[str, str]] = {
    Kind.FAILING: ("×", "Failing"),
    Kind.LOST: ("!", "Lost or stalled"),
    Kind.SENDING: ("↑", "Sending"),
    Kind.RECEIVING: ("↓", "Receiving"),
    Kind.QUIET: ("●", "Quiet"),
    Kind.STOPPED: ("·", "Stopped"),
}
#: The sign of a block neither full nor hollow: what it holds is not known.
UNREAD = ("?", "On disk unknown")


def kind_of(
    torrent: TorrentSnapshot,
    silent: frozenset[str],
    unregistered: frozenset[str],
    name: str | None = None,
) -> Kind:
    """`name` is what `silent` and `unregistered` call the torrent, when not
    by its hash."""
    # The errors of `condition`, without the sentence it words for each.
    state, name = torrent.state, name or torrent.hash
    if name in silent or state == "missingFiles" or torrent.has_error:
        return Kind.FAILING
    if name in unregistered or state == "stalledDL":
        return Kind.LOST
    if torrent.is_paused:
        return Kind.STOPPED
    if torrent.download_rate or state in ("downloading", "forcedDL"):
        return Kind.RECEIVING
    return Kind.SENDING if torrent.upload_rate else Kind.QUIET


# -- folders -------------------------------------------------------------------


class Folder(NamedTuple):
    path: str | None
    name: str
    label: str
    size: int | None
    #: How many of its torrents do not say their size.
    unknown: int
    #: The largest first.
    torrents: tuple[SpaceTorrent, ...]


def measured(size: int | None, unknown: int = 0) -> str:
    """`≥` when a part of it is not known."""
    if size is None:
        return UNKNOWN
    said = format_bytes(size)
    return f"≥ {said}" if unknown else said


def _summed(values: Iterable[int | None]) -> tuple[int | None, int]:
    """The sum of the known values, `None` when none is, and how many are
    not."""
    total = known = unknown = 0
    for value in values:
        if value is None:
            unknown += 1
        else:
            total += value
            known += 1
    return (None if unknown and not known else total), unknown


def _by_size(size: int | None) -> tuple[bool, int]:
    return size is None, -(size or 0)


class Part(NamedTuple):
    """Some of the torrents: how many, and what they weigh."""

    count: int
    size: int | None
    unknown: int


def part_of(torrents: Iterable[SpaceTorrent], names: Set[str]) -> Part:
    """Of `torrents`, those in `names`."""
    sizes = [torrent.size for torrent in torrents if torrent.hash in names]
    return Part(len(sizes), *_summed(sizes))


def _largest_first(
    torrents: Iterable[SpaceTorrent],
) -> tuple[SpaceTorrent, ...]:
    return tuple(
        sorted(torrents, key=lambda t: (*_by_size(t.size), t.name, t.hash))
    )


def _last_part(path: str) -> str:
    return re.split(r"[/\\]", path.rstrip("/\\"))[-1] or path


def folders_of(usage: SpaceUsage) -> list[Folder]:
    """Every folder of every save path, the largest first, unknown last. Two
    of the same name are told apart by their save path."""
    found = [
        (disk.path, folder) for disk in usage.disks for folder in disk.folders
    ]
    found.sort(
        key=lambda one: (
            *_by_size(one[1].size),
            one[1].name,
            one[0] or "",
        )
    )
    names = Counter(folder.name for _, folder in found)
    short = Counter(
        (folder.name, _last_part(path or "")) for path, folder in found
    )
    folders = []
    for path, folder in found:
        label = spelled(format_category_label(folder.name))
        label = clipped(label, _LABEL_WIDTH)
        if names[folder.name] > 1:
            where = path or "no save path"
            if short[folder.name, _last_part(path or "")] == 1:
                where = _last_part(where)
            label = f"{label} · {spelled(where)}"
        folders.append(
            Folder(
                path,
                folder.name,
                label,
                folder.size,
                sum(torrent.size is None for torrent in folder.torrents),
                _largest_first(folder.torrents),
            )
        )
    return folders


# -- every instance together ---------------------------------------------------


class Listed(NamedTuple):
    """What one instance lists, and what its trackers say of it."""

    instance: str
    torrents: Sequence[TorrentSnapshot]
    silent: frozenset[str]
    unregistered: frozenset[str]


def _renamed(torrent: SpaceTorrent, name: str) -> SpaceTorrent:
    """`torrent` under `name`. `dataclasses.replace` builds it field by
    field, too slow for 10,000 torrents at a reading; the type has no slot
    nor check of its own."""
    found = object.__new__(SpaceTorrent)
    found.__dict__.update(torrent.__dict__, hash=name)
    return found


def _keyed(instance: str, usage: SpaceUsage) -> list[SpaceDisk]:
    """The disks of `usage`, each torrent named by its instance and hash."""
    return [
        replace(
            disk,
            folders=tuple(
                replace(
                    folder,
                    torrents=tuple(
                        _renamed(t, together.key(instance, t.hash))
                        for t in folder.torrents
                    ),
                )
                for folder in disk.folders
            ),
        )
        for disk in usage.disks
    ]


def _merged(name: str, parts: Sequence[SpaceFolder]) -> SpaceFolder:
    return SpaceFolder(
        name,
        size=_summed(part.size for part in parts)[0],
        on_disk=_summed(part.on_disk for part in parts)[0],
        on_disk_unknown=sum(part.on_disk_unknown for part in parts),
        torrents=tuple(t for part in parts for t in part.torrents),
    )


def space_together(
    held: Sequence[tuple[str, SpaceUsage]],
) -> tuple[SpaceUsage, list[Folder]]:
    """The space of every instance as one: a folder per name, whoever holds
    its torrents. Each keeps its instance, its save path and its disk, and a
    hash two instances share is two torrents."""
    disks: list[SpaceDisk] = []
    named: dict[str, list[SpaceFolder]] = {}
    for instance, usage in held:
        own = _keyed(instance, usage)
        disks += own
        for disk in own:
            for folder in disk.folders:
                named.setdefault(folder.name, []).append(folder)
    usages = [usage for _, usage in held]
    whole = SpaceUsage(
        size=_summed(usage.size for usage in usages)[0],
        on_disk=_summed(usage.on_disk for usage in usages)[0],
        on_disk_unknown=sum(usage.on_disk_unknown for usage in usages),
        disks=tuple(disks),
    )
    folders = tuple(_merged(name, parts) for name, parts in named.items())
    one = SpaceDisk(
        None, whole.size, whole.on_disk, whole.on_disk_unknown, folders
    )
    return whole, folders_of(replace(whole, disks=(one,)))


def library_together(usage: SpaceUsage, listed: Sequence[Listed]) -> Library:
    """`library_of` the space of `space_together`, each torrent under the
    name it has there. What an instance listed is not copied."""
    torrents: dict[str, TorrentSnapshot] = {}
    silent: set[str] = set()
    unregistered: set[str] = set()
    for one in listed:
        named = partial(together.key, one.instance)
        torrents.update({named(t.hash): t for t in one.torrents})
        silent.update(map(named, one.silent))
        unregistered.update(map(named, one.unregistered))
    found = library_of(usage, (), frozenset(silent), frozenset(unregistered))
    return found._replace(torrents=torrents)


def reports_together(
    reports: Sequence[DeleteFilesReport],
) -> DeleteFilesReport:
    """What each instance frees of its own torrents, as one."""
    total, unknown = _summed(report.freed_bytes for report in reports)
    return DeleteFilesReport(
        shared=tuple(kept for report in reports for kept in report.shared),
        freed_bytes=None if unknown else total,
        freed_is_minimum=any(report.freed_is_minimum for report in reports),
    )


def _free_of(
    instance: str,
    names: Sequence[str],
    library: Library,
    free: Sequence[DiskFreeSpace],
    links: HardlinkScan | None,
) -> tuple[int | None, int | None]:
    """What is free where the torrents `names` of `instance` are, and the disk
    that is when their files say. Over several save paths, or in one too many
    to be asked about, it takes their one disk: the figure of a folder on it.
    The name of the folder tells the disk only where no file is found."""
    paths = {library.paths[name] for name in names}
    disks = {} if links is None else links.disks
    past = None
    if len(paths) == 1:
        (path,) = paths
        own = next((d for d in free if d.path == path), None)
        if path is None or own is None or not own.over_limit:
            left = None if own is None else own.free_bytes
            return left, None if path is None else disks.get((instance, path))
        past = path
    if links is None:
        return None, None
    disk = disk_of(links, names)
    if disk is None and (
        past is None
        or any(member == instance for member, _ in disks)
        or links.found(instance)
    ):
        return None, None
    known = [
        d
        for d in free
        if d.free_bytes is not None
        and disk in (None, disks.get((instance, d.path)))
    ]
    # Its own save paths first: another folder found on this disk may be the
    # empty mount point of one that is not mounted here.
    known.sort(key=lambda d: d.path not in paths)
    left = None if past is None else free_space_of(known, past)
    if left is None and disk is not None and known:
        left = known[0].free_bytes
    return left, disk


def addition_together(
    hashes: Sequence[str],
    library: Library,
    free: Mapping[str, Sequence[DiskFreeSpace] | None],
    report: DeleteFilesReport | None,
    *,
    failed: bool,
    hardlinked: bool = False,
    links: HardlinkScan | None = None,
) -> Addition:
    """`addition` over every instance `hashes` are on: what is free on the
    disks their torrents are on, summed, each disk once. `free` is what each
    read, `None` until it is. Over several disks of one instance, its figure
    is not known."""
    names: dict[str, list[str]] = {}
    for one in hashes:
        if one in library.paths:
            names.setdefault(together.split(one)[0], []).append(one)
    shared: dict[int, int | None] = {}
    apart: list[int | None] = []
    pending = False
    for instance, own in names.items():
        read = free[instance]
        if read is None:
            pending = True
            continue
        left, disk = _free_of(instance, own, library, read, links)
        if disk is None:
            apart.append(left)
        elif shared.get(disk) is None:
            shared[disk] = left
    lefts = [*shared.values(), *apart]
    left, unknown = (None, 0) if pending else _summed(lefts)
    now = PENDING if pending else measured(left, unknown)
    return _sum(
        "disks",
        now,
        left,
        report,
        failed=failed,
        short=unknown > 0,
        hardlinked=hardlinked,
    )


# -- blocks ------------------------------------------------------------------


class Block(NamedTuple):
    tile: Tile
    #: Its folder's place in the plan's titles.
    zone: int
    #: The largest first.
    torrents: tuple[SpaceTorrent, ...]
    hashes: frozenset[str]
    size: int | None
    unknown: int
    #: Of its torrents that say both, the bytes on disk and their size.
    present: tuple[int, int]
    #: One of them does not say what it holds on disk.
    unread: bool
    #: The small ones together, and those of unknown size.
    rest: bool


class Title(NamedTuple):
    x: int
    y: int
    width: int
    text: str
    size: str
    #: The number of the folder it opens, `None` for the small ones together.
    folder: int | None


class Plan(NamedTuple):
    titles: tuple[Title, ...]
    blocks: tuple[Block, ...]


def _block(
    tile: Tile, zone: int, torrents: tuple[SpaceTorrent, ...], *, rest: bool
) -> Block:
    size, unknown = _summed(torrent.size for torrent in torrents)
    hashes = frozenset(torrent.hash for torrent in torrents)
    have = of = 0
    for torrent in torrents:
        if torrent.on_disk is not None and torrent.size is not None:
            have += min(torrent.on_disk, torrent.size)
            of += torrent.size
    unread = any(torrent.on_disk is None for torrent in torrents)
    return Block(
        tile, zone, torrents, hashes, size, unknown, (have, of), unread, rest
    )


def filled(block: Block, width: int) -> int | None:
    """How many of `width` columns are drawn full, from the left: the part of
    the block that is on disk. `None` when none of it is known."""
    have, of = block.present
    if not of and block.unread:
        return None
    if have >= of:
        return width
    # One column stays hollow: a torrent short of one piece is not whole.
    return min(-(-have * width // of), width - 1)


def _fill(
    torrents: tuple[SpaceTorrent, ...], area: Tile, zone: int
) -> list[Block]:
    """A block per torrent, those too small for one together in the last."""
    total = sum(torrent.size or 0 for torrent in torrents)
    cells = max(1, area.width * area.height)
    below = max(1, _CELLS_ALONE * total // cells)
    while True:
        kept, rest = split_smallest(torrents, below)
        weights = [
            (torrent.hash, max(torrent.size or 0, below)) for torrent in kept
        ]
        if rest is not None:
            weights.append((_REST, max(rest.size or 0, below)))
        tiles = mosaic(weights, area, last=_REST)
        if len(tiles) == len(weights) or not kept:
            break
        # One rounded to nothing joins the small ones: none leaves the map.
        below = below * 13 // 10 + 1
    blocks = [
        _block(tiles[torrent.hash], zone, (torrent,), rest=False)
        for torrent in kept
        if torrent.hash in tiles
    ]
    if rest is not None and _REST in tiles:
        hashes = set(rest.hashes)
        small = tuple(t for t in torrents if t.hash in hashes)
        blocks.append(_block(tiles[_REST], zone, small, rest=True))
    return blocks


def plan(folders: Sequence[Folder], view: int, area: Tile) -> Plan:
    """The map of the whole disk (`view` 0), or of one folder. In the whole
    disk, the folders too small to be read share a part, or are left to
    their tabs when all their sizes are known and they are smaller still."""
    if view:
        folder = folders[view - 1]
        return Plan((), tuple(_fill(folder.torrents, area, 0)))
    total = sum(folder.size or 0 for folder in folders)
    cells = area.width * area.height
    large = [
        number
        for number, folder in enumerate(folders)
        if (folder.size or 0) * cells >= _CELLS_FOLDER * max(1, total)
    ]
    shown = set(large)
    small = [f for number, f in enumerate(folders) if number not in shown]
    zones: list[tuple[int | None, str, str, tuple[SpaceTorrent, ...], int]] = []
    for number in large:
        folder = folders[number]
        said = measured(folder.size, folder.unknown)
        weight = folder.size or 0
        zones.append((number + 1, folder.label, said, folder.torrents, weight))
    weight = sum(folder.size or 0 for folder in small)
    # A size nobody knows weighs nothing, and its folder stays on the map.
    unsized = any(folder.unknown for folder in small)
    readable = weight * cells >= _CELLS_FOLDER * total
    if small and (not large or unsized or readable):
        torrents = _largest_first(
            t for folder in small for t in folder.torrents
        )
        said = measured(*_summed(t.size for t in torrents))
        label = plural(len(small), "smaller folder")
        zones.append((None, label, said, torrents, weight))
    floor = max(1, _CELLS_FOLDER * total // max(1, cells))
    heaviest = max((zone[4] for zone in zones), default=0)
    while True:
        places = mosaic(
            [(f"{n:06d}", max(zone[4], floor)) for n, zone in enumerate(zones)],
            area,
        )
        fits = sum(all(_inside(p, area)[2:]) for p in places.values())
        # Rounding may leave a zone no cell, or only its title's line.
        if fits == len(zones) or floor > heaviest:
            break
        floor = floor * 13 // 10 + 1
    titles: list[Title] = []
    blocks: list[Block] = []
    for n, (number, label, said, torrents, _) in enumerate(zones):
        place = places.get(f"{n:06d}")
        if place is None:
            continue
        x, y, width, _ = place
        title = Title(x, y, max(1, width - 2), label, said, number)
        blocks += _fill(torrents, _inside(place, area), len(titles))
        titles.append(title)
    return Plan(tuple(titles), tuple(blocks))


def _inside(place: Tile, area: Tile) -> Tile:
    """What a zone leaves its blocks: a line goes to its title, and a cell of
    air parts it from the next folder."""
    x, y, width, height = place
    right = x + width < area.x + area.width
    below = y + height < area.y + area.height
    return Tile(x, y + 1, width - right, height - 1 - below)


def first_block(blocks: Sequence[Block]) -> Block | None:
    """Where the cursor starts: on the largest torrent drawn alone."""
    return max(
        blocks,
        key=lambda b: (not b.rest, b.size or 0),
        default=None,
    )


def neighbour(blocks: Sequence[Block], here: Block, key: str) -> Block:
    """The block an arrow goes to: the nearest past that side, `here` when
    there is none."""
    x, y, width, height = here.tile
    cx, cy = x + width / 2, 2 * y + height

    def away(block: Block) -> float | None:
        bx, by, bw, bh = block.tile
        dx, dy = bx + bw / 2 - cx, 2 * by + bh - cy
        if key in ("left", "right"):
            past = bx >= x + width if key == "right" else bx + bw <= x
            ahead = dx if key == "right" else -dx
            across = max(0, 2 * by - cy, cy - 2 * (by + bh))
        else:
            past = by >= y + height if key == "down" else by + bh <= y
            ahead = dy if key == "down" else -dy
            across = max(0, bx - cx, cx - bx - bw)
        return ahead + 3 * across if past else None

    found = [
        (distance, block.tile, number)
        for number, block in enumerate(blocks)
        if (distance := away(block)) is not None
    ]
    return blocks[min(found)[2]] if found else here


# -- the name in a block -----------------------------------------------------


def telling_part(name: str, shared: str) -> str:
    """What sets `name` apart: in a series the start is the same everywhere,
    so a long start `shared` with a neighbour is left out."""
    whole = max(
        (
            shared.rfind(mark) + len(mark)
            for mark in (", ", " - ", ": ")
            if mark in shared
        ),
        default=0,
    )
    cut = whole or max(shared.rfind(mark) for mark in " ._-") + 1
    if cut >= 6 and len(name) > cut:
        return f"…{name[cut:]}"
    return name


def shared_starts(names: Sequence[str]) -> dict[str, str]:
    """For each name, the longest start it has in common with another. Two
    neighbours in order share the most."""
    ordered = sorted(set(names))
    found = dict.fromkeys(ordered, "")
    for one, other in zip(ordered, ordered[1:], strict=False):
        common = commonprefix((one, other))
        for name in (one, other):
            if len(common) > len(found[name]):
                found[name] = common
    return found


def _first_cells(text: str, cells: int) -> tuple[str, bool]:
    """The start of `text` that takes `cells`, without what no cell shows, and
    whether more follows."""
    kept = []
    for character in text:
        size = width_of(character)
        if size > cells:
            return "".join(kept), True
        if size:
            kept.append(character)
            cells -= size
    return "".join(kept), False


def wrapped(name: str, width: int, lines: int) -> list[str]:
    """`name` on at most `lines` lines of `width` cells, cut at spaces, dots,
    dashes and underscores; `…` says some is missing."""
    if width < 2 or lines < 1:
        return ["…"]
    # A name from the server has no length limit: only what the lines can
    # hold is worked on, each character a fixed number of times.
    # One line more, for the end of a long word, which goes down whole.
    held, more = _first_cells(name, (lines + 1) * (width + 1) + _PLAIN_WORD)
    parts = re.findall(r"[^ ._-]+[._-]* ?|[._-]+ ?", held)
    # The cut may leave half a word, past anything the lines hold.
    if more and len(parts) > 1 and width_of(parts[-1].rstrip()) <= _PLAIN_WORD:
        parts.pop()
    rows, used = [""], 0
    for part in parts:
        size, start = width_of(part.rstrip()), 0
        # A plain word is not cut: the name does not fit in so narrow a box.
        if width < size <= _PLAIN_WORD:
            return ["…"]
        while size > width:
            cell = width_of(part[start])
            if used + cell > width:
                rows.append("")
                used = 0
            rows[-1] += part[start]
            used, size, start = used + cell, size - cell, start + 1
        part = part[start:]
        if used + width_of(part.rstrip()) > width:
            rows.append("")
            used = 0
        rows[-1] += part
        used += width_of(part)
    rows = [row.rstrip() for row in rows if row.strip()] or [""]
    if len(rows) <= lines and not more:
        return rows
    kept = rows[:lines]
    last = clipped(kept[-1] + "……", width)
    return [*kept[:-1], last if last.endswith("…") else f"{last}…"]


# -- the frame of the torrent ------------------------------------------------


class Tone(Enum):
    PLAIN = "text"
    SOFT = "soft"
    FAINT = "faint"
    WARNING = "warning"
    GOOD = "ok"


class Fact(NamedTuple):
    title: str
    value: str
    tone: Tone = Tone.PLAIN
    #: Drawn as a bar beside the value.
    gauge: float | None = None


class Card(NamedTuple):
    name: str
    #: The name where a line has no room for where the small ones are.
    brief: str
    selected: bool
    mood: Mood
    phrase: str
    facts: tuple[Fact, ...]


class Addition(NamedTuple):
    """Free now, what deleting frees, and what would then be free."""

    where: str
    now: str
    frees: str
    frees_tone: Tone
    after: str


class Library(NamedTuple):
    """What the frame reads of the whole library."""

    torrents: Mapping[str, TorrentSnapshot]
    listed: Mapping[str, SpaceTorrent]
    paths: Mapping[str, str | None]
    #: The whole of it, `None` unless every torrent says its size.
    size: int | None
    silent: frozenset[str]
    unregistered: frozenset[str]


def library_of(
    usage: SpaceUsage,
    torrents: Iterable[TorrentSnapshot],
    silent: frozenset[str],
    unregistered: frozenset[str],
) -> Library:
    listed: dict[str, SpaceTorrent] = {}
    paths: dict[str, str | None] = {}
    for disk in usage.disks:
        for folder in disk.folders:
            for torrent in folder.torrents:
                listed[torrent.hash] = torrent
                paths[torrent.hash] = disk.path
    return Library(
        {torrent.hash: torrent for torrent in torrents},
        listed,
        paths,
        # A total short of some size is a minimum: no share is drawn from it.
        None if any(t.size is None for t in listed.values()) else usage.size,
        silent,
        unregistered,
    )


def _days_unasked(torrent: TorrentSnapshot, now: datetime) -> int | None:
    last = torrent.last_activity_at
    return None if last is None else (now - last).days


def _quiet(torrent: TorrentSnapshot, now: datetime) -> bool:
    """A download which gets nothing is not quiet: it waits."""
    days = _days_unasked(torrent, now)
    if days is None or days < _QUIET_DAYS:
        return False
    return torrent.state_group != "downloading" and torrent.state != "stalledDL"


def lit_by(
    library: Library,
    links: HardlinkScan | None,
    now: datetime,
    *,
    alone: bool,
    quiet: bool,
) -> frozenset[str]:
    """The torrents answering every switch which is on. What is not known of
    one never lights it."""
    lit = []
    for name, torrent in library.torrents.items():
        if name not in library.listed:
            continue
        if alone and (
            links is None or not is_not_hardlinked(links, link_key(name))
        ):
            continue
        if quiet and not _quiet(torrent, now):
            continue
        lit.append(name)
    return frozenset(lit)


def _why(
    name: str, torrent: TorrentSnapshot, library: Library, now: datetime
) -> tuple[Mood, str]:
    if name in library.silent:
        return Mood.ERROR, "Its trackers do not answer."
    if name in library.unregistered:
        return Mood.WARNING, "No tracker registers it any more."
    said = condition(torrent)
    days = _days_unasked(torrent, now)
    if said.mood is Mood.QUIET and torrent.state in _SEEDING:
        if days is not None and days >= _UNASKED_DAYS:
            said_of_days = f"nobody has asked for it for {counted(days)} days."
            return said.mood, f"Seeding, and {said_of_days}"
    return said.mood, said.why


def _several(names: Sequence[str], library: Library) -> tuple[Mood, str]:
    kinds = Counter(
        kind_of(library.torrents[n], library.silent, library.unregistered, n)
        for n in names
    )
    if kinds[Kind.FAILING]:
        return Mood.ERROR, f"{counted(kinds[Kind.FAILING])} of them failing."
    if kinds[Kind.LOST]:
        return Mood.WARNING, f"{counted(kinds[Kind.LOST])} lost or stalled."
    listed = [library.listed[n] for n in names]
    if not listed:
        return Mood.QUIET, ""
    largest = max(listed, key=lambda t: t.size or 0)
    said = f"The largest is {torrent_name(largest.name)}"
    if largest.size is not None:
        said += f", {format_bytes(largest.size)}"
    return Mood.QUIET, f"{said}."


def card(
    hashes: Sequence[str],
    library: Library,
    *,
    selected: bool,
    folder: str,
    report: DeleteFilesReport | None,
    now: datetime,
    links: HardlinkScan | None = None,
) -> Card:
    """What is about to be deleted, and what to know before."""
    listed = [library.listed[h] for h in hashes if h in library.listed]
    named = [h for h in hashes if h in library.torrents]
    torrents = [library.torrents[h] for h in named]
    size, unknown = _summed(torrent.size for torrent in listed)
    alone = len(listed) == 1
    if alone:
        name = brief = torrent_name(listed[0].name)
        mood, phrase = (
            _why(named[0], torrents[0], library, now)
            if torrents
            else (Mood.QUIET, "")
        )
    else:
        name = brief = plural(len(listed), "torrent")
        name += " selected" if selected else f", the small ones in {folder}"
        brief += " selected" if selected else " together"
        mood, phrase = _several(named, library)
    facts = [Fact("Size", measured(size, unknown))]
    linked = said_of(links, [h for h in hashes if h in library.listed])
    if linked is not None:
        value, noticed = linked
        tone = Tone.WARNING if noticed else Tone.PLAIN
        if value == UNREAD_LINKS:
            tone = Tone.FAINT
        facts.append(Fact("Hardlinked", value, tone))
    held, unread = _summed(torrent.on_disk for torrent in listed)
    if (held, unread) != (size, unknown):
        # Deleting cannot free the size of a torrent not fetched whole.
        facts.append(Fact("On Disk", measured(held, unread)))
    tagged = sum(
        any(tag.casefold() == _KEEP for tag in torrent.tags)
        for torrent in torrents
        if torrent.tags
    )
    if tagged:
        said = "yes" if alone else counted(tagged)
        facts.append(Fact("Tagged Keep", said, Tone.WARNING))
    kept = len(report.shared) if report is not None else 0
    if kept:
        said = "kept" if alone else f"{counted(kept)} kept"
        facts.append(Fact("Shared Files", said, Tone.WARNING))
    weights = [
        (torrent, library.listed[each].size or 0)
        for each, torrent in zip(named, torrents, strict=True)
    ]
    total = sum(weight for _, weight in weights)
    if alone and torrents:
        ratio: float | None = torrents[0].ratio
    elif total:
        ratio = sum(t.ratio * weight for t, weight in weights) / total
    else:
        ratio = None
    if ratio is None:
        facts.append(Fact("Ratio", UNKNOWN, Tone.FAINT))
    else:
        facts.append(Fact("Ratio", f"{ratio:.2f}", gauge=min(1.0, ratio)))
    seeds = [seeds_of(torrent) for torrent in torrents]
    rare = sum(count is not None and count < 3 for count in seeds)
    if alone and torrents:
        tone = Tone.WARNING if rare else Tone.PLAIN
        said = UNKNOWN if seeds[0] is None else counted(seeds[0])
        facts.append(Fact("Seeds", said, tone))
        facts.append(Fact("Added", since(torrents[0].added_at, now)))
    elif rare:
        facts.append(Fact("Fewer Than 3 Seeds", counted(rare), Tone.WARNING))
    share = UNKNOWN
    if size is not None and library.size:
        share = f"{size / library.size:.1%}"
    facts.append(Fact("Of Library", share))
    return Card(name, brief, selected, mood, phrase, tuple(facts))


def addition(
    hashes: Sequence[str],
    library: Library,
    free: Sequence[DiskFreeSpace] | None,
    report: DeleteFilesReport | None,
    *,
    failed: bool,
    hardlinked: bool = False,
    links: HardlinkScan | None = None,
) -> Addition:
    """What deleting `hashes` with their files would leave free. `report` is
    core's for exactly these, `None` while it is read. `hardlinked`: links to
    some of the files hold bytes back. `links` says when several save paths
    are one disk."""
    names = [h for h in hashes if h in library.paths]
    paths = {library.paths[h] for h in names}
    path = next(iter(paths)) if len(paths) == 1 else None
    if len(paths) > 1:
        where = f"{counted(len(paths))} save paths"
    else:
        where = spelled(path) if path else "no save path"
    left, _ = _free_of("", names, library, free or (), links)
    if free is None and len(paths) <= 1:
        now = PENDING
    else:
        now = UNKNOWN if left is None else format_bytes(left)
    return _sum(where, now, left, report, failed=failed, hardlinked=hardlinked)


def _sum(
    where: str,
    now: str,
    left: int | None,
    report: DeleteFilesReport | None,
    *,
    failed: bool,
    short: bool = False,
    hardlinked: bool = False,
) -> Addition:
    """What deleting frees, added to the `left` bytes said `now`. `short`:
    `left` misses a disk, the sum is at least what it says."""
    frees, tone, after = PENDING, Tone.FAINT, PENDING
    if report is None:
        if failed:
            frees = after = UNKNOWN
    elif report.freed_bytes is None:
        frees = after = UNKNOWN
    else:
        least = "≥ " if report.freed_is_minimum else ""
        if report.freed_bytes:
            frees = f"+ {least}{format_bytes(report.freed_bytes)}"
            tone = Tone.GOOD
        elif report.shared:
            # Kept for want of a path or a file list, nothing proves a share.
            proven = any(
                kept.reason is SharedReason.SHARED for kept in report.shared
            )
            frees = "nothing, shared" if proven else "nothing, kept"
            tone = Tone.WARNING
        elif hardlinked:
            frees = "nothing, hardlinked"
        else:
            # "At least nothing" would say nothing.
            frees = UNKNOWN if least else "nothing"
        after = UNKNOWN
        if left is not None:
            said = format_bytes(left + report.freed_bytes)
            after = f"≥ {said}" if least or short else said
    return Addition(where, now, frees, tone, after)

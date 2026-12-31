"""The sizes the canvas is drawn for, and what a smaller one gives up."""

from __future__ import annotations

import math
from typing import NamedTuple

#: From this size up nothing is tightened.
FULL_WIDTH, FULL_HEIGHT = 120, 36
#: Below this one nothing is drawn but the size needed.
MIN_WIDTH, MIN_HEIGHT = 80, 24
#: Lines a short window keeps for the top bar, which names the instance,
#: the edges of a question and the footer.
KEPT_LINES = 5
#: Below this height the blank rows and the boxes at the foot of a page go.
_SHORT = 34
#: Below this width the footer says less.
_WIDE_FOOT = 100


def small(width: int, height: int) -> bool:
    """Whether a page takes its small layout."""
    return width < FULL_WIDTH or height < FULL_HEIGHT


def short(height: int) -> bool:
    """Whether the foot of a page is said in two lines."""
    return height < _SHORT


def tight(width: int) -> bool:
    """Whether a line may drop words it has no room for."""
    return width < FULL_WIDTH


def everywhere[T](keys: tuple[T, ...], width: int) -> tuple[T, ...]:
    """The keys of everywhere the footer says: the one before the last gives
    way."""
    return keys if width >= _WIDE_FOOT else (*keys[:-2], keys[-1])


def tab_gap(width: int) -> int:
    """The columns between two folders of Space."""
    return 3 if tight(width) else 4


def view_gap(width: int) -> int:
    """The columns between two views of Torrents."""
    return 2 if width < 90 else 3


def side_width(width: int) -> int:
    """The columns of what stands at the right of the foot of a tall page."""
    return 36 + min(24, max(0, width - FULL_WIDTH) // 3)


#: The columns of the small list of Trackers in the order they are granted:
#: its cells, and the least the name keeps beside it.
_TRACKER_GRANTS = (
    ("state", 17, 16),
    ("torrents", 8, 16),
    ("buffer", 10, 16),
    ("flow", 9, 16),
    ("ratio", 5, 20),
    ("sent", 9, 24),
    ("received", 9, 26),
)
#: The same, left to right.
_TRACKER_ORDER = (
    *("state", "torrents", "flow", "sent", "received"),
    *("buffer", "ratio"),
)


class TrackerColumns(NamedTuple):
    """The cells of the name, then where each column that has room starts
    and ends."""

    name: int
    spans: dict[str, tuple[int, int]]


def tracker_columns(width: int) -> TrackerColumns:
    return TrackerColumns(*_columns(width - 5, _TRACKER_GRANTS, _TRACKER_ORDER))


def _columns(
    name: int,
    grants: tuple[tuple[str, int, int], ...],
    order: tuple[str, ...],
) -> tuple[int, dict[str, tuple[int, int]]]:
    """The cells of the name, and where each column granted stands. A
    column is granted while the name keeps the least it asks."""
    granted = {}
    for column, cells, least in grants:
        if name - cells - 2 >= least:
            name -= cells + 2
            granted[column] = cells
    x, spans = 3 + name, {}
    for column in order:
        if column in granted:
            spans[column] = x + 2, x + 2 + granted[column]
            x += 2 + granted[column]
    return name, spans


def tracker_rows(height: int, count: int) -> int:
    """The lines of the small list of Trackers, out of `count` trackers."""
    return max(3, min(count, height - 15))


#: The columns of the small list of Torrents beside the instance, as granted.
_TORRENT_GRANTS = (
    ("state", 17, 26),
    ("size", 9, 26),
    ("flow", 9, 24),
    ("ratio", 6, 30),
    ("seeds", 5, 32),
    ("category", 9, 34),
)
#: The same, left to right.
_TORRENT_ORDER = (
    *("size", "state", "flow", "ratio", "seeds"),
    *("category", "instance"),
)


class TorrentColumns(NamedTuple):
    """The cells of the name, then where each column that has room starts
    and ends."""

    name: int
    cells: dict[str, tuple[int, int]]


def torrent_columns(large: int, instance: int) -> TorrentColumns:
    """The columns of a list `large` cells wide. `instance` is the cells of
    the column of the instances, 0 when the list is of one alone: the first
    to be granted when there is one."""
    grants = _TORRENT_GRANTS
    if instance:
        grants = (("instance", instance, 22), *grants)
    return TorrentColumns(*_columns(large - 5, grants, _TORRENT_ORDER))


def torrent_rows(height: int, *, tiny: bool) -> tuple[int, int]:
    """The lines of the list of Torrents, and the row of the line under
    it."""
    if not tiny:
        return height - 14, height - 8
    if short(height):
        return height - 11, height - 6
    return height - 13, height - 8


class InstanceRow(NamedTuple):
    """A row of the window of the instances: the cells of a name, where the
    address starts, the cells kept after it, and where the count of torrents
    stops, from the end of the row. A tight row counts without the word."""

    name: int
    host: int
    after: int
    count: int
    word: bool


def instance_row(cells: int) -> InstanceRow:
    """The places of a row of the instances `cells` wide."""
    if cells < 78:
        return InstanceRow(12, 16, 32, 26, False)
    return InstanceRow(14, 18, 40, 36, True)


def statistics_whole(width: int) -> bool:
    """Whether the window of the statistics has all its columns."""
    return width >= 96


def version_named(width: int) -> bool:
    """Whether a window `width` wide labels the version of qBittorrent with
    the name of the program."""
    return width < 90


class PeerColumns(NamedTuple):
    """Where the window of a country's peers writes, from its first column."""

    name: int  # cells of the name of a torrent
    has: int  # where the share a peer has ends
    found_by: bool  # otherwise the country's line alone says it


def peer_columns(width: int) -> PeerColumns:
    if width < 96:
        return PeerColumns(24, 44, False)
    return PeerColumns(33, 53, True)


def peer_rows(height: int, count: int) -> int:
    """Lines of peers that window lists."""
    fits = height - 14 if short(height) else 14 + max(0, height - 36) // 2
    return min(count, fits)


#: Cells of the column at the left of the small Overview, its margin apart.
OVERVIEW_COLUMN = 36
#: The row of its first section.
_OVERVIEW_TOP = 11


class Countries(NamedTuple):
    """Where the small Overview lists the countries, and how many fit."""

    x: int
    y: int
    width: int
    count: int


class SmallGlobe(NamedTuple):
    """The radius and centre of the globe in dots, and the room it leaves
    for the countries, `None` when there is none."""

    radius: float
    centre_x: float
    centre_y: float
    countries: Countries | None


def overview_globe(width: int, height: int) -> SmallGlobe:
    free, high = width - OVERVIEW_COLUMN - 6, height - 5
    radius = min(free - 0.5, 2 * high - 1.5, 112)
    beside = free - radius >= 30
    under = high - radius / 2 >= 9
    rows = math.ceil(radius / 2) + 1 if under and not beside else high
    countries = None
    if beside:
        countries = Countries(width - 28, 3, 26, height - 9)
    elif under:
        listed = min(free - 4, 30)
        x = OVERVIEW_COLUMN + 6
        countries = Countries(x, rows + 3, listed, height - 9 - rows)
    centre_x = 2 * (OVERVIEW_COLUMN + 4) + free - 30 * beside
    return SmallGlobe(radius, centre_x, 8 + 2 * rows, countries)


def overview_sections(
    height: int, needs: int, arriving: int, disks: int, spare: bool
) -> list[tuple[str, int, int]]:
    """The sections of the left column of the small Overview that fit: the
    name, the row of the title and the lines under it. No line under
    "Disks" says they stand beside the title. `spare` says the row above
    the first section is blank: they start there rather than lose "Disks"."""
    for top in (_OVERVIEW_TOP, _OVERVIEW_TOP - spare):
        y, placed = top, []
        for name, lines in (
            ("Needs you", needs),
            ("Arriving", arriving),
            ("Library", 4),
            ("Disks", disks),
        ):
            # Too low for it: it is a key away, in the statistics.
            if name == "Library" and height - 4 - y < 9:
                continue
            if name == "Disks":
                if not disks or y > height - 4:
                    break
                if y + lines > height - 4:
                    lines = 0
            placed.append((name, y, lines))
            y += max(1, lines) + 2
        if not disks or (placed and placed[-1][0] == "Disks"):
            break
    return placed


class SpaceRows(NamedTuple):
    """The rows of the Space page, top to bottom."""

    map: int
    map_height: int
    legend: int
    rule: int
    foot: int


def space_rows(height: int) -> SpaceRows:
    if short(height):
        return SpaceRows(5, height - 12, height - 7, height - 6, height - 5)
    return SpaceRows(6, height - 18, height - 11, height - 9, height - 8)


class HistoryRows(NamedTuple):
    """The rows of the History page, top to bottom."""

    months: int
    #: `None` when the year's totals have no room.
    totals: int | None
    #: Why the days shown may not be all of them, when there is a reason.
    trouble: int
    upper_rule: int
    feed: int
    lower_rule: int
    foot: int


def history_rows(height: int, *, trouble: bool) -> HistoryRows:
    """Short, a trouble to say takes the first line of the feed."""
    if short(height):
        feed = 13 if trouble else 12
        return HistoryRows(3, None, 12, 11, feed, height - 6, height - 5)
    return HistoryRows(4, 13, 14, 15, 17, height - 9, height - 8)

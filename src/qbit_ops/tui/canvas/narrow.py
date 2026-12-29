"""The sizes the canvas is drawn for, and what a smaller one gives up."""

from __future__ import annotations

from typing import NamedTuple

#: From this size up nothing is tightened.
FULL_WIDTH, FULL_HEIGHT = 120, 36
#: Below this one nothing is drawn but the size needed.
MIN_WIDTH, MIN_HEIGHT = 80, 24
#: The pages laid out below the full size, by their title.
READY = frozenset({"Trackers", "Space", "History"})
#: Below this height the blank rows and the boxes at the foot of a page go.
_SHORT = 34
#: Below this width the footer says less.
_WIDE_FOOT = 100


def needed(title: str) -> tuple[int, int]:
    """The smallest window the page called `title` is drawn in."""
    if title in READY:
        return MIN_WIDTH, MIN_HEIGHT
    return FULL_WIDTH, FULL_HEIGHT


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
    """The keys of everywhere the footer says: the last one gives way."""
    return keys if width >= _WIDE_FOOT else keys[:-1]


def tab_gap(width: int) -> int:
    """The columns between two folders of Space."""
    return 3 if tight(width) else 4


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
    name, granted = width - 5, {}
    for column, cells, least in _TRACKER_GRANTS:
        if name - cells - 2 >= least:
            name -= cells + 2
            granted[column] = cells
    x, spans = 3 + name, {}
    for column in _TRACKER_ORDER:
        if column in granted:
            spans[column] = x + 2, x + 2 + granted[column]
            x += 2 + granted[column]
    return TrackerColumns(name, spans)


def tracker_rows(height: int, count: int) -> int:
    """The lines of the small list of Trackers, out of `count` trackers."""
    return max(3, min(count, height - 15))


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

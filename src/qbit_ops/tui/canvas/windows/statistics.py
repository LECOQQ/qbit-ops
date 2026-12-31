"""The library in figures, from what the last refresh read."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from operator import is_
from typing import NamedTuple

from qbit_core.features.stats import LibraryStats, aggregate_library_stats
from qbit_core.features.status import EngineLoad, InstanceStats
from qbit_core.shared.parsers import format_byte_rate, format_bytes
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas import narrow, together
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.figures import counted, days, ratio
from qbit_ops.tui.canvas.frame import Frame, clipped, torrent_name
from qbit_ops.tui.canvas.queue import QueueReads, queue_said
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.strokes import bar, figure
from qbit_ops.tui.canvas.window import (
    Balance,
    Value,
    Window,
    draw_box,
)

#: The rows of the categories and of the tags, and the fewest left to them
#: before the group of the instance goes.
_ROWS, _LEAST_ROWS = 6, 5
_TAGS_SHOWN = 4
#: The columns of the traffic: a title, and the least cells it takes.
_MOVED = (("Uploaded", 8), ("Downloaded", 13), ("Ratio", 8), ("Wasted", 9))
#: Shorter, the balance of the traffic says nothing.
_LEAST_BALANCE = 6


class _Library(NamedTuple):
    """The torrents counted: the categories, the largest first, and the tags,
    the most carried first."""

    stats: LibraryStats
    categories: list[tuple[str, int]]
    tags: list[tuple[str, int]]
    untagged: int


class _Share(NamedTuple):
    """The part of a category or of a tag, between its name and its figure."""

    label: str
    part: float
    text: str

    def draw(self, frame: Frame, x: int, y: int, width: int) -> None:
        palette, named = frame.palette, (width + 1) // 3
        frame.write(x, y, clipped(self.label, named), palette.soft)
        ramp = (palette.faint, palette.soft, palette.text)
        # Ten cells for the figure, one on each side of the bar.
        bar(frame, x + named + 1, y, width - named - 12, self.part, ramp)
        figure(frame, x + width, y, self.text, palette.text)


class _Moved(NamedTuple):
    """A line of the traffic, its figures as they are said."""

    name: str
    sent: int
    received: int
    figures: tuple[str, str, str, str]


class StatisticsWindow(Window):
    width = 92

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        self._queue = QueueReads(self)
        self._counted: tuple[Sequence[object], _Library | None] = (), None

    def advance(self) -> None:
        if not together.shown(self.stage):
            self._queue.ask(self.stage.controller)

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        under = self.title(frame, x, y, width, "Statistics")
        frame.write_centred(
            x, under, width, "Whole library", frame.palette.faint
        )
        top = under + 2
        grouped = together.shown(self.stage)
        if grouped:
            held = _held(together.members(self.stage))
            library = self._count([each.controller.library for each in held])
            read = bool(held)
        else:
            library = self._count([self.stage.controller.library])
            read = self.stage.state.status is not None
        x, width = x + 2, width - 4
        if library is None:
            said = "No torrent" if read else "Nothing read yet"
            frame.write_centred(x, top, width, said, frame.palette.faint)
            end = top = top + 2
        else:
            end = _draw_band(frame, x, top, width, library.stats)
            top = end + 1
        if moved := self._moved(frame, library, grouped):
            end = _draw_traffic(frame, x, top, width, moved)
            top = end + 1
        # What the window, its button and the footer leave to the groups.
        room = frame.height - 4 - (top - y)
        room -= 0 if narrow.short(frame.height) else 3
        settings = None if grouped else self._settings(frame)
        foot = 7 if settings else 0
        if library is not None:
            if 3 + min(_LEAST_ROWS, _wanted(library)) + foot > room:
                settings, foot = None, 0
            lines = min(_ROWS, room - foot - 3)
            end = _draw_shares(frame, x, top, width, library, lines)
            top = end + 1
        if settings:
            end = _draw_settings(frame, x, top, width, settings)
        return self.buttons(frame, x, end, width, ("Done", self.stage.close))

    def _count(
        self, libraries: Sequence[tuple[TorrentSnapshot, ...]]
    ) -> _Library | None:
        """Counted once per reading, not per image."""
        read, library = self._counted
        if len(read) != len(libraries) or not all(map(is_, read, libraries)):
            library = _library([one for each in libraries for one in each])
            self._counted = libraries, library
        return library

    def _moved(
        self, frame: Frame, library: _Library | None, grouped: bool
    ) -> list[_Moved]:
        """What the torrents still there moved, then the instances since they
        were set up."""
        moved = []
        if library is not None:
            stats = library.stats
            short = grouped and stats.wasted_unknown_torrents > 0
            wasted = _wasted(stats.wasted_bytes, short)
            sent, received = stats.uploaded_bytes, stats.downloaded_bytes
            share = stats.aggregate_ratio
            moved.append(
                _line("Torrents You Have", sent, received, share, wasted)
            )
        # Narrow, the balance keeps the cells a longer name would take.
        name = "With Deleted Ones"
        if narrow.statistics_whole(frame.width):
            name = "Deleted Ones Included"
        if grouped:
            members = together.members(self.stage)
            read = [
                each.state.instance_stats
                for each in _held(members)
                if each.state.instance_stats is not None
            ]
            if read:
                sent = sum(each.all_time_uploaded_bytes for each in read)
                received = sum(each.all_time_downloaded_bytes for each in read)
                share = sent / received if received else None
                least = "≥ " if len(read) < len(members) else ""
                moved.append(_line(name, sent, received, share, least=least))
        elif (instance := self.stage.state.instance_stats) is not None:
            moved.append(
                _line(
                    name,
                    instance.all_time_uploaded_bytes,
                    instance.all_time_downloaded_bytes,
                    instance.all_time_ratio,
                )
            )
        return moved

    def _settings(self, frame: Frame) -> tuple[list[Value], list[Value]] | None:
        """The limits, then the queue and the load: they are of one
        instance."""
        state = self.stage.state
        if state.instance_stats is None:
            return None
        queue = Value("Queueing", queue_said(state, "unknown"))
        load = [] if state.load is None else _load_rows(state.load)
        return _limit_rows(frame, state.instance_stats), [queue, *load]

    def hints(self) -> Sequence[Hint | None]:
        return (Hint("enter", "Done"),)

    def press_key(self, key: str) -> bool:
        if key == "i":
            self.stage.close()
            return True
        return super().press_key(key)


def _held(members: Sequence[together.Member]) -> list[together.Member]:
    """Those which were read."""
    return [
        member
        for member in members
        if member.state.instance_stats is not None
        and member.state.status is not None
    ]


def _library(torrents: Sequence[TorrentSnapshot]) -> _Library | None:
    if not torrents:
        return None
    held: Counter[str] = Counter()
    for torrent in torrents:
        held[torrent.category] += torrent.size
    sizes: Counter[str] = Counter()
    for category, size in held.items():
        sizes[torrent_name(category) or "none"] += size
    tags = Counter(tag for torrent in torrents for tag in torrent.tags)
    return _Library(
        aggregate_library_stats(torrents, scanned=len(torrents)),
        sorted(sizes.items(), key=lambda item: (-item[1], item[0])),
        sorted(
            tags.items(),
            key=lambda item: (-item[1], item[0].casefold(), item[0]),
        ),
        sum(not torrent.tags for torrent in torrents),
    )


# -- the figures and the traffic ---------------------------------------------


def _draw_band(
    frame: Frame, x: int, y: int, width: int, library: LibraryStats
) -> int:
    """The figures of the library side by side, each over its name. Returns
    the line after them."""
    median = library.seeding_time_median_seconds
    band = (
        ("Torrents", counted(library.torrents)),
        ("Size", format_bytes(library.total_size_bytes)),
        ("Average", format_bytes(library.average_size_bytes or 0)),
        ("Largest", format_bytes(library.largest_size_bytes or 0)),
        ("Median Seeding", "unknown" if median is None else days(median)),
    )
    cells = width // len(band)
    x += (width - cells * len(band)) // 2
    for name, said in band:
        end = x + (cells - len(said)) // 2 + len(said)
        figure(frame, end, y, said, frame.palette.text)
        frame.write_centred(x, y + 1, cells, name, frame.palette.faint)
        x += cells
    return y + 2


def _line(
    name: str,
    sent: int,
    received: int,
    share: float | None,
    wasted: str = "",
    least: str = "",
) -> _Moved:
    up, down = (f"{least}{format_bytes(count)}" for count in (sent, received))
    return _Moved(name, sent, received, (up, down, ratio(share), wasted))


def _wasted(byte_count: int | None, short: bool) -> str:
    """A server that does not list it has not wasted nothing: of several,
    `≥` when one does not."""
    if byte_count is None:
        return "unknown"
    if short:
        return f"≥ {format_bytes(byte_count)}"
    return format_bytes(byte_count) if byte_count else "nothing"


def _draw_traffic(
    frame: Frame, x: int, y: int, width: int, moved: Sequence[_Moved]
) -> int:
    """A line each, its balance in the room its figures leave. Returns the
    line after the box."""
    palette = frame.palette
    frame.write(x + 1, y, "Traffic", palette.faint)
    draw_box(frame, x, y + 1, width, len(moved), palette.line)
    inks = (palette.upload[1], palette.download[1], palette.text, palette.text)
    end = x + width - 3
    for column in reversed(range(len(_MOVED))):
        title, least = _MOVED[column]
        frame.write_right(end, y, title, palette.faint)
        for line, one in enumerate(moved, start=y + 2):
            figure(frame, end, line, one.figures[column], inks[column])
        said = max(len(one.figures[column]) for one in moved)
        end -= max(least, said + 2 * bool(column))
    start = x + 5 + max(len(one.name) for one in moved)
    for line, one in enumerate(moved, start=y + 2):
        frame.write(x + 3, line, one.name, palette.soft)
        if end - 2 - start >= _LEAST_BALANCE:
            sent = one.sent / max(1, one.sent + one.received)
            Balance(sent).draw(frame, start, line, end - 2 - start)
    return y + len(moved) + 3


# -- the categories and the tags ---------------------------------------------


def _wanted(library: _Library) -> int:
    """The rows the categories and the tags take with all the room."""
    categories = _category_rows(library.categories, _ROWS)
    return max(len(categories), len(_tag_rows(library, _ROWS)))


def _draw_shares(
    frame: Frame, x: int, y: int, width: int, library: _Library, lines: int
) -> int:
    """The categories, and the tags beside them when there are any, in two
    boxes of one height. Returns the line after them."""
    categories = _category_rows(library.categories, lines)
    tags = _tag_rows(library, lines)
    tall, half = max(len(categories), len(tags)), (width - 2) // 2
    if tags:
        _draw_list(frame, x + half + 2, y, half, "Tags", tags, tall)
        width = half
    return _draw_list(frame, x, y, width, "Categories", categories, tall)


def _draw_list(
    frame: Frame,
    x: int,
    y: int,
    width: int,
    title: str,
    rows: Sequence[_Share | Value],
    lines: int,
) -> int:
    """Rows under their title, in a box of `lines`. Returns the line after
    it."""
    frame.write(x + 1, y, title, frame.palette.faint)
    draw_box(frame, x, y + 1, width, lines, frame.palette.line)
    for line, row in enumerate(rows, start=y + 2):
        row.draw(frame, x + 3, line, width - 6)
    return y + lines + 3


def _tag_rows(library: _Library, room: int) -> list[_Share | Value]:
    """The tags the most torrents carry, then the torrents with none, in
    `room` rows at most. None without a tag or without room for one. A bar is
    read on all the torrents, as one may carry several tags."""
    ranked, every = library.tags, library.stats.torrents
    shown = min(_TAGS_SHOWN, len(ranked))
    if shown + 1 + (len(ranked) > shown) > room:
        shown = room - 2  # a row for the others, one for those with none
    if not ranked or shown < 1:
        return []
    rows: list[_Share | Value] = [
        _Share(torrent_name(name), count / every, counted(count))
        for name, count in ranked[:shown]
    ]
    if more := len(ranked) - shown:
        rows.append(Value(f"and {counted(more)} more", ""))
    untagged = library.untagged
    rows.append(_Share("No tag", untagged / every, counted(untagged)))
    return rows


def _category_rows(ranked: list[tuple[str, int]], room: int) -> list[_Share]:
    """The largest, the others together past `room` rows."""
    total = max(1, sum(size for _, size in ranked))
    if len(ranked) > room:
        rest = ranked[room - 1 :]
        others = f"{len(rest)} others", sum(size for _, size in rest)
        ranked = [*ranked[: room - 1], others]
    return [
        _Share(name, size / total, format_bytes(size)) for name, size in ranked
    ]


# -- the instance ------------------------------------------------------------


def _draw_settings(
    frame: Frame,
    x: int,
    y: int,
    width: int,
    columns: tuple[list[Value], list[Value]],
) -> int:
    """In one box, a column under each group above. Returns the line after
    it."""
    frame.write(x + 1, y, "Instance", frame.palette.faint)
    draw_box(frame, x, y + 1, width, 3, frame.palette.line)
    # Narrow, the longest values need some of what sets the columns apart.
    apart = 8 if narrow.statistics_whole(frame.width) else 4
    half = (width - 6 - apart) // 2
    for start, rows in zip((x + 3, x + 3 + half + apart), columns, strict=True):
        for line, row in enumerate(rows, start=y + 2):
            row.draw(frame, start, line, half)
    return y + 6


def _limit_rows(frame: Frame, instance: InstanceStats) -> list[Value]:
    limited = instance.alternative_limits_enabled
    ink = frame.palette.warning if limited else None
    return [
        Value("Alternative Limits", "On" if limited else "Off", ink),
        Value("Upload Limit", _limit(instance.upload_rate_limit)),
        Value("Download Limit", _limit(instance.download_rate_limit)),
    ]


def _limit(rate: int) -> str:
    """`0` is qBittorrent's way to say there is none."""
    return format_byte_rate(rate) if rate > 0 else "Unlimited"


def _load_rows(load: EngineLoad) -> list[Value]:
    """What qBittorrent reports of its load, from Web API 2.16.0."""
    queued = load.queued_tracker_announces
    latency = load.request_latency_microseconds
    rows = []
    if queued is not None:
        rows.append(Value("Tracker Announces Queued", counted(queued)))
    if latency is not None:
        rows.append(Value("Disk Read Latency", f"{latency / 1000:.1f} ms"))
    return rows

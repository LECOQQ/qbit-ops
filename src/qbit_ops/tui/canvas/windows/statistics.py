"""The library in figures, from what the last refresh read."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from qbit_core.features.stats import LibraryStats, aggregate_library_stats
from qbit_core.features.status import EngineLoad, InstanceStats
from qbit_core.shared.parsers import format_byte_rate, format_bytes
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas import narrow, together
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.figures import counted, days, ratio
from qbit_ops.tui.canvas.frame import Frame, spelled
from qbit_ops.tui.canvas.queue import QueueReads, queue_said
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.window import (
    Balance,
    Row,
    Share,
    Value,
    Window,
    draw_group,
)

_CATEGORIES_SHOWN = 5
_TAGS_SHOWN = 4
#: A count is shorter than a size: the name of a tag has the rest.
_TAG_NAMED = 12


class StatisticsWindow(Window):
    width = 92

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        self._queue = QueueReads(self)

    def advance(self) -> None:
        if not together.shown(self.stage):
            self._queue.ask(self.stage.controller)

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        under = self.title(frame, x, y, width, "Statistics")
        frame.write_centred(
            x, under, width, "Whole library", frame.palette.faint
        )
        top = under + 2
        if together.shown(self.stage):
            held = _held(together.members(self.stage))
            snapshots = tuple(
                torrent
                for member in held
                for torrent in member.controller.library
            )
            read = bool(held)
        else:
            snapshots = self.stage.controller.library
            read = self.stage.state.status is not None
        if not snapshots:
            said = "No torrent" if read else "Nothing read yet"
            frame.write_centred(x, top, width, said, frame.palette.faint)
            top += 2
        # What the window, its button and the footer leave to the groups.
        room = frame.height - 7 - (top - y)
        end = self._draw_groups(frame, x + 2, top, width - 4, room, snapshots)
        return self.buttons(
            frame, x + 2, end, width - 4, ("Done", self.stage.close)
        )

    def _draw_groups(
        self,
        frame: Frame,
        x: int,
        y: int,
        width: int,
        room: int,
        snapshots: Sequence[TorrentSnapshot],
    ) -> int:
        half = (width - 2) // 2
        left: list[tuple[str, list[Row]]] = []
        right: list[tuple[str, list[Row]]] = []
        grouped = together.shown(self.stage)
        if snapshots:
            library = aggregate_library_stats(snapshots, scanned=len(snapshots))
            short = grouped and library.wasted_unknown_torrents > 0
            left = [
                ("Library", _library_rows(library)),
                ("Traffic", _traffic_rows(frame, library, short)),
            ]
            right = [("Categories", _category_rows(snapshots))]
        # Narrow, the titles only say what sets their figures apart.
        owned = narrow.owner_named(frame.width)
        apart = "With Deleted Torrents"
        # The limits, the queue and the load are of one instance.
        instance = None if grouped else self.stage.state.instance_stats
        if grouped:
            members = together.members(self.stage)
            held = _held(members)
            if held:
                column = right if snapshots else left
                title = "Instances, Deleted Torrents Included"
                title = title if owned else apart
                missing = len(held) < len(members)
                rows = _all_instances_rows(frame, held, missing)
                column.append((title, rows))
        if instance is not None:
            column = right if snapshots else left
            title = "Instance, Deleted Torrents Included"
            title = title if owned else apart
            column.append((title, _instance_rows(frame, instance)))
            queued = queue_said(self.stage.state, "unknown")
            rows = _setup_rows(frame, instance, queued)
            right.append(("Instance Settings", rows))
        if narrow.short(frame.height):  # the figures of the library stay
            right = [each for each in right if each[0] != "Instance Settings"]
        else:  # the tags, then the load, where there is room left
            # A title and a box take three lines, a group apart one more.
            spare = room - _height(left) - 4
            if tags := _tag_rows(snapshots, spare):
                left.append(("Tags", tags))
            load = None if grouped else self.stage.state.load
            if load is not None and (rows := _load_rows(load)):
                # With what else tells of the instance, else on the left.
                for column in (right, left):
                    if _height([*column, ("Load", rows)]) <= room:
                        column.append(("Load", rows))
                        break
        ends = [y]
        for column, groups in ((x, left), (x + half + 2, right)):
            line = y
            for number, (title, rows) in enumerate(groups):
                top = line + bool(number)
                line = draw_group(frame, column, top, half, title, rows)
            ends.append(line)
        return max(ends)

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


def _all_instances_rows(
    frame: Frame, held: Sequence[together.Member], missing: bool
) -> list[Row]:
    """What every instance has moved since it was set up, summed, `≥` when
    one was not read."""
    stats = [
        member.state.instance_stats
        for member in held
        if member.state.instance_stats is not None
    ]
    sent = sum(each.all_time_uploaded_bytes for each in stats)
    received = sum(each.all_time_downloaded_bytes for each in stats)
    return [
        *_exchanged(frame, sent, received, "≥ " if missing else ""),
        Value("Ratio", ratio(sent / received if received else None)),
    ]


def _library_rows(library: LibraryStats) -> list[Row]:
    median = library.seeding_time_median_seconds
    return [
        Value("Torrents", counted(library.torrents)),
        Value("Size", format_bytes(library.total_size_bytes)),
        Value("Average", format_bytes(library.average_size_bytes or 0)),
        Value("Largest", format_bytes(library.largest_size_bytes or 0)),
        Value("Median Seeding", "unknown" if median is None else days(median)),
    ]


def _traffic_rows(
    frame: Frame, library: LibraryStats, short: bool
) -> list[Row]:
    return [
        *_exchanged(frame, library.uploaded_bytes, library.downloaded_bytes),
        Value("Ratio", ratio(library.aggregate_ratio)),
        Value("Wasted", _wasted(library.wasted_bytes, short)),
    ]


def _wasted(byte_count: int | None, short: bool) -> str:
    """A server that does not list it has not wasted nothing: of several,
    `≥` when one does not."""
    if byte_count is None:
        return "unknown"
    if short:
        return f"≥ {format_bytes(byte_count)}"
    return format_bytes(byte_count) if byte_count else "nothing"


def _instance_rows(frame: Frame, instance: InstanceStats) -> list[Row]:
    return [
        *_exchanged(
            frame,
            instance.all_time_uploaded_bytes,
            instance.all_time_downloaded_bytes,
        ),
        Value("Ratio", ratio(instance.all_time_ratio)),
    ]


def _setup_rows(
    frame: Frame, instance: InstanceStats, queued: str
) -> list[Row]:
    """The limits and the queue of the instance, as it last told them."""
    limited = instance.alternative_limits_enabled
    ink = frame.palette.warning if limited else None
    return [
        Value("Alternative Limits", "On" if limited else "Off", ink),
        Value("Upload Limit", _limit(instance.upload_rate_limit)),
        Value("Download Limit", _limit(instance.download_rate_limit)),
        Value("Queueing", queued),
    ]


def _limit(rate: int) -> str:
    """`0` is qBittorrent's way to say there is none."""
    return format_byte_rate(rate) if rate > 0 else "Unlimited"


def _load_rows(load: EngineLoad) -> list[Row]:
    """What qBittorrent reports of its load, from Web API 2.16.0."""
    queued = load.queued_tracker_announces
    latency = load.request_latency_microseconds
    rows: list[Row] = []
    if queued is not None:
        rows.append(Value("Tracker Announces Queued", counted(queued)))
    if latency is not None:
        rows.append(Value("Disk Read Latency", f"{latency / 1000:.1f} ms"))
    return rows


def _exchanged(
    frame: Frame, sent: int, received: int, least: str = ""
) -> list[Row]:
    palette = frame.palette
    up, down = palette.upload[1], palette.download[1]
    return [
        Balance(sent / max(1, sent + received)),
        Value("Uploaded", f"{least}{format_bytes(sent)}", up),
        Value("Downloaded", f"{least}{format_bytes(received)}", down),
    ]


def _height(groups: Sequence[tuple[str, list[Row]]]) -> int:
    """The lines a column of groups takes, a blank one between two."""
    return max(0, sum(len(rows) + 4 for _, rows in groups) - 1)


def _tag_rows(snapshots: Sequence[TorrentSnapshot], room: int) -> list[Row]:
    """The tags the most torrents carry, then the torrents with none, in
    `room` rows at most. None without a tag or without room for one. A bar is
    read on all the torrents, as one may carry several tags."""
    counts = Counter(tag for torrent in snapshots for tag in torrent.tags)
    ranked = sorted(
        counts.items(),
        key=lambda item: (-item[1], item[0].casefold(), item[0]),
    )
    shown = min(_TAGS_SHOWN, len(ranked))
    if shown + 1 + (len(ranked) > shown) > room:
        shown = room - 2  # a row for the others, one for those with none
    if not ranked or shown < 1:
        return []
    every = len(snapshots)
    rows: list[Row] = [
        Share(spelled(name), count / every, counted(count), _TAG_NAMED)
        for name, count in ranked[:shown]
    ]
    if more := len(ranked) - shown:
        rows.append(Value(f"and {counted(more)} more", ""))
    untagged = sum(not torrent.tags for torrent in snapshots)
    said = counted(untagged)
    rows.append(Share("No tag", untagged / every, said, _TAG_NAMED))
    return rows


def _category_rows(snapshots: Sequence[TorrentSnapshot]) -> list[Row]:
    sizes: dict[str, int] = {}
    for snapshot in snapshots:
        name = spelled(snapshot.category) or "none"
        sizes[name] = sizes.get(name, 0) + snapshot.size
    ranked = sorted(sizes.items(), key=lambda item: (-item[1], item[0]))
    if len(ranked) > _CATEGORIES_SHOWN:
        rest = ranked[_CATEGORIES_SHOWN - 1 :]
        ranked = [
            *ranked[: _CATEGORIES_SHOWN - 1],
            (f"{len(rest)} others", sum(size for _, size in rest)),
        ]
    total = max(1, sum(sizes.values()))
    return [
        Share(name, size / total, format_bytes(size)) for name, size in ranked
    ]

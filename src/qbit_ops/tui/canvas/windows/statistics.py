"""The library in figures, from what the last refresh read."""

from __future__ import annotations

from collections.abc import Sequence

from qbit_core.features.stats import LibraryStats, aggregate_library_stats
from qbit_core.features.status import InstanceStats
from qbit_core.shared.parsers import format_bytes
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.figures import counted, days, ratio
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.window import (
    Balance,
    Row,
    Share,
    Value,
    Window,
    draw_group,
)
from qbit_ops.tui.formatting import visible

_CATEGORIES_SHOWN = 5


class StatisticsWindow(Window):
    width = 92

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        self.title(frame, x, y, width, "Statistics")
        snapshots = self.stage.controller.library
        if not snapshots:
            read = self.stage.state.status is not None
            said = "No torrent" if read else "Nothing read yet"
            frame.write_centred(x, y + 2, width, said, frame.palette.faint)
            end = y + 4
        else:
            end = self._draw_groups(frame, x + 2, y + 2, width - 4, snapshots)
        return self.buttons(
            frame, x + 2, end, width - 4, ("Done", self.stage.close)
        )

    def _draw_groups(
        self,
        frame: Frame,
        x: int,
        y: int,
        width: int,
        snapshots: Sequence[TorrentSnapshot],
    ) -> int:
        half = (width - 2) // 2
        library = aggregate_library_stats(snapshots, scanned=len(snapshots))
        left = [
            ("Library", _library_rows(library)),
            ("Traffic", _traffic_rows(frame, library)),
        ]
        right = [("Categories", _category_rows(snapshots))]
        instance = self.stage.state.instance_stats
        if instance is not None:
            right.append(
                (
                    "Instance, Deleted Torrents Included",
                    _instance_rows(frame, instance),
                )
            )
        ends = []
        for column, groups in ((x, left), (x + half + 2, right)):
            line = y
            for title, rows in groups:
                line = draw_group(frame, column, line, half, title, rows)
            ends.append(line)
        return max(ends)

    def hints(self) -> Sequence[Hint | None]:
        return (Hint("enter", "Done"),)

    def press_key(self, key: str) -> bool:
        if key == "i":
            self.stage.close()
            return True
        return super().press_key(key)


def _library_rows(library: LibraryStats) -> list[Row]:
    median = library.seeding_time_median_seconds
    return [
        Value("Torrents", counted(library.torrents)),
        Value("Size", format_bytes(library.total_size_bytes)),
        Value("Average", format_bytes(library.average_size_bytes or 0)),
        Value("Largest", format_bytes(library.largest_size_bytes or 0)),
        Value("Median Seeding", "unknown" if median is None else days(median)),
    ]


def _traffic_rows(frame: Frame, library: LibraryStats) -> list[Row]:
    wasted = library.wasted_bytes
    return [
        *_exchanged(frame, library.uploaded_bytes, library.downloaded_bytes),
        Value("Ratio", ratio(library.aggregate_ratio)),
        *([] if wasted is None else [Value("Wasted", format_bytes(wasted))]),
    ]


def _instance_rows(frame: Frame, instance: InstanceStats) -> list[Row]:
    return [
        *_exchanged(
            frame,
            instance.all_time_uploaded_bytes,
            instance.all_time_downloaded_bytes,
        ),
        Value("Ratio", ratio(instance.all_time_ratio)),
    ]


def _exchanged(frame: Frame, sent: int, received: int) -> list[Row]:
    palette = frame.palette
    return [
        Balance(sent / max(1, sent + received)),
        Value("Uploaded", format_bytes(sent), palette.upload[1]),
        Value("Downloaded", format_bytes(received), palette.download[1]),
    ]


def _category_rows(snapshots: Sequence[TorrentSnapshot]) -> list[Row]:
    sizes: dict[str, int] = {}
    for snapshot in snapshots:
        name = visible(snapshot.category) or "none"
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

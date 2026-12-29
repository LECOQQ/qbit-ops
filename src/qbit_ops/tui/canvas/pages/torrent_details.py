"""The torrent under the cursor, opened on the right of the list."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from qbit_core.features.shared_files import SharedFiles, SharedReason
from qbit_core.shared.parsers import format_byte_rate, format_bytes
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas.figures import counted, rounded, short_time_left
from qbit_ops.tui.canvas.frame import Frame, clipped, width_of
from qbit_ops.tui.canvas.pages.torrents_data import percent, since
from qbit_ops.tui.canvas.strokes import wave
from qbit_ops.tui.canvas.window import Value, draw_box
from qbit_ops.tui.formatting import visible

#: As many trackers as have their own line.
_TRACKERS = 3
_SIGNS = {"critical": "×", "warning": "!"}


@dataclass
class Detail:
    """What was asked about one torrent, and when."""

    key: str
    trackers: Sequence[Mapping[str, Any]] | None = None
    shared: Sequence[SharedFiles] = ()
    read_at: float | None = None
    failed: bool = False
    #: To read, or to read again.
    due: bool = True

    def take(self, answer: Any, error: Exception | None, now: float) -> None:
        """A read that fails keeps what the one before it said."""
        self.failed = error is not None
        if not self.failed:
            self.trackers, self.shared = answer
            self.read_at = now


def _age(detail: Detail, now: float) -> str:
    if detail.failed:
        return "Could not be read"
    if detail.read_at is None:
        return "Reading"
    seconds = int(now - detail.read_at)
    if seconds < 2:
        return "Read just now"
    ago = f"{seconds}s" if seconds < 60 else short_time_left(seconds)
    return f"Read {ago} ago"


def _limits(torrent: TorrentSnapshot) -> str:
    said = [
        f"{arrow} {format_byte_rate(limit)}"
        for arrow, limit in (
            ("↓", torrent.download_limit),
            ("↑", torrent.upload_limit),
        )
        if limit > 0
    ]
    return "  ".join(said) or "none"


def _tracker_rows(frame: Frame, detail: Detail) -> list[Value]:
    palette = frame.palette
    if detail.trackers is None:
        return [Value("Tracker", "not read", palette.faint)]
    rows = []
    inks = {"critical": palette.error, "warning": palette.warning}
    for tracker in detail.trackers[:_TRACKERS]:
        health = tracker["health"]
        said = visible(tracker["tracker"])
        if health in _SIGNS:
            said = f"{_SIGNS[health]} {said}"
        rows.append(Value("", said, inks.get(health)))
    more = len(detail.trackers) - _TRACKERS
    if more > 0:
        rows.append(Value("", f"and {counted(more)} more", palette.faint))
    if not rows:
        return [Value("Tracker", "none")]
    plural = "s" if len(detail.trackers) > 1 else ""
    rows[0] = rows[0]._replace(label=f"Tracker{plural}")
    return rows


def _sharing(detail: Detail) -> str:
    """Whether other torrents use the same files, so far as was proven."""
    for files in detail.shared:
        names = ", ".join(visible(other.name) for other in files.used_by)
        if files.used_by_unnamed:
            names += f" and {counted(files.used_by_unnamed)} more"
        if files.reason is SharedReason.SHARED:
            return f"Shares its files with {names}"
        return f"May share its files with {names or 'another torrent'}"
    return ""


def draw_detail(
    frame: Frame,
    x: int,
    torrent: TorrentSnapshot,
    detail: Detail,
    trail: Sequence[tuple[float, float]],
    now: float,
) -> None:
    """The panel, from the column `x` to the right edge."""
    palette, moment = frame.palette, datetime.now().astimezone()
    y, width, height = 3, frame.width - 2 - x, frame.height - 6
    draw_box(frame, x, y, width, height - 2, palette.border)
    left, room, bottom = x + 3, width - 6, y + height - 1

    seeds = torrent.swarm_seeds
    figures = [
        Value("Ratio", f"{torrent.ratio:.2f}"),
        Value(
            "Uploaded",
            (
                "unknown"
                if torrent.uploaded is None
                else rounded(format_bytes(torrent.uploaded))
            ),
        ),
        Value(
            "Seeds",
            "?" if seeds is None else counted(seeds),
            palette.warning if seeds == 0 else None,
        ),
        Value("Added", since(torrent.added_at, moment)),
        Value(
            "Finished",
            (
                since(torrent.completed_at, moment)
                if torrent.completed_at
                else "not yet" if torrent.progress < 1 else "unknown"
            ),
        ),
        Value("Last Active", since(torrent.last_activity_at, moment)),
    ]
    facts = [
        Value("Hash", f"{torrent.hash[:16]}…"),
        Value("Category", visible(torrent.category) or "none"),
        Value("Tags", visible(", ".join(sorted(torrent.tags))) or "none"),
        Value("Folder", visible(torrent.save_path or "") or "unknown"),
        *_tracker_rows(frame, detail),
        Value("Limits", _limits(torrent)),
    ]
    sharing = _sharing(detail)
    said = [sharing] if sharing else []
    if said and width_of(sharing) > room:
        cut = sharing.rfind(" ", 0, room)
        said = [sharing[:cut], sharing[cut + 1 :]]

    name = visible(torrent.name)
    first = clipped(name, room).removesuffix("…")
    line = y + 1
    frame.write(left, line, first, palette.text, bold=True)
    if len(first) < len(name):
        line += 1
        rest = clipped(name[len(first) :], room)
        frame.write(left, line, rest, palette.text, bold=True)
    line += 1
    size = format_bytes(torrent.size) if torrent.size > 0 else ""
    of = f"{percent(torrent.progress)} of {size}" if size else "Size unknown"
    frame.write(left, line, of, palette.faint)
    age = _age(detail, now)
    frame.write_right(left + room, line, age, palette.faint)

    # What is left once every line is counted goes to the wave.
    taken = len(figures) + len(facts) + 4 + len(said) + 2
    tall = min(14, bottom - line - taken - 1)
    if tall >= 2 and trail:
        above = tall - tall // 2 if torrent.progress < 1 else tall
        wave(
            frame,
            left,
            line + 1,
            room,
            trail,
            above=above,
            below=tall - above,
            floor=128 * 1024,
        )
    line += max(0, tall) + 1
    for column, (sign, ramp, rate) in enumerate(
        (
            ("↑", palette.upload, torrent.upload_rate),
            ("↓", palette.download, torrent.download_rate),
        )
    ):
        ink = ramp[1] if rate > 0 else palette.faint
        at = frame.write(left + 19 * column, line, sign, ink)
        number, _, unit = rounded(format_byte_rate(rate)).partition(" ")
        at = frame.write(at + 1, line, number, ink, bold=rate > 0)
        frame.write(at + 1, line, unit, palette.faint)
    line += 1
    for rows in (figures, facts):
        if line + len(rows) + 2 > bottom:
            rows = rows[: max(0, bottom - line - 2)]
        draw_box(frame, x + 2, line, width - 4, len(rows), palette.line)
        for number, row in enumerate(rows, start=line + 1):
            row.draw(frame, x + 4, number, width - 8)
        line += len(rows) + 2
    for text in said[: max(0, bottom - line)]:
        frame.write(left, line, clipped(text, room), palette.faint)
        line += 1

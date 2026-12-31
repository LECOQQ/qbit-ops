"""The torrent under the cursor, opened on the right of the list."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Any, NamedTuple

from qbit_core.features.shared_files import SharedFiles, SharedReason
from qbit_core.shared.parsers import (
    format_byte_rate,
    format_bytes,
    format_percentage,
)
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas.figures import (
    counted,
    rounded,
    short_time_left,
    whole_rate,
)
from qbit_ops.tui.canvas.frame import (
    Frame,
    clipped,
    spelled,
    torrent_name,
    tracker_host,
    width_of,
    wrapped,
)
from qbit_ops.tui.canvas.pages.torrents_data import since
from qbit_ops.tui.canvas.pages.trackers_data import answer_words
from qbit_ops.tui.canvas.strokes import wave
from qbit_ops.tui.canvas.window import Value, draw_box

#: As many trackers as have their own line.
_TRACKERS = 3
_SIGNS = {"critical": "×", "warning": "!"}
#: Where a sentence may stop and still say what happened.
_CLAUSE = re.compile(r" \(|[,;.] ")


class _Quoted(NamedTuple):
    """What a tracker answered: no figure to set apart."""

    text: str

    def draw(self, frame: Frame, x: int, y: int, width: int) -> None:
        frame.write_right(x + width, y, self.text, frame.palette.faint)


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


def _limits(torrent: TorrentSnapshot, width: int) -> str:
    """The speed limits, for a line of `width` cells."""
    said = [
        f"{arrow} {whole_rate(limit)}"
        for arrow, limit in (
            ("↓", torrent.download_limit),
            ("↑", torrent.upload_limit),
        )
        if limit > 0
    ]
    apart = "  ".join(said) or "none"
    # `Value` keeps the name and two cells on the left.
    if width_of(apart) <= width - len("Limits") - 2:
        return apart
    return " ".join(said) or apart


def _lines(text: str, width: int, most: int) -> list[str]:
    """`text` on at most `most` lines, the last one cut when it has more."""
    lines = wrapped(text, width) or [""]
    if len(lines) > most:
        lines[most - 1 :] = [clipped(" ".join(lines[most - 1 :]), width)]
    return lines


def _answers(tracker: Mapping[str, Any]) -> bool:
    return bool(tracker["message"]) and tracker["health"] != "disabled"


@lru_cache(maxsize=32)
def _cause(message: str, width: int) -> str:
    """What a tracker answered within `width` cells: a sentence too long
    stops after a clause, or else after a word."""
    said = answer_words(message)
    if width_of(said) <= width:
        return said
    words = len(wrapped(said, width - 1)[0])
    clauses = [found.start() for found in _CLAUSE.finditer(said)]
    for end in (*reversed([end for end in clauses if end <= words]), words):
        # A word alone says less than the start of the next one.
        if " " in said[:end]:
            return f"{said[:end]}…"
    return clipped(said, width)


def _answer(tracker: Mapping[str, Any], width: int) -> list[_Quoted]:
    """What a tracker answered, on one line, when it did."""
    if not _answers(tracker):
        return []
    return [_Quoted(f"“{_cause(tracker['message'], width - 2)}”")]


def _worst(
    trackers: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    """Among those which answered, the tracker doing worst."""
    return min(
        (one for one in trackers if _answers(one)),
        key=lambda one: (
            one["health"] != "critical",
            one["health"] != "warning",
        ),
        default=None,
    )


def _tracker_rows(
    frame: Frame, detail: Detail, width: int, every: bool = True
) -> list[Value | _Quoted]:
    """A line for each tracker, for rows of `width`, with what each answered,
    or the worst of them alone."""
    palette = frame.palette
    if detail.trackers is None:
        return [Value("Tracker", "not read", palette.faint)]
    if not detail.trackers:
        return [Value("Tracker", "none")]
    rows: list[Value | _Quoted] = []
    inks = {"critical": palette.error, "warning": palette.warning}
    plural = "s" if len(detail.trackers) > 1 else ""
    shown = detail.trackers[:_TRACKERS]
    worst = _worst(detail.trackers)
    # A failing tracker past the third takes the last healthy line, or else
    # the third one, where a "!" never takes the place of a "×".
    if worst and worst["health"] in _SIGNS and worst not in shown:
        spare = [
            n for n, one in enumerate(shown) if one["health"] not in _SIGNS
        ]
        third, cited = shown[-1]["health"], worst["health"]
        if spare or third != "critical" or cited == "critical":
            shown = list(shown)
            shown[spare[-1] if spare else -1] = worst
    for number, tracker in enumerate(shown):
        health = tracker["health"]
        said = tracker_host(tracker["tracker"])
        if health in _SIGNS:
            said = f"{_SIGNS[health]} {said}"
        label = "" if number else f"Tracker{plural}"
        rows.append(Value(label, said, inks.get(health)))
        if every or tracker is worst:
            rows.extend(_answer(tracker, width - 2))
    more = len(detail.trackers) - _TRACKERS
    if more > 0:
        rows.append(Value("", f"and {counted(more)} more", palette.faint))
    return rows


def _sharing(detail: Detail) -> str:
    """Whether other torrents use the same files, so far as was proven."""
    for files in detail.shared:
        names = ", ".join(torrent_name(other.name) for other in files.used_by)
        if files.used_by_unnamed:
            names += f" and {counted(files.used_by_unnamed)} more"
        if files.reason is SharedReason.SHARED:
            return f"Shares its files with {names}"
        return f"May share its files with {names or 'another torrent'}"
    return ""


def _amount(count: int | None) -> str:
    if count is None:
        return "unknown"
    return rounded(format_bytes(count))


def _one_tracker_row(
    frame: Frame, detail: Detail, width: int
) -> Value | _Quoted:
    """Every tracker on one line, in the ink of the worst."""
    palette = frame.palette
    if not detail.trackers:
        return _tracker_rows(frame, detail, width)[0]
    health = {tracker["health"] for tracker in detail.trackers}
    ink = palette.warning if "warning" in health else None
    if "critical" in health:
        ink = palette.error
    said = ", ".join(tracker_host(one["tracker"]) for one in detail.trackers)
    label = "Trackers" if len(detail.trackers) > 1 else "Tracker"
    return Value(label, clipped(said, 24), ink)


def _figures(
    frame: Frame, torrent: TorrentSnapshot, moment: datetime
) -> list[Value]:
    seeds = torrent.swarm_seeds
    return [
        Value("Ratio", f"{torrent.ratio:.2f}"),
        Value("Uploaded", _amount(torrent.uploaded)),
        Value("Wasted", _amount(torrent.wasted)),
        Value(
            "Seeds",
            "?" if seeds is None else counted(seeds),
            frame.palette.warning if seeds == 0 else None,
        ),
        Value("Added", since(torrent.added_at, moment)),
    ]


def _facts(torrent: TorrentSnapshot) -> list[Value]:
    tags = ", ".join(map(torrent_name, sorted(torrent.tags)))
    return [
        Value("Hash", f"{torrent.hash[:16]}…"),
        Value("Category", torrent_name(torrent.category) or "none"),
        Value("Tags", tags or "none"),
        Value("Folder", spelled(torrent.save_path or "") or "unknown"),
    ]


def _draw_head(
    frame: Frame,
    x: int,
    y: int,
    width: int,
    name: Sequence[str],
    torrent: TorrentSnapshot,
    age: str,
) -> int:
    """The name, then how far the torrent is and how old what was read is.
    Returns the line after them."""
    palette = frame.palette
    for line, text in enumerate(name, start=y):
        frame.write(x, line, text, palette.text, bold=True)
    y += len(name)
    size = format_bytes(torrent.size) if torrent.size > 0 else ""
    of = (
        f"{format_percentage(torrent.progress)} of {size}"
        if size
        else "Size unknown"
    )
    frame.write(x, y, of, palette.faint)
    frame.write_right(x + width, y, age, palette.faint)
    return y + 1


def _draw_rates(
    frame: Frame, x: int, y: int, torrent: TorrentSnapshot, apart: int
) -> None:
    palette = frame.palette
    for sign, ramp, rate in (
        ("↑", palette.upload, torrent.upload_rate),
        ("↓", palette.download, torrent.download_rate),
    ):
        ink = ramp[1] if rate > 0 else palette.faint
        at = frame.write(x, y, sign, ink)
        number, _, unit = rounded(format_byte_rate(rate)).partition(" ")
        at = frame.write(at + 1, y, number, ink, bold=rate > 0)
        frame.write(at + 1, y, unit, palette.faint)
        x += apart


def draw_small_detail(
    frame: Frame,
    x: int,
    torrent: TorrentSnapshot,
    detail: Detail,
    trail: Sequence[tuple[float, float]],
    now: float,
) -> None:
    """The panel of a small window: one card, its wave only when the window
    is tall enough. Short of rows, the answer of a tracker takes the place of
    the limits and of the hash, of nothing above them."""
    palette, moment = frame.palette, datetime.now().astimezone()
    width, height = frame.width - 2 - x, min(frame.height - 9, 27)
    draw_box(frame, x, 4, width, height, palette.border)
    left, room = x + 3, width - 6
    name = _lines(torrent_name(torrent.name), room, max(1, height - 7))

    worst = _worst(detail.trackers or ())
    answer = _answer(worst, room - 2) if worst else []
    figures = [
        *_figures(frame, torrent, moment),
        _one_tracker_row(frame, detail, room),
    ]
    named, *facts = _facts(torrent)
    last = [Value("Limits", _limits(torrent, room)), named]
    # Without its blank row under the rates, the card holds `height - 2` rows
    # less those of the name, which goes on two when they are short.
    kept = len(figures) + len(facts) + (len(answer) or len(last))
    if kept > height - 2 - len(name):
        name = _lines(torrent_name(torrent.name), room, 2)
    rows = [*figures, *answer, *facts, *last]

    line = _draw_head(frame, left, 5, room, name, torrent, _age(detail, now))
    tall = min(10, height - 4 - len(name) - len(rows))
    if tall >= 3:
        if (torrent.upload_rate or torrent.download_rate) and trail:
            above = 1 if torrent.download_rate else tall - 1
            wave(
                frame,
                left,
                line + 1,
                room,
                trail,
                above=above,
                below=tall - 1 - above,
                floor=128 * 1024,
            )
        else:
            frame.write(left, line + tall - 1, "─" * room, palette.line)
        line += tall + 1
    _draw_rates(frame, left, line, torrent, apart=17)
    # The blank row under the rates is the first thing given up.
    line += 1 + (len(rows) <= height + 3 - line)

    for number, row in enumerate(rows[: max(0, height + 5 - line)], line):
        row.draw(frame, left, number, room)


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

    figures = [
        *_figures(frame, torrent, moment),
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
    facts: list[Value | _Quoted] = [*_facts(torrent)]
    sharing = _sharing(detail)
    said = [sharing] if sharing else []
    if said and width_of(sharing) > room:
        cut = sharing.rfind(" ", 0, room)
        said = [sharing[:cut], sharing[cut + 1 :]]

    # A name without end leaves the figures their room.
    name = _lines(torrent_name(torrent.name), room, height - len(figures) - 10)
    age = _age(detail, now)
    line = _draw_head(frame, left, y + 1, room, name, torrent, age) - 1

    trackers = _tracker_rows(frame, detail, width - 10)
    limits = Value("Limits", _limits(torrent, width - 10))
    # Short of rows, the worst answer alone is quoted.
    others = len(figures) + len(facts) + 1 + 4 + len(said) + 2
    if others + len(trackers) > bottom - line:
        trackers = _tracker_rows(frame, detail, width - 10, every=False)
    facts += [*trackers, limits]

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
    _draw_rates(frame, left, line, torrent, apart=19)
    line += 1
    for rows in (figures, facts):
        if line + len(rows) + 2 > bottom:
            rows = rows[: max(0, bottom - line - 2)]
        draw_box(frame, x + 2, line, width - 4, len(rows), palette.line)
        for number, row in enumerate(rows, start=line + 1):
            row.draw(frame, x + 5, number, width - 10)
        line += len(rows) + 2
    for text in said[: max(0, bottom - line)]:
        frame.write(left, line, clipped(text, room), palette.faint)
        line += 1

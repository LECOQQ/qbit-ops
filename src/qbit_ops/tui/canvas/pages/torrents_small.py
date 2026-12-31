"""The list of torrents in a small window: the columns that fit, and under
the list the few lines about the torrent under the cursor."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from qbit_core.features.shared_files import FreedEstimate
from qbit_core.shared.parsers import (
    format_byte_rate,
    format_bytes,
    format_percentage,
)
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas import narrow
from qbit_ops.tui.canvas.colours import mix
from qbit_ops.tui.canvas.figures import counted, rounded, short_time_left
from qbit_ops.tui.canvas.flow import strength
from qbit_ops.tui.canvas.frame import (
    Frame,
    clipped,
    spelled,
    torrent_name,
    width_of,
)
from qbit_ops.tui.canvas.pages.torrents_data import (
    Condition,
    Mood,
    hidden_measure,
    seconds_left,
)
from qbit_ops.tui.canvas.strokes import bar, figure

#: The column each order stands in, when it has one.
_COLUMN_OF = {
    "name": "name",
    "size": "size",
    "activity": "state",
    "state": "state",
    "progress": "state",
    "ratio": "ratio",
    "seeds": "seeds",
    "category": "category",
    "instance": "instance",
}
#: The orders the flow column can stand for, by the title it then takes.
_TITLES = {
    "added_on": "Added",
    "seeding_time": "Seeding",
    "wasted": "Wasted",
    "freed": "Frees",
    "ratio": "Ratio",
    "seeds": "Seeds",
    "category": "Category",
    "instance": "Instance",
    "down": "Down",
    "up": "Up",
}


def _borrowed(order: str, columns: narrow.TorrentColumns) -> str:
    """The order whose title the flow column takes, "" when it keeps its
    own."""
    if order in _TITLES and _COLUMN_OF.get(order) not in columns.cells:
        return order
    return ""


def draw_titles(
    frame: Frame,
    columns: narrow.TorrentColumns,
    order: str,
    reverse: bool,
    large: int,
) -> list[tuple[int, int, str]]:
    """The titles of the columns, and the order each one presses for."""
    palette, found = frame.palette, []
    borrowed = _borrowed(order, columns)
    arrow = " ↑" if reverse else " ↓"
    for column, title, field in (
        ("name", "Name", "name"),
        ("size", "Size", "size"),
        ("state", "State", "activity"),
        ("flow", _TITLES.get(borrowed, "Flow"), borrowed),
        ("ratio", "Ratio", "ratio"),
        ("seeds", "Seeds", "seeds"),
        ("category", "Category", "category"),
        ("instance", "Instance", "instance"),
    ):
        if column != "name" and column not in columns.cells:
            continue
        sorts = field == order or (
            field == "activity" and order in ("state", "progress")
        )
        said = title + arrow if sorts else title
        x, end = columns.cells.get(column, (3, 3))
        if column in ("size", "flow", "ratio", "seeds"):
            x = end - width_of(said)
        elif column == "instance" and x + width_of(said) > large - 1:
            said = "On" + arrow if sorts else "On"
        after = frame.write(
            x, 4, said, palette.soft if sorts else palette.faint
        )
        if field:
            found.append((x, after, field))
    return found


def _draw_state(
    frame: Frame,
    y: int,
    start: int,
    end: int,
    torrent: TorrentSnapshot,
    state: Condition,
    here: bool,
) -> None:
    palette = frame.palette
    faint = palette.soft if here else palette.faint
    if state.word == "Downloading":
        bar(frame, start, y, 5, torrent.progress, palette.download)
        frame.write_right(start + 9, y, format_percentage(torrent.progress))
        left = seconds_left(torrent)
        if left is not None:
            said = short_time_left(left)
            figure(frame, end, y, said, palette.soft, unit_ink=faint)
        return
    if state.mood in (Mood.WARNING, Mood.ERROR):
        ink = palette.warning
        if state.mood is Mood.ERROR:
            ink = palette.error
        start = frame.write(start, y, state.mood.value, ink, bold=True) + 1
    quiet = state.mood is Mood.QUIET
    word = clipped(state.word, end - start)
    frame.write(start, y, word, faint if quiet else palette.soft)


def _measure(
    torrent: TorrentSnapshot,
    order: str,
    owner: str,
    estimate: FreedEstimate | None,
) -> str:
    if order == "freed":
        # The words of the wide list, in the room of a column.
        if estimate is None:
            return "not read"
        if torrent.hash.lower() in estimate.shared:
            return "shared"
    if order == "ratio":
        return f"{torrent.ratio:.2f}"
    if order == "seeds":
        seeds = torrent.swarm_seeds
        return "?" if seeds is None else counted(seeds)
    if order == "category":
        return spelled(torrent.category) or "none"
    if order == "instance":
        return owner
    now = datetime.now().astimezone()
    return hidden_measure(torrent, order, now, estimate)


def _draw_flow(
    frame: Frame,
    y: int,
    start: int,
    end: int,
    torrent: TorrentSnapshot,
    order: str,
    owner: str,
    estimate: FreedEstimate | None,
    here: bool,
) -> None:
    palette = frame.palette
    faint = palette.soft if here else palette.faint
    # A speed has its own figure here: the flow.
    if order and order not in ("down", "up"):
        said = _measure(torrent, order, owner, estimate)
        # The least a figure can be may take a column of the gap.
        least = said.startswith("≥ ")
        said = clipped(said, end - start + least)
        numeric = order not in ("category", "instance")
        if numeric and said.removeprefix("≥ ")[:1].isdigit():
            figure(frame, end, y, said, palette.soft, unit_ink=faint)
        else:
            frame.write_right(end, y, said, faint)
        return
    receives = torrent.download_rate > 0
    rate = torrent.download_rate if receives else torrent.upload_rate
    if rate <= 0:
        return
    ramp = palette.download if receives else palette.upload
    frame.write(start, y, "↓" if receives else "↑", mix(faint, ramp[1], 0.7))
    glow = min(1.0, 0.45 + 0.8 * strength(rate, 9 * 1024**2))
    said = rounded(format_byte_rate(rate).replace("iB/s", ""))
    figure(frame, end, y, said, mix(faint, ramp[1], glow), unit_ink=faint)


def draw_cells(
    frame: Frame,
    y: int,
    columns: narrow.TorrentColumns,
    torrent: TorrentSnapshot,
    state: Condition,
    *,
    here: bool,
    order: str,
    owner: str,
    estimate: FreedEstimate | None,
) -> None:
    """What one line says beside the name, in the columns that fit.
    `estimate`: what was read of the space its instance would free."""
    palette = frame.palette
    faint = palette.soft if here else palette.faint
    cells = columns.cells
    if "size" in cells:
        known = torrent.size > 0
        size = format_bytes(torrent.size) if known else "unknown"
        ink = palette.soft if known else faint
        figure(frame, cells["size"][1], y, rounded(size), ink, unit_ink=faint)
    if "state" in cells:
        _draw_state(frame, y, *cells["state"], torrent, state, here)
    if "flow" in cells:
        borrowed = _borrowed(order, columns)
        _draw_flow(
            frame,
            y,
            *cells["flow"],
            torrent,
            borrowed,
            owner,
            estimate,
            here,
        )
    if "ratio" in cells:
        ink = palette.soft if state.mood is not Mood.QUIET else faint
        frame.write_right(cells["ratio"][1], y, f"{torrent.ratio:.2f}", ink)
    if "seeds" in cells:
        seeds = torrent.swarm_seeds
        said = "?" if seeds is None else counted(seeds)
        ink = palette.warning if state.word == "No seeds" else faint
        frame.write_right(cells["seeds"][1], y, said, ink)
    for column, said in (
        ("category", spelled(torrent.category)),
        ("instance", owner),
    ):
        if column in cells:
            start, end = cells[column]
            frame.write(start, y, clipped(said, end - start), faint)


def draw_about(
    frame: Frame,
    y: int,
    large: int,
    torrent: TorrentSnapshot,
    state: Condition,
    facts: Sequence[str],
    *,
    bold: bool,
) -> None:
    """The torrent under the cursor: its name, why it is where it is, and
    as many of its facts as fit. `large` is the width the list has."""
    palette, end = frame.palette, large - 2
    said = ""
    if large == frame.width:
        seeds = torrent.swarm_seeds
        word = "seed" if seeds == 1 else "seeds"
        many = "?" if seeds is None else counted(seeds)
        said = f"ratio {torrent.ratio:.2f}   {many} {word}"
    name = clipped(torrent_name(torrent.name), end - 4 - len(said))
    frame.write(2, y, name, bold=bold)
    frame.write_right(end, y, said, palette.faint)
    # The rule and the keys keep their rows.
    if y + 1 < frame.height - 3:
        ink = {Mood.WARNING: palette.warning, Mood.ERROR: palette.error}.get(
            state.mood, palette.soft
        )
        frame.write(2, y + 1, clipped(state.why, end - 2), ink)
    if y + 2 < frame.height - 3:
        x = 2
        for fact in facts:
            if x + width_of(fact) <= end:
                x = frame.write(x, y + 2, fact, palette.faint) + 3

"""The trackers: the list above, the one under the cursor below."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial

from qbit_core.shared.parsers import format_byte_rate
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas.chrome import BOTH_TABS, Hint, Zone
from qbit_ops.tui.canvas.colours import Colour, along, mix
from qbit_ops.tui.canvas.figures import counted, ratio, rounded
from qbit_ops.tui.canvas.flow import strength
from qbit_ops.tui.canvas.frame import Frame, clipped, width_of
from qbit_ops.tui.canvas.listing import (
    Listing,
    View,
    draw_cursor,
    draw_position,
    draw_views,
    fade_end,
)
from qbit_ops.tui.canvas.pages.trackers_data import (
    BY_STATE,
    ORDERS,
    VIEWS,
    Condition,
    Order,
    Sums,
    Tracker,
    arranged,
    signed_size,
    trackers_of,
)
from qbit_ops.tui.canvas.stage import Page, Stage
from qbit_ops.tui.canvas.strokes import figure, wave
from qbit_ops.tui.formatting import visible

_QUIET_RATE = 1024**2


@dataclass(frozen=True)
class _Columns:
    """Where each column starts, or ends when it holds figures. A wider
    window goes to the names, the waves and the balances."""

    state: int
    torrents_end: int
    flow: int
    wave: int
    arrow: int
    rate_end: int
    balance: int
    balance_width: int
    buffer_end: int
    ratio_end: int

    @classmethod
    def of(cls, width: int) -> _Columns:
        more = max(0, width - 120)
        name, waves = more * 3 // 10, min(36, more * 35 // 100)
        return cls(
            state=25 + name,
            torrents_end=52 + name,
            flow=55 + name,
            wave=10 + waves,
            arrow=66 + name + waves,
            rate_end=74 + name + waves,
            balance=77 + name + waves,
            balance_width=22 + more - name - waves,
            buffer_end=width - 10,
            ratio_end=width - 2,
        )


class _Scale:
    """One scale for every balance, sent to the left of the axis and
    received to its right, so that lengths compare from line to line."""

    def __init__(self, trackers: Sequence[Tracker], width: int) -> None:
        figures = [tracker.figures for tracker in trackers]
        sent = max((f.uploaded_bytes or 0 for f in figures), default=0) or 1
        received = (
            max((f.downloaded_bytes or 0 for f in figures), default=0) or 1
        )
        share = round(width * sent / (sent + received))
        self.axis = max(6, min(width - 9, share))
        self.cells = min(self.axis / sent, (width - self.axis) / received)
        self.width = width

    def draw(
        self,
        frame: Frame,
        x: int,
        y: int,
        tracker: Tracker,
        *,
        dim: bool,
    ) -> None:
        palette, figures = frame.palette, tracker.figures
        sides = (
            (-1, palette.upload, figures.uploaded_bytes, self.axis),
            (
                1,
                palette.download,
                figures.downloaded_bytes,
                self.width - self.axis,
            ),
        )
        for way, ramp, value, room in sides:
            if not value:
                continue
            halves = min(2 * room, max(1, round(2 * value * self.cells)))
            for cell in range((halves + 1) // 2):
                half = 2 * cell + 1 == halves
                glyph = ("╺" if way < 0 else "╸") if half else "━"
                column = self.axis + cell if way > 0 else self.axis - 1 - cell
                part = 0.64 - 0.24 * 2 * cell / max(2, halves)
                ink = along(ramp, part)
                if dim:
                    ink = mix(palette.background, ink, 0.45)
                frame.put(x + column, y, glyph, ink)


class TrackersPage(Page):
    title = "Trackers"
    keys = (
        ("Move", "↑ ↓"),
        ("Page by Page", "pgup pgdn"),
        ("First, Last", "home end"),
        ("Sort by Column", "← →"),
        ("Next View", "tab"),
        ("Previous View", "shift tab"),
        ("All Trackers", "esc"),
    )

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        self.order, self.reverse = BY_STATE, False
        self._view = 0
        self._reading: object = None
        self._status: object = None
        self._all: list[Tracker] = []
        self._trackers: dict[str, Tracker] = {}
        self._torrents: dict[str, TorrentSnapshot] = {}
        self._listing = Listing()
        self._sums = Sums()

    # -- the list ------------------------------------------------------------

    def advance(self, dt: float) -> None:
        state = self.stage.state
        read = state.trackers is not self._reading
        listed = state.status is not self._status
        if not read and not listed:
            return
        self._reading, self._status = state.trackers, state.status
        if listed:
            library = self.stage.controller.library
            self._torrents = {torrent.hash: torrent for torrent in library}
        if read:
            reading = state.trackers.current
            self._all = [] if reading is None else trackers_of(reading)
        unmeasured = not any(self._sums.of(one.identity) for one in self._all)
        if listed or unmeasured:
            self._sums.record(self._all, self._torrents)
        self._arrange()

    def _arrange(self) -> None:
        kept = VIEWS[self._view][1]
        trackers = arranged(
            filter(kept, self._all), self.order, reverse=self.reverse
        )
        self._trackers = {tracker.identity: tracker for tracker in trackers}
        self._listing.show(tuple(self._trackers))

    @property
    def current(self) -> Tracker | None:
        identity = self._listing.current
        return None if identity is None else self._trackers[identity]

    def open_on(self, key: str) -> None:
        """Every tracker by state, the cursor on the tracker at host `key`."""
        self._view, self.order, self.reverse = 0, BY_STATE, False
        self._listing.reset(key)
        self.advance(0)
        self._arrange()

    def _show_view(self, number: int) -> None:
        self._view = number % len(VIEWS)
        self._listing.reset()
        self._arrange()

    def _sort_by(self, order: Order, *, reverse: bool = False) -> None:
        self.order, self.reverse = order, reverse
        self._listing.reset()
        self._arrange()

    def _press_title(self, order: Order) -> None:
        """Pressing the title of the order in force turns it around."""
        self._sort_by(order, reverse=order == self.order and not self.reverse)

    # -- the image -----------------------------------------------------------

    def draw(self, frame: Frame) -> list[Zone]:
        if not self._all:
            self._draw_nothing(frame)
            return []
        columns, listing = _Columns.of(frame.width), self._listing
        rows = max(1, min(len(self._all), frame.height - 27))
        step = 2 if 2 * len(self._all) <= frame.height - 32 else 1
        listing.fit(rows)
        views = [
            View(title, sum(map(kept, self._all)), alarms=title == "Needs you")
            for title, kept in VIEWS
        ]
        zones = draw_views(frame, 2, views, self._view, self._show_view)
        scale = _Scale(self._all, columns.balance_width)
        zones += self._draw_titles(frame, columns, scale)
        for number, line in enumerate(listing.shown):
            tracker = self._trackers[listing.keys[line]]
            y = 4 + step + step * number
            here = line == listing.cursor
            if here:
                draw_cursor(frame, y, frame.width)
            self._draw_tracker(frame, columns, scale, y, tracker, here)
            zones.append(
                Zone(
                    0,
                    y,
                    frame.width,
                    y + 1,
                    lambda line=line: listing.go_to(line),
                )
            )
        if step == 1:
            fade_end(frame, listing, 5, frame.width)
        end = 5 + step * rows + 1
        draw_position(frame, listing, end, frame.width)
        if self.current is None:
            self._draw_no_line(frame)
        return zones

    def _draw_nothing(self, frame: Frame) -> None:
        trackers = self.stage.state.trackers
        said = "Reading the trackers…"
        if trackers.failure is not None:
            said = f"Trackers not read: {visible(trackers.failure)}"
        elif trackers.value is not None:
            said = "No tracker yet"
        frame.write(3, 6, clipped(said, frame.width - 6), frame.palette.soft)

    def _draw_no_line(self, frame: Frame) -> None:
        palette = frame.palette
        if VIEWS[self._view][0] != "Needs you":
            frame.write(3, 6, "No tracker here", palette.soft)
            return
        count = len(self._all)
        said = f"All {counted(count)} trackers answer."
        frame.write(3, 6, said, palette.soft)
        frame.write(3, 7, "Press esc to see them.", palette.faint)

    def _draw_titles(
        self, frame: Frame, columns: _Columns, scale: _Scale
    ) -> list[Zone]:
        palette, zones = frame.palette, []
        orders = {order.field: order for order in ORDERS}
        axis = columns.balance + scale.axis
        sent = mix(palette.faint, palette.upload[1], 0.6)
        received = mix(palette.faint, palette.download[1], 0.6)
        for title, x, ends, field, ink in (
            ("Name", 3, False, "name", palette.faint),
            ("State", columns.state, False, "state", palette.faint),
            ("Torrents", columns.torrents_end, True, "torrents", palette.faint),
            ("Flow", columns.flow, False, "", palette.faint),
            ("Sent", axis - 1, True, "sent", sent),
            ("Received", axis + 1, False, "received", received),
            ("Buffer", columns.buffer_end, True, "buffer", palette.faint),
            ("Ratio", columns.ratio_end, True, "ratio", palette.faint),
        ):
            sorts = field == self.order.field
            arrow = "↑" if self.reverse else "↓"
            said = f"{title} {arrow}" if sorts and not ends else title
            x -= width_of(said) if ends else 0
            if sorts and ink == palette.faint:
                ink = palette.soft
            start = x
            if sorts and ends:
                start -= 2
                frame.write(start, 4, arrow, palette.soft)
            end = frame.write(x, 4, said, ink)
            if field:
                press = partial(self._press_title, orders[field])
                zones.append(Zone(start, 4, end, 5, press))
        return zones

    def _draw_tracker(
        self,
        frame: Frame,
        columns: _Columns,
        scale: _Scale,
        y: int,
        tracker: Tracker,
        here: bool,
    ) -> None:
        palette, figures = frame.palette, tracker.figures
        faint = palette.soft if here else palette.faint
        off = tracker.condition is Condition.OFF
        dim = faint if off else palette.soft
        strong = palette.text if here else dim
        name = clipped(tracker.name, columns.state - 5)
        ink = palette.text if here or not off else palette.faint
        frame.write(3, y, name, ink, bold=here)
        frame.write_right(
            columns.torrents_end, y, counted(figures.torrent_count), dim
        )
        x = columns.state
        if tracker.condition.sign:
            ink = palette.warning
            if tracker.condition is Condition.SILENT:
                ink = palette.error
            x = frame.write(x, y, tracker.condition.sign, ink, bold=True) + 1
        frame.write(x, y, tracker.said, dim)
        self._draw_flow(frame, columns, y, tracker, faint)
        scale.draw(frame, columns.balance, y, tracker, dim=off)
        buffer = signed_size(figures.buffer_bytes)
        figure(frame, columns.buffer_end, y, buffer, strong)
        said = ratio(figures.aggregate_ratio)
        frame.write_right(columns.ratio_end, y, said, strong)

    def _draw_flow(
        self,
        frame: Frame,
        columns: _Columns,
        y: int,
        tracker: Tracker,
        faint: Colour,
    ) -> None:
        """The wave goes the way most moves; the balance keeps the other."""
        sent, received = self._sums.now(tracker.identity)
        rate = max(sent, received)
        if rate <= 0:
            return
        receives = received > sent
        trail = [
            (0.0, down) if receives else (up, 0.0)
            for up, down in self._sums.of(tracker.identity)
        ]
        wave(
            frame,
            columns.flow,
            y,
            columns.wave,
            trail,
            above=0 if receives else 1,
            below=1 if receives else 0,
            floor=_QUIET_RATE,
        )
        palette = frame.palette
        ramp = palette.download if receives else palette.upload
        arrow = "↓" if receives else "↑"
        frame.write(columns.arrow, y, arrow, mix(faint, ramp[1], 0.7))
        glow = min(1.0, 0.45 + 0.8 * strength(rate, 9 * 1024**2))
        said = rounded(format_byte_rate(int(rate)).replace("iB/s", ""))
        figure(frame, columns.rate_end, y, said, mix(faint, ramp[1], glow))

    # -- keys ----------------------------------------------------------------

    def hints(self) -> Sequence[Hint | None]:
        if not self._all:
            return (None, Hint("?", "Help"))
        return (
            Hint("↑↓", "Move"),
            Hint("←→", "Sort"),
            Hint(BOTH_TABS, "View"),
            *([Hint("esc", "Back")] if self._view else ()),
            None,
            Hint("?", "Help"),
        )

    def press_key(self, key: str) -> bool:
        if self._listing.press_key(key):
            return True
        if key in ("tab", "shift+tab"):
            self._show_view(self._view + (1 if key == "tab" else -1))
        elif key == "escape" and self._view:
            self._show_view(0)
        elif key in ("left", "right"):
            step = 1 if key == "right" else -1
            here = ORDERS.index(self.order)
            self._sort_by(ORDERS[(here + step) % len(ORDERS)])
        else:
            return False
        return True

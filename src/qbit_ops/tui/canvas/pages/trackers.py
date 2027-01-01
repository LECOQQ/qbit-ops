"""The trackers: the list above, the one under the cursor below."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from itertools import chain
from operator import is_
from typing import Literal

from qbit_core.features.trackers import normalize_tracker_host, without_keys
from qbit_core.shared.parsers import format_byte_rate
from qbit_core.shared.query import parse_query
from qbit_core.shared.selection import TorrentFilter
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas import narrow, together
from qbit_ops.tui.canvas.chrome import BOTH_TABS, Hint, Zone
from qbit_ops.tui.canvas.colours import Colour, along, mix
from qbit_ops.tui.canvas.figures import counted, plural, ratio, rounded
from qbit_ops.tui.canvas.flow import strength
from qbit_ops.tui.canvas.frame import (
    Frame,
    bounded,
    clipped,
    spelled,
    width_of,
)
from qbit_ops.tui.canvas.listing import (
    Listing,
    View,
    draw_cursor,
    draw_position,
    draw_views,
    fade_end,
)
from qbit_ops.tui.canvas.menu import Entry, Menu
from qbit_ops.tui.canvas.pages import trackers_small
from qbit_ops.tui.canvas.pages.space_data import LEGEND, Kind
from qbit_ops.tui.canvas.pages.trackers_data import (
    BY_STATE,
    ORDERS,
    VIEWS,
    Condition,
    Marks,
    Order,
    Sums,
    Tracker,
    arranged,
    fit_marks,
    marked,
    merged,
    not_read,
    seeding_time,
    signed_size,
    silent_since,
    size,
    trackers_of,
    verdict,
)
from qbit_ops.tui.canvas.palettes import Palette
from qbit_ops.tui.canvas.stage import Page, Stage, reason
from qbit_ops.tui.canvas.strokes import figure, wave
from qbit_ops.tui.canvas.window import Value, capped, draw_box
from qbit_ops.tui.canvas.windows.tracker_change import (
    AddressSheet,
    PasskeySheet,
    RemoveWindow,
)
from qbit_ops.tui.data import TrackerReading
from qbit_ops.tui.state import ConnectionState, TuiController

_QUIET_RATE = 1024**2
#: Columns the legend takes on the left of the marks.
_LEGEND = 28
#: The cells of the State title, its sorting arrow included.
_STATE_TITLE = len("State ↓")


def _lent_to_names(trackers: Sequence[Tracker], name: int, state: int) -> int:
    """The cells names of `name` cells can take from a State column of `state`
    cells: what the longest name lacks, as far as State leaves them free."""
    lacks = max(width_of(bounded(one.name)) for one in trackers) - name
    said = max(
        width_of(one.said) + (2 if one.condition.sign else 0)
        for one in trackers
    )
    return max(0, min(lacks, state - max(said, _STATE_TITLE)))


#: How many torrents of each kind, and their grid.
type _Laid = tuple[list[tuple[Kind, int]], Marks]


def _mark_inks(palette: Palette) -> dict[Kind, Colour]:
    return {
        Kind.FAILING: palette.error,
        Kind.LOST: palette.warning,
        Kind.SENDING: palette.upload[1],
        Kind.RECEIVING: palette.download[1],
        Kind.QUIET: mix(palette.background, palette.faint, 0.75),
        Kind.STOPPED: mix(palette.background, palette.faint, 0.6),
    }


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

    def lending_to_names(
        self, trackers: Sequence[Tracker], *, arrowed: bool
    ) -> _Columns:
        """State starts further right while a name lacks cells it leaves
        free. No other column moves. `arrowed` says that an arrow stands
        before the Torrents title, which then starts two cells sooner."""
        counts = max(
            width_of(counted(one.figures.torrent_count)) for one in trackers
        )
        title = self.torrents_end - len("Torrents") - (2 if arrowed else 0)
        # What is said goes one cell under that title at most, and stops two
        # cells short of the counts.
        end = min(title + 1, self.torrents_end - counts - 2)
        lent = _lent_to_names(trackers, self.state - 5, end - self.state)
        # The State title stops one cell short of the Torrents one.
        titled = title - 1 - _STATE_TITLE - self.state
        return replace(self, state=self.state + min(lent, titled))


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


def _same(found: Sequence[object], held: Sequence[object]) -> bool:
    """Whether the very same readings are held, none gone and none more."""
    return len(found) == len(held) and all(map(is_, found, held))


def _ask_again(
    stage: Stage, controller: TuiController, hashes: tuple[str, ...]
) -> int | None:
    """Reannounce what one instance holds of a tracker; `None` when not
    sent."""
    mutations = controller.mutations
    read = mutations.collect_aim_read(still_wanted=lambda: not stage.leaving())
    plan = mutations.build_bulk_plan("reannounce", hashes, read=read)
    sent = mutations.apply_bulk_plan(
        plan,
        should_proceed=lambda: (
            not stage.leaving()
            and read.client_identity
            == controller.client_identity
            == controller.listed_client_identity
        ),
    )
    return len(plan.changes) if sent else None


#: What came of reannouncing on one instance: how many, or why not.
_Reannounced = tuple[together.Member, int | None, str]


def _ask_each(
    stage: Stage, asked: Sequence[tuple[together.Member, tuple[str, ...]]]
) -> list[_Reannounced]:
    replies: list[_Reannounced] = []
    for member, hashes in asked:
        try:
            count = _ask_again(stage, member.controller, hashes)
        except Exception as error:
            replies.append((member, None, without_keys(reason(error))))
        else:
            replies.append((member, count, ""))
    return replies


def _tell_reannounced(
    stage: Stage,
    tracker: str,
    replies: list[_Reannounced],
    error: Exception | None,
) -> None:
    """One sentence for what went through, one per instance for what did
    not."""
    stage.refresh()
    if error is not None:
        stage.warn(f"{tracker}: {without_keys(reason(error))}")
        return
    done, lines = 0, list[str]()
    for member, count, why in replies:
        journal = member.controller.journal_failure
        wrong = why
        if not wrong and count is None:
            wrong = "not reannounced"
        elif not wrong and journal is not None:
            wrong = spelled(journal)
        done += count or 0
        if wrong:
            where = f"On {spelled(member.name)}" if member.name else tracker
            lines.append(f"{where}: {wrong}")
    # With nothing to say otherwise, that none was asked is said.
    if done or not lines:
        lines.insert(0, f"Reannounced {plural(done, 'torrent')} of {tracker}")
        if len(lines) == 1:
            stage.tell(lines[0])
            return
    stage.warn(". ".join(lines))


class TrackersPage(Page):
    title = "Trackers"
    keys = (
        ("Move", "↑ ↓"),
        ("Sort by Column", "← →"),
        ("Next View", "tab"),
        ("Previous View", "shift tab"),
        ("Show Torrents", "enter"),
        ("All Trackers", "esc"),
        None,
        ("Actions", "a"),
        ("Suggested Action", "r"),
    )

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        self.order, self.reverse = BY_STATE, False
        self._view = 0
        #: What was last read from each instance on screen, and the one
        #: reading it adds up to.
        self._reading: tuple[object, ...] = ()
        self._status: tuple[object, ...] = ()
        self._merged: TrackerReading | None = None
        self._all: list[Tracker] = []
        self._trackers: dict[str, Tracker] = {}
        self._torrents: dict[str, TorrentSnapshot] = {}
        self._listing = Listing()
        self._sums = Sums()
        #: The hosts the search of the Torrents page knows, and why it cannot
        #: show the torrents of a line, worked out once per reading.
        self._hosts: tuple[str, ...] = ()
        self._unsearchable: dict[str, str] = {}
        #: Another tab is open: nothing is worked out for this one.
        self._away = True
        #: Whether the last image took the small layout.
        self._small = False
        #: Beside the line under the cursor, where its menu opens.
        self._menu_at = (0, 0)
        #: The marks last laid out, from what, and in what room.
        self._marks: (
            tuple[tuple[object, ...], tuple[int, int], _Laid] | None
        ) = None

    # -- the list ------------------------------------------------------------

    def advance(self, dt: float) -> None:
        if not self._away:
            self._read()

    def leave(self) -> None:
        self._away = True

    def _come_back(self) -> None:
        if not self._away:
            return
        self._away = False
        # A wave never joins readings across one that was not taken.
        found = together.members(self.stage)
        if not _same([each.state.status for each in found], self._status):
            self._sums = Sums()
        self._read()

    def _read(self) -> None:
        found = together.members(self.stage)
        trackers = tuple(each.state.trackers for each in found)
        status = tuple(each.state.status for each in found)
        read = not _same(trackers, self._reading)
        listed = not _same(status, self._status)
        if not read and not listed:
            return
        self._reading, self._status = trackers, status
        if listed:
            self._torrents = {
                together.key(each.name, torrent.hash): torrent
                for each in found
                for torrent in each.controller.library
            }
        # An instance without a reading counts its library as not read.
        unsized = together.shown(self.stage) and any(
            each.current is None for each in trackers
        )
        if read or (listed and unsized):
            reading = trackers[0].current
            if together.shown(self.stage):
                reading = merged(
                    [
                        (
                            each.name,
                            each.state.trackers.current,
                            len(each.controller.library),
                        )
                        for each in found
                    ]
                )
            self._merged = reading
            self._all = [] if reading is None else trackers_of(reading)
            hosts = () if reading is None else reading.hosts.values()
            self._hosts = tuple(dict.fromkeys(chain.from_iterable(hosts)))
            self._unsearchable = {}
        unmeasured = not any(self._sums.of(one.key) for one in self._all)
        if listed or unmeasured:
            self._sums.record(self._all, self._torrents)
        self._arrange()

    def _arrange(self) -> None:
        kept = VIEWS[self._view][1]
        trackers = arranged(
            filter(kept, self._all), self.order, reverse=self.reverse
        )
        self._trackers = {tracker.key: tracker for tracker in trackers}
        self._listing.show(tuple(self._trackers))

    @property
    def current(self) -> Tracker | None:
        key = self._listing.current
        return None if key is None else self._trackers[key]

    def open_on(self, key: str) -> None:
        """Every tracker by state, the cursor on the tracker at host `key`."""
        self._view, self.order, self.reverse = 0, BY_STATE, False
        self._listing.reset(key)
        self._come_back()
        self._arrange()

    def reset(self) -> None:
        self._view, self.order, self.reverse = 0, BY_STATE, False
        self._listing.reset()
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
        self._come_back()
        self._small = narrow.small(frame.width, frame.height)
        if not self._all:
            self._draw_nothing(frame)
            return []
        if self._small:
            return self._draw_small(frame)
        arrowed = self.order.field == "torrents"
        columns = _Columns.of(frame.width).lending_to_names(
            self._all, arrowed=arrowed
        )
        listing = self._listing
        rows = max(1, min(len(self._all), frame.height - 28))
        step = 2 if 2 * len(self._all) <= frame.height - 32 else 1
        listing.fit(rows)
        zones = self._draw_top(frame)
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
        current = self.current
        if current is None:
            self._draw_no_line(frame)
            return zones
        line = 4 + step + step * (listing.cursor - listing.shown.start)
        self._menu_at = columns.torrents_end + 1, line
        return zones + self._draw_detail(frame, current, end + 2)

    def _draw_top(self, frame: Frame) -> list[Zone]:
        """The views, and what the counts leave out."""
        views = [
            View(title, sum(map(kept, self._all)), alarms=title == "Needs you")
            for title, kept in VIEWS
        ]
        zones = draw_views(frame, 2, views, self._view, self._show_view)
        if unread := self._unread():
            said, ink = f"! {unread}", frame.palette.warning
            frame.write_right(frame.width - 2, 2, said, ink)
        return zones

    def _draw_small(self, frame: Frame) -> list[Zone]:
        columns, listing = narrow.tracker_columns(frame.width), self._listing
        start, end = columns.spans["state"]
        lent = _lent_to_names(self._all, columns.name, end - start)
        columns = narrow.TrackerColumns(
            columns.name + lent, {**columns.spans, "state": (start + lent, end)}
        )
        rows = narrow.tracker_rows(frame.height, len(self._all))
        listing.fit(rows)
        zones = self._draw_top(frame)
        zones += trackers_small.draw_titles(
            frame,
            columns,
            self.order,
            reverse=self.reverse,
            press=self._press_title,
        )
        for number, line in enumerate(listing.shown):
            tracker, y = self._trackers[listing.keys[line]], 5 + number
            here = line == listing.cursor
            if here:
                draw_cursor(frame, y, frame.width)
            now = self._sums.now(tracker.key)
            trackers_small.draw_row(
                frame, columns, self.order, y, tracker, now, here=here
            )
            press = partial(listing.go_to, line)
            zones.append(Zone(0, y, frame.width, y + 1, press))
        fade_end(frame, listing, 5, frame.width)
        end = 5 + rows
        draw_position(frame, listing, end, frame.width)
        current = self.current
        if current is None:
            self._draw_no_line(frame)
            return zones
        line = 5 + listing.cursor - listing.shown.start
        self._menu_at = columns.spans["torrents"][1] + 1, line
        told = verdict(current, self._torrents, self._since(current))
        return zones + trackers_small.draw_detail(
            frame,
            current,
            told,
            end + 1,
            remedy=self._remedy(current),
            trail=self._sums.of(current.key),
            now=self._sums.now(current.key),
            floor=_QUIET_RATE,
        )

    def _unread(self) -> str:
        """How much of the library the counts leave out, or nothing."""
        reading = self._merged
        if reading is None or not reading.partial:
            return ""
        return f"{plural(not_read(reading), 'torrent')} not read"

    def _draw_nothing(self, frame: Frame) -> None:
        failures = (
            each.state.trackers.failure for each in together.members(self.stage)
        )
        failure = next(filter(None, failures), None)
        said = "Reading the trackers…"
        if failure is not None:
            said = f"Trackers not read: {spelled(failure)}"
        elif unread := self._unread():
            said = unread
        elif self._merged is not None:
            said = "No tracker yet"
        frame.write(3, 6, clipped(said, frame.width - 6), frame.palette.soft)

    def _draw_no_line(self, frame: Frame) -> None:
        palette = frame.palette
        if VIEWS[self._view][0] != "Needs you":
            frame.write(3, 6, "No tracker here", palette.soft)
            return
        count = len(self._all)
        said = "No tracker needs you."
        if all(one.condition is Condition.WORKING for one in self._all):
            said = f"All {counted(count)} trackers answer."
            if count == 1:
                said = "The one tracker answers."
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
        sent, received = self._sums.now(tracker.key)
        rate = max(sent, received)
        if rate <= 0:
            return
        receives = received > sent
        trail = [
            (0.0, down) if receives else (up, 0.0)
            for up, down in self._sums.of(tracker.key)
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

    # -- the tracker under the cursor ----------------------------------------

    def _since(self, tracker: Tracker) -> str:
        """When the history says this tracker stopped answering: the
        earliest of the instances where it does not, and nothing unless each
        of them saw it begin."""
        host = tracker.figures.identity
        silences: list[tuple[int, str]] = []
        for member in together.members(self.stage):
            reading = member.state.trackers.current
            if reading is None or reading.answers.get(host) is not False:
                continue
            history = member.state.history.current
            if history is None or history.state is None:
                return ""
            if not history.state.saw_start(host):
                return ""
            silence = history.state.silent_trackers[host]
            said = silent_since(silence, reading.report.generated_at)
            if not said:
                return ""
            silences.append((silence.since, said))
        return min(silences)[1] if silences else ""

    def _draw_detail(
        self, frame: Frame, tracker: Tracker, y: int
    ) -> list[Zone]:
        """What happens and what to do, the figures and the torrents, then
        the flow."""
        palette, zones = frame.palette, []
        told = verdict(tracker, self._torrents, self._since(tracker))
        sign, phrase, advice, answer = told
        x = 2
        if sign:
            ink = palette.warning
            if tracker.condition is Condition.SILENT:
                ink = palette.error
            x = frame.write(x, y + 1, sign, ink, bold=True) + 1
        remedy, room = self._remedy(tracker), frame.width - 2 - x
        if remedy:
            said, _, press = remedy
            start, end = frame.width - max(20, len(said) + 8), frame.width - 2
            room = start - 2 - x
            draw_box(frame, start, y, end - start, 1, palette.border)
            frame.write_centred(
                start, y + 1, end - start, said, palette.text, bold=True
            )
            zones.append(Zone(start, y, end, y + 3, press))
        name = clipped(tracker.name, x - 2 + room)
        frame.write(2, y, name, palette.text, bold=True)
        ink = palette.text if sign else palette.soft
        frame.write(x, y + 1, clipped(phrase, room), ink)
        said = capped(answer, room, 2) + [clipped(advice, room)] * bool(advice)
        for line, text in enumerate(said, start=y + 2):
            frame.write(x, line, text, palette.faint)
        # Two boxes of one height, a line for each kind of torrent at least,
        # then the wave in what is left.
        lines = max(len(LEGEND), min(10, (frame.height - 11 - y) // 3))
        top = y + 4 + max(1, len(said))
        if top + lines + 2 > frame.height - 2:
            return zones
        left = 36 + min(10, (frame.width - 120) // 6)
        self._draw_figures(frame, tracker, top, left, lines)
        self._draw_marks(frame, tracker, top, 4 + left, lines)
        self._draw_wave(frame, tracker, top + lines + 2)
        return zones

    def _draw_figures(
        self,
        frame: Frame,
        tracker: Tracker,
        top: int,
        width: int,
        lines: int,
    ) -> None:
        palette, figures = frame.palette, tracker.figures
        frame.write(3, top - 1, "Details", palette.faint)
        draw_box(frame, 2, top, width, lines, palette.line)
        alone = counted(figures.exclusive_torrent_count)
        seeded = seeding_time(figures.seeding_time_total_seconds)
        for row, value in enumerate(
            (
                Value("Only on This Tracker", alone),
                Value("Size", size(figures.total_size_bytes)),
                Value("Sent", size(figures.uploaded_bytes), palette.upload[1]),
                Value(
                    "Received",
                    size(figures.downloaded_bytes),
                    palette.download[1],
                ),
                Value("Total Seeding Time", seeded),
            ),
            start=top + 1,
        ):
            value.draw(frame, 5, row, width - 6)

    def _draw_marks(
        self,
        frame: Frame,
        tracker: Tracker,
        top: int,
        x: int,
        lines: int,
    ) -> None:
        palette = frame.palette
        width = frame.width - 2 - x
        frame.write(x + 1, top - 1, "Torrents", palette.faint)
        draw_box(frame, x, top, width, lines, palette.line)
        grid, room = x + _LEGEND, width - _LEGEND - 3
        if room < 2:
            return
        counts, marks = self._laid(tracker, room, lines)
        said = "One mark per torrent"
        if marks.per_mark > 1:
            said = f"One mark for {counted(marks.per_mark)} torrents"
        frame.write(grid, top - 1, said, palette.faint)
        inks = _mark_inks(palette)
        for row, (kind, count) in enumerate(counts, start=top + 1):
            sign, title = LEGEND[kind]
            frame.write(x + 3, row, sign, inks[kind], bold=True)
            frame.write(x + 5, row, title, palette.soft)
            frame.write_right(x + 26, row, counted(count), palette.text)
        shown = marks.cells[: marks.columns * lines]
        for number, (glyph, kind, moved) in enumerate(shown):
            ink = inks[kind]
            if moved:
                glow = 0.55 + 0.45 * strength(moved, 9 * 1024**2)
                ink = mix(palette.faint, ink, glow)
            row, column = divmod(number, marks.columns)
            frame.write(grid + marks.step * column, top + 1 + row, glyph, ink)

    def _laid(self, tracker: Tracker, width: int, lines: int) -> _Laid:
        """Sorting a large library is done once per reading, not per image."""
        source = tracker, self._torrents, self._merged
        fitted = width, lines
        if self._marks is not None:
            held, held_fitted, laid = self._marks
            if all(map(is_, held, source)) and held_fitted == fitted:
                return laid
        kinds = marked(*source)
        laid = (
            [(kind, len(torrents)) for kind, torrents in kinds],
            fit_marks(kinds, width, lines),
        )
        self._marks = source, fitted, laid
        return laid

    def _draw_wave(self, frame: Frame, tracker: Tracker, y: int) -> None:
        """What is sent above the axis, what is received under it."""
        palette = frame.palette
        height = min(14, frame.height - 4 - y)
        if height < 1:
            return
        x = frame.write(3, y, "Flow", palette.faint) + 3
        width = frame.width - 4
        trail = self._sums.of(tracker.key)[-2 * width :]
        sent = max((up for up, _ in trail), default=0.0)
        received = max((down for _, down in trail), default=0.0)
        if max(sent, received) < 1:
            frame.write(x, y, "Nothing is moving", palette.soft)
            for column in range(2, 2 + width):
                frame.put(column, y + height, "─", palette.line)
            return
        up, down = self._sums.now(tracker.key)
        for arrow, ramp, rate, peak in (
            ("↑", palette.upload, up, sent),
            ("↓", palette.download, down, received),
        ):
            if peak >= 1:
                said = f"{arrow} {format_byte_rate(int(rate))}"
                x = frame.write(x, y, said, ramp[1], bold=True) + 3
        said = f"Peak {format_byte_rate(int(max(sent, received)))}"
        frame.write_right(frame.width - 3, y, said, palette.faint)
        below = 0
        if received >= 1:
            below = height if sent < 1 else max(1, height // 3)
        wave(
            frame,
            2,
            y + 1,
            width,
            trail,
            above=height - below,
            below=below,
            floor=_QUIET_RATE,
        )

    # -- acting on it --------------------------------------------------------

    def _no_search(self, tracker: Tracker) -> str:
        """Why the search of the Torrents page cannot hold the torrents of a
        line, no more and no less; empty when it can."""
        why = self._unsearchable.get(tracker.key)
        if why is None:
            why = self._unsearchable[tracker.key] = self._judge_search(tracker)
        return why

    def _judge_search(self, tracker: Tracker) -> str:
        reading = self._merged
        assert reading is not None
        host = tracker.identity
        if tracker.condition is Condition.OFF:
            return "off"
        # A search shows the host it holds: only one the list shows whole.
        if tracker.name != tracker.identity:
            return "hidden"
        # The filter keeps those with an address there that is not turned off.
        if reading.announcing.get(host, 0) != tracker.figures.torrent_count:
            return "some off"
        query = parse_query(
            f"tracker:{host}",
            known={"tracker": self._hosts},
            now=datetime.now().astimezone(),
            tracker_host=normalize_tracker_host,
        )
        # A host the search does not know may start the name of another.
        whole = query.filters == ((TorrentFilter(trackers=(host,)),),)
        return "" if whole else "unlisted"

    def _shows_the_lost(self, tracker: Tracker) -> bool:
        """Whether the search shows the unregistered torrents of a line, no
        more and no less."""
        figures = tracker.figures
        if not figures.unregistered_count or self._no_search(tracker):
            return False
        reading = self._merged
        assert reading is not None
        shown = figures.torrent_hashes & reading.unregistered
        return shown == figures.unregistered_hashes

    def _remedy(
        self, tracker: Tracker
    ) -> tuple[str, str, Callable[[], None]] | None:
        """What a line calls for: the words of its button, the word of the
        footer and what both do."""
        if not tracker.named:
            return None
        if tracker.condition is Condition.SILENT:
            replace = partial(self._change_address, tracker, "replace")
            return "Replace…", "Replace", replace
        if not self._shows_the_lost(tracker):
            return None
        lost = counted(tracker.figures.unregistered_count)
        show = partial(self._show_torrents, tracker, " state:unregistered")
        return f"Show {lost} Unregistered", "Unregistered", show

    def _show_torrents(self, tracker: Tracker, more: str = "") -> None:
        self.stage.go_to("Torrents", f"tracker:{tracker.identity}{more}")

    def _open_menu(self, tracker: Tracker) -> None:
        off = "off" if tracker.condition is Condition.OFF else ""
        replace = partial(self._change_address, tracker, "replace")
        add = partial(self._change_address, tracker, "add")
        groups = (
            (
                Entry(
                    "enter",
                    "Show Torrents",
                    partial(self._show_torrents, tracker),
                    off=self._no_search(tracker),
                ),
                Entry(
                    "n",
                    "Reannounce",
                    partial(self._reannounce, tracker),
                    off=off,
                ),
            ),
            (
                Entry("r", "Replace…", replace, off=off),
                Entry("s", "Add a Second Tracker…", add, off=off),
                Entry(
                    "k",
                    "Change Passkey…",
                    partial(self._change_passkey, tracker),
                    off=off,
                ),
            ),
            (
                Entry(
                    "d",
                    "Remove…",
                    partial(self._remove, tracker),
                    off=off,
                    danger=True,
                ),
            ),
        )
        self.stage.show(
            Menu(
                self.stage,
                tracker.name,
                groups,
                at=lambda: self._menu_at,
                lit=self._targeted,
            )
        )

    def _targeted(self) -> Collection[int]:
        """The line of the tracker a menu or a window is about."""
        return (self._menu_at[1],)

    def _holders(self, tracker: Tracker) -> list[together.Member]:
        """The instances a change of a tracker goes to, none while one is on
        screen: those which have it, and those not read yet. Never none of
        several, which would read as one."""
        if not together.shown(self.stage):
            return []
        host = tracker.figures.identity
        found = together.members(self.stage)
        return [
            member
            for member in found
            if (reading := member.state.trackers.current) is None
            or any(
                each.identity == host and each.torrent_count
                for each in reading.report.trackers
            )
        ] or found

    def _can_act(self) -> bool:
        if together.connection(self.stage) is ConnectionState.CONNECTED:
            return True
        self.stage.warn(
            "qBittorrent is not answering. Actions wait until it is back."
        )
        return False

    def _change_address(
        self, tracker: Tracker, kind: Literal["replace", "add"]
    ) -> None:
        if self._can_act():
            holders = self._holders(tracker)
            self.stage.show(
                AddressSheet(self.stage, tracker, kind, self._targeted, holders)
            )

    def _change_passkey(self, tracker: Tracker) -> None:
        if self._can_act():
            holders = self._holders(tracker)
            self.stage.show(
                PasskeySheet(self.stage, tracker, self._targeted, holders)
            )

    def _remove(self, tracker: Tracker) -> None:
        if self._can_act():
            holders = self._holders(tracker)
            self.stage.show(
                RemoveWindow(self.stage, tracker, self._targeted, holders)
            )

    def _reannounce(self, tracker: Tracker) -> None:
        """Changes nothing: asked at once, on the torrents as they are now,
        each instance those it holds."""
        if not self._can_act():
            return
        stage = self.stage
        lots: dict[str, list[str]] = {}
        for name in tracker.figures.torrent_hashes:
            instance, torrent = together.split(name)
            lots.setdefault(instance, []).append(torrent)
        # One gone silent since the reading is asked, and says so.
        asked = [
            (member, tuple(sorted(lots[member.name])))
            for member in together.every(stage)
            if member.name in lots
        ]

        ask = partial(_ask_each, stage, asked)
        told = partial(_tell_reannounced, stage, tracker.name)
        if not stage.run(ask, told):
            stage.warn("Not reannounced, another request is not over")

    # -- keys ----------------------------------------------------------------

    def hints(self) -> Sequence[Hint | None]:
        if not self._all:
            return (None, Hint("?", "Help"))
        current = self._actionable()
        remedy = self._remedy(current) if current else None
        lines = (Hint("↑↓", "Move"), Hint("←→", "Sort"))
        return (
            *(lines if self.current else ()),
            Hint(BOTH_TABS, "View"),
            *(
                [Hint("enter", "Torrents")]
                if current and not self._no_search(current)
                else ()
            ),
            *([Hint("esc", "Back")] if self._view else ()),
            None,
            *([Hint("r", remedy[1])] if remedy else ()),
            *((Hint("a", "Actions"), None) if current else ()),
            Hint("?", "Help"),
        )

    def _actionable(self) -> Tracker | None:
        """The line under the cursor, when a command can say which it is."""
        current = self.current
        return current if current and current.named else None

    def press_key(self, key: str) -> bool:
        self._come_back()
        if self._listing.press_key(key):
            return True
        current = self._actionable()
        if key == "a" and current:
            self._open_menu(current)
        elif key == "enter" and current and not self._no_search(current):
            self._show_torrents(current)
        elif key == "r" and current and (remedy := self._remedy(current)):
            remedy[2]()
        elif key in ("tab", "shift+tab"):
            self._show_view(self._view + (1 if key == "tab" else -1))
        elif key == "escape" and self._view:
            self._show_view(0)
        elif key in ("left", "right") and self.current:
            step = 1 if key == "right" else -1
            here = ORDERS.index(self.order)
            self._sort_by(ORDERS[(here + step) % len(ORDERS)])
        else:
            return False
        return True

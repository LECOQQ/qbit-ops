"""The first tab: where the library sends and receives, and what waits."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from itertools import zip_longest
from operator import is_
from typing import NamedTuple

from qbit_core.features.peers import PeerTraffic
from qbit_core.shared.parsers import format_byte_rate, format_bytes
from qbit_ops import __version__
from qbit_ops.tui.canvas import narrow, together
from qbit_ops.tui.canvas.atlas import load_atlas
from qbit_ops.tui.canvas.camera import Camera
from qbit_ops.tui.canvas.chrome import BOTH_TABS, Hint, Zone
from qbit_ops.tui.canvas.colours import Colour, eased, mix
from qbit_ops.tui.canvas.figures import (
    counted,
    plural,
    ratio,
    short_rate,
)
from qbit_ops.tui.canvas.flow import CountryFlow, Flow, strength
from qbit_ops.tui.canvas.frame import Frame, clipped
from qbit_ops.tui.canvas.globe import TILT, TURN, Sphere
from qbit_ops.tui.canvas.limits import switch_limits
from qbit_ops.tui.canvas.pages import overview_small
from qbit_ops.tui.canvas.pages.overview_data import (
    ATTENTION_SHOWN,
    Attention,
    CountryView,
    OverviewData,
    Severity,
    Source,
    merged_traffic,
    rate_words,
    read_country,
    read_overview,
    read_together,
    short_paths,
)
from qbit_ops.tui.canvas.sizing import Sizing, by_instance, freed_words
from qbit_ops.tui.canvas.stage import DRIFTING, MOVING, STILL, Page, Stage
from qbit_ops.tui.canvas.strokes import bar, draw_name, figure, wave
from qbit_ops.tui.canvas.windows.peers import PeersWindow
from qbit_ops.tui.canvas.windows.statistics import StatisticsWindow

#: The rate that fills the graph of a quiet library.
_QUIET_RATE = 256 * 1024
#: The torrents at work shown of a country.
_MOVING_SHOWN = 4
#: Seconds without a measure after which the last rates are not current.
_RATES_HOLD = 5
_FADE = 0.6

_NEEDS, _MOVING, _LIBRARY, _DISKS = 3, 13, 20, 27

_NO_PEERS = PeerTraffic()


class _Entry(NamedTuple):
    """One thing the right column opens, and the lines it takes."""

    section: str
    top: int
    lines: int
    press: Callable[[], object]


@dataclass(frozen=True)
class _Layout:
    """Where everything goes: the globe takes the room the columns leave.

    `left` and `right` are the widths of the two columns, `wave` the
    lines of each half of the graph, `listed` the countries in view.
    """

    width: int
    height: int
    left: int
    right: int
    wave: int
    listed: int

    @classmethod
    def of(cls, width: int, height: int) -> _Layout:
        more = max(0, width - 120)
        wave_rows = 2 + (height >= 44) + (height >= 54)
        return cls(
            width=width,
            height=height,
            left=24 + min(16, more // 5),
            right=26 + min(14, more // 6),
            wave=wave_rows,
            listed=max(8, height - 24 - 2 * wave_rows),
        )

    @property
    def countries_top(self) -> int:
        return 13 + 2 * self.wave

    @property
    def right_start(self) -> int:
        return self.width - 2 - self.right

    def sphere(self) -> Sphere:
        start, end = self.left + 5, self.width - 3 - self.right
        inside = 2 * (self.height - 4)
        radius = min(end - start - 1.5, inside - 6.5, 112)
        return Sphere(radius, start + end, inside + 8, load_atlas())


class OverviewPage(Page):
    title = "Overview"
    shows_peers = True
    keys = (
        ("Choose a Country", "↑ ↓"),
        ("Turn the Globe", "← →"),
        ("Next Section", "tab"),
        ("Previous Section", "shift tab"),
        ("Open", "enter"),
        ("Back to the Traffic", "esc"),
        None,
        ("Arriving or Sending", "← →"),
        ("Alternative Limits", "space"),
    )

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        self._world = load_atlas()
        self._camera = Camera(self._world, calm=stage.calm)
        self._flow = Flow(calm=stage.calm)
        self._size = (narrow.FULL_WIDTH, narrow.FULL_HEIGHT)
        self._small = False
        #: Where a small window lists the countries, when it has room.
        self._place: narrow.Countries | None = None
        self._layout = _Layout.of(*self._size)
        self._sphere = self._layout.sphere()
        self._age = 0.0
        self._told_at: float | None = None
        self._chosen_at = 0.0
        #: What the data was last read from, and the peers last merged.
        self._read: tuple[object, ...] = ()
        self._peers: list[tuple[str, PeerTraffic]] = []
        self._merged: PeerTraffic | None = None
        #: The country chosen, what it was last read from, and the most
        #: lines each of its parts had.
        self._view = CountryView()
        self._viewed: tuple[object, ...] = ()
        self._tallest = 0, 0, 0
        self._data = OverviewData()
        #: Whether "Sending" was asked for, or "Arriving". Neither at first.
        self._asked: bool | None = None
        #: The unregistered torrents of each instance, and their sizing.
        self._lost: dict[str, tuple[str, ...]] = {}
        self._sizing = Sizing(self)
        self._owed = False
        self._order: list[str] = []
        self._line: int | None = None
        self._grabbed: tuple[int, int] | None = None
        self._dragged = False
        self._moved_at = 0.0

    # -- time --------------------------------------------------------------

    def advance(self, dt: float) -> None:
        self._age += dt
        self._read_again()
        self._owed = self._sizing.ask(self._lost)
        traffic = self._traffic()
        if not self.stage.peers_by_country:
            traffic = _NO_PEERS
        # Settings may stop or start what moves while the page is kept.
        self._flow.calm = self._camera.calm = self.stage.calm
        self._flow.advance(dt, traffic)
        self._camera.advance(dt, self._flow.traffic())
        self._rank_countries()

    def _read_again(self) -> None:
        """Read the overview when something it shows has changed."""
        found = together.members(self.stage)
        if all(member.state.status is None for member in found):
            return
        read = tuple(
            part
            for member in found
            for part in (
                member.state.status,
                member.state.trackers,
                member.state.free_space,
                member.state.connection,
                member.state.history,
            )
        )
        if len(read) == len(self._read) and all(map(is_, read, self._read)):
            return
        self._read = read
        if together.shown(self.stage):
            self._data = read_together(self._sources())
        else:
            controller = self.stage.controller
            self._data = read_overview(controller.state, controller.library)
        lost = (name for one in self._data.attention for name in one.lost)
        self._lost = by_instance(tuple(lost))
        if self._told_at is None:
            self._told_at = self._age

    def _sources(self) -> list[Source]:
        return [
            Source(each.name, each.state, each.controller.library)
            for each in together.members(self.stage)
        ]

    def _country(self, code: str) -> CountryView:
        """What is said of the country chosen, read once per reading. Kept
        as it was while its last peers fade."""
        traffic, sources = self._traffic(), self._sources()
        read = (
            traffic,
            *(source.library for source in sources),
            *(source.state.trackers.current for source in sources),
        )
        seen = self._viewed
        if len(read) == len(seen) and all(map(is_, read, seen)):
            return self._view
        self._viewed = read
        for country in traffic.countries if traffic else ():
            if country.code == code:
                self._view = view = read_country(country, sources)
                moving, clients, found = self._tallest
                self._tallest = (
                    max(moving, len(view.moving[:_MOVING_SHOWN])),
                    max(clients, len(view.clients)),
                    max(found, len(view.found)),
                )
        return self._view

    def _traffic(self) -> PeerTraffic | None:
        """The peers last read, those of every instance merged by
        country."""
        if not together.shown(self.stage):
            return self.stage.state.peer_traffic
        read = [
            (member.name, traffic)
            for member in together.members(self.stage)
            if (traffic := member.state.peer_traffic) is not None
        ]
        # Merged once per reading: it is asked for at every image.
        if len(read) != len(self._peers) or any(
            new[1] is not old[1]
            for new, old in zip(read, self._peers, strict=True)
        ):
            self._peers = read
            self._merged = merged_traffic(read) if read else None
        return self._merged

    def _rates(self) -> list[tuple[float, float] | None]:
        """The rates of each second, those of every instance summed."""
        found = together.members(self.stage)
        series = [
            [
                None if up is None or down is None else (float(up), float(down))
                for up, down in zip(
                    member.state.rate_history.uploads,
                    member.state.rate_history.downloads,
                    strict=True,
                )
            ]
            for member in found
        ]
        # The second asked just now waits for every answer.
        if any(rates and rates[-1] is None for rates in series):
            series = [rates[:-1] for rates in series]
        summed: list[tuple[float, float] | None] = []
        for second in zip_longest(*(reversed(rates) for rates in series)):
            known = [each for each in second if each is not None]
            summed.append(
                (sum(up for up, _ in known), sum(down for _, down in known))
                if known
                else None
            )
        summed.reverse()
        return summed

    def _rank_countries(self) -> None:
        countries, chosen = self._flow.countries, self._camera.country
        if not self.stage.peers_by_country:
            countries = {}  # the globe's arcs still fade: none is chosen
        if chosen is not None and chosen not in countries:
            self._camera.choose(chosen := None)
        ranked = sorted(
            countries,
            key=lambda code: (-self._camera.share_of(code), code),
        )
        if chosen is not None:
            # The list holds still under the cursor: newcomers go last.
            kept = [code for code in self._order if code in countries]
            ranked = kept + [code for code in ranked if code not in kept]
        self._order = ranked

    def pace(self) -> float:
        told = self._told_at
        if (
            self._age < 2
            or self._flow.appearing
            or self._camera.busy
            or (told is not None and self._age - told < 2.5)
            or self._age - self._chosen_at < 0.5
            or self._owed
        ):
            return MOVING
        if self._flow.moving:
            return DRIFTING
        if self._camera.calm:
            return STILL
        drift = self._camera.seconds_to_next(TILT, TURN)
        return max(DRIFTING, min(STILL, drift))

    def _since(self, moment: float | None, delay: float = 0.0) -> float:
        """How far something has appeared, `delay` seconds after `moment`."""
        if moment is None:
            return 0.0
        if self.stage.calm:
            return 1.0
        return (self._age - moment - delay) / _FADE

    # -- the image -----------------------------------------------------------

    def draw(self, frame: Frame) -> list[Zone]:
        self._fit(frame.width, frame.height)
        age = 60.0 if self.stage.calm else self._age
        camera = self._camera
        self._sphere.draw(
            frame,
            camera.latitude,
            camera.longitude,
            self._flow.glows(camera.country),
            daylight=round(12 * eased((age - 0.1) / 1.6)) / 12,
        )
        draw_name(frame, 2, 3, age)
        version = __version__
        frame.write_right(30, 6, version, frame.palette.faint)
        frame.appear(30 - len(version), 6, len(version), 1, (age - 1.2) / _FADE)
        if self._small:
            return self._draw_small(frame)
        self._draw_rates(frame)
        self._draw_countries(frame)
        if self._camera.country:
            self._draw_country(frame, self._camera.country)
            return []
        return self._draw_right(frame)

    def _draw_rates(self, frame: Frame) -> None:
        rates = self._rates()
        if not any(rates):
            return
        palette = frame.palette
        now = next(filter(None, reversed(rates[-_RATES_HOLD:])), None)
        for y, sign, way, label, ramp in (
            (8, "↑", 0, "upload", palette.upload),
            (9, "↓", 1, "download", palette.download),
        ):
            frame.write(2, y, sign, ramp[1])
            frame.write(16, y, label, palette.faint)
            if now is None:
                frame.write(4, y, "unknown", palette.faint)
                continue
            number, _, unit = format_byte_rate(int(now[way])).partition(" ")
            end = frame.write(4, y, f"{number:>5}", ramp[1], bold=True)
            frame.write(end + 1, y, unit, palette.faint)
        if self._data.limited:
            # One wider than the narrowest column, and nothing beside it.
            frame.write(2, 10, "Alternative limits are on", palette.warning)
        wave(
            frame,
            2,
            11,
            self._layout.left,
            rates,
            above=self._layout.wave,
            below=self._layout.wave,
            floor=_QUIET_RATE,
        )

    def _listed_flows(self) -> list[CountryFlow]:
        countries = self._flow.countries
        return [countries[code] for code in self._order if code in countries]

    def _draw_countries(self, frame: Frame) -> None:
        layout, palette = self._layout, frame.palette
        top, end = layout.countries_top, 2 + layout.left
        if not self.stage.peers_by_country:
            frame.write(2, top, "Countries are off", palette.faint)
            return
        flows = self._listed_flows()
        traffic = self._traffic()
        if traffic is None:
            found = together.members(self.stage)
            if any(each.state.peers_unread for each in found):
                said = "Peers could not be read"
                frame.write(2, top, said, palette.faint)
            return
        if not flows:
            self._draw_no_country(frame, top, traffic.unplaced_peers)
            return
        after = frame.write(2, top, counted(len(flows)))
        word = "country" if len(flows) == 1 else "countries"
        frame.write(after + 1, top, word, palette.faint)
        peers = plural(sum(flow.peers for flow in flows), "peer")
        figure(frame, end, top, peers, palette.text)

        chosen = self._camera.country
        first = 0
        if chosen in self._order:
            first = max(0, self._order.index(chosen) - layout.listed + 1)
        peak = max(_QUIET_RATE, max(flow.total for flow in flows))
        shown = flows[first : first + layout.listed]
        for y, flow in enumerate(shown, start=top + 2):
            self._draw_country_row(frame, y, flow, flow.code == chosen, peak)
        rest = len(flows) - first - len(shown)
        if rest > 0:
            said = f"+{rest} more"
            frame.write(2, top + 2 + len(shown), said, palette.faint)

    def _draw_no_country(self, frame: Frame, top: int, unplaced: int) -> None:
        palette = frame.palette
        if unplaced:
            frame.write(2, top, plural(unplaced, "peer"), palette.soft)
            said = "from no known country"
            frame.write(2, top + 1, said, palette.faint)
        else:
            frame.write(2, top, "No peer connected", palette.faint)

    def _draw_country_row(
        self, frame: Frame, y: int, flow: CountryFlow, chosen: bool, peak: float
    ) -> None:
        palette, end = frame.palette, 2 + self._layout.left
        if chosen:
            frame.write(0, y, "▎")
        name = clipped(self._world.name(flow.code), end - 12)
        ink = palette.text if chosen else palette.soft
        frame.write(2, y, name, ink, bold=chosen)
        for column, rate, ramp in (
            (end - 5, flow.sent, palette.upload),
            (end, flow.received, palette.download),
        ):
            glow = 0.35 + 0.65 * strength(rate, peak)
            ink = ramp[1] if chosen else mix(palette.faint, ramp[1], glow)
            frame.write_right(column, y, short_rate(rate), ink, bold=chosen)
        frame.appear(2, y, self._layout.left, 1, flow.reveal)

    # -- the right column ------------------------------------------------

    def _entries(self) -> list[_Entry]:
        data, found = self._data, []
        needs = [partial(self._open_attention, one) for one in data.attention]
        moving = [
            partial(self._open_torrent, one.torrent_hash)
            for one in data.moving(self._sends)
        ]
        if not moving and data.moving(not self._sends):
            # The section stays in reach, to go back to its other side.
            moving = [partial(self.stage.go_to, "Torrents")]
        if self._small:
            return self._small_entries(needs, moving)
        for section, top, presses in (
            ("Needs you", _NEEDS, needs),
            ("Arriving", _MOVING, moving),
        ):
            for number, press in enumerate(presses):
                found.append(_Entry(section, top + 2 + 2 * number, 2, press))
        found.append(_Entry("Library", _LIBRARY, 6, self._open_statistics))
        if data.disks:
            space = partial(self.stage.go_to, "Space")
            lines = 2 + self._disk_lines()
            found.append(_Entry("Disks", _DISKS, lines, space))
        return found

    @property
    def _sends(self) -> bool:
        """Whether "Sending" is shown: asked for, or all there is."""
        if self._asked is not None:
            return self._asked
        return not self._data.arriving and bool(self._data.sending)

    def _show_side(self, sends: bool) -> None:
        """The cursor stays in its section, whatever each side lists."""
        spot = self._spot()
        self._asked = sends
        if spot:
            self._line = self._top_of(*spot)

    def _on_moving(self) -> bool:
        spot = self._spot()
        return spot is not None and spot[0] == "Arriving"

    def _draw_sides(self, frame: Frame, x: int, y: int) -> list[Zone]:
        """The titles of both sides, the one shown brighter: a click shows
        the other."""
        palette, zones = frame.palette, []
        for sends, name in ((False, "Arriving"), (True, "Sending")):
            lit = sends == self._sends
            ink = palette.soft if lit else palette.faint
            end = frame.write(x, y, name, ink, bold=lit)
            press = partial(self._show_side, sends)
            zones.append(Zone(x, y, end, y + 1, press))
            x = end + 2
        return zones

    def _open_attention(self, attention: Attention) -> None:
        if attention.tracker:
            self.stage.go_to("Trackers", attention.tracker)
        else:
            self._open_torrent(attention.torrent_hash)

    def _open_torrent(self, torrent_hash: str) -> None:
        if torrent_hash:
            self.stage.go_to("Torrents", torrent_hash)
        else:
            self._open_statistics()

    def _cursor(self, entries: Sequence[_Entry]) -> int | None:
        """The entry under the cursor, which is a line of the screen: what
        was there may be gone, and the nearest one takes its place."""
        line = self._line
        # A small window before the first reading may list nothing.
        if line is None or not entries:
            return None
        return min(
            range(len(entries)), key=lambda k: abs(entries[k].top - line)
        )

    def _open_statistics(self) -> None:
        self.stage.show(StatisticsWindow(self.stage))

    def _line_of(self, top: int) -> int:
        """The line of the screen of what is placed at `top`: under four
        warnings, what follows them is a line lower, to stay apart."""
        if top >= _MOVING and len(self._data.attention) == ATTENTION_SHOWN:
            return top + 1
        return top

    def _draw_right(self, frame: Frame) -> list[Zone]:
        told = self._told_at
        if told is None:
            return []
        layout, entries = self._layout, self._entries()
        cursor = self._cursor(entries)
        here = entries[cursor] if cursor is not None else None
        x = layout.right_start
        zones = self._draw_sides(frame, x, self._line_of(_MOVING))
        for number, (top, draw) in enumerate(
            (
                (_NEEDS, self._draw_attention),
                (_MOVING, self._draw_moving),
                (_LIBRARY, self._draw_library),
                (_DISKS, self._draw_disks),
            )
        ):
            line = self._line_of(top)
            draw(frame, x, line, self._line_of(here.top) if here else None)
            part = self._since(told, 0.3 * number)
            lines = 10 if top == _NEEDS else 7
            if top == _DISKS:
                lines = 2 + self._disk_lines()
            frame.appear(x, line, layout.right, lines, part)
        if here is not None:
            frame.write(x - 2, self._line_of(here.top), "▎")
        for one in entries:
            line = self._line_of(one.top)
            end = line + one.lines
            zones.append(Zone(x - 2, line, frame.width, end, one.press))
        return zones

    def _draw_attention(
        self, frame: Frame, x: int, top: int, here: int | None
    ) -> None:
        palette = frame.palette
        frame.write(x, top, "Needs you", palette.faint)
        if not self._data.attention:
            frame.write(x, top + 2, "nothing", palette.soft)
        for number, one in enumerate(self._data.attention):
            y = top + 2 + 2 * number
            ink = palette.warning
            if one.severity is Severity.ERROR:
                ink = palette.error
            frame.write(x, y, one.severity.value, ink, bold=True)
            frame.write(x + 2, y, one.title, bold=y == here)
            detail = (self._to_free(one) if one.lost else None) or one.detail
            frame.write(x + 2, y + 1, detail, palette.faint)

    def _to_free(self, attention: Attention) -> str | None:
        """What deleting the unregistered with their files would free,
        judged on each instance, `None` while nothing read says it."""
        said = self._freed(attention)
        return None if said is None else f"{said} to free"

    def _freed(self, attention: Attention) -> str | None:
        report = self._sizing.report(self._lost)[0]
        if report is None:
            return None
        return freed_words(report, at_least=attention.partial)

    def _draw_moving(
        self, frame: Frame, x: int, top: int, here: int | None
    ) -> None:
        palette, width, sends = frame.palette, self._layout.right, self._sends
        moving = self._data.moving(sends)
        if not moving:
            frame.write(x, top + 2, "nothing", palette.soft)
        ramp = palette.upload if sends else palette.download
        for number, one in enumerate(moving):
            y = top + 2 + 2 * number
            ink = ramp[1] if sends else palette.text
            start = figure(frame, x + width, y, one.said, ink)
            ink = palette.text if y == here else palette.soft
            name = clipped(one.name, start - x - 1)
            frame.write(x, y, name, ink, bold=y == here)
            bar(frame, x, y + 1, width, one.part, ramp)

    def _draw_library(
        self, frame: Frame, x: int, top: int, here: int | None
    ) -> None:
        palette, data = frame.palette, self._data
        end = x + self._layout.right
        self._draw_title(frame, x, top, "Library", here)
        said = f"{counted(data.seeding)} of {counted(data.torrents)}"
        frame.write(x, top + 2, "Seeding", palette.soft)
        frame.write_right(end, top + 2, said)
        for y, label, amount, ink in (
            (top + 3, "Sent", data.sent_bytes, palette.upload[1]),
            (top + 4, "Received", data.received_bytes, palette.download[1]),
        ):
            frame.write(x, y, label, palette.soft)
            if amount is None:
                frame.write_right(end, y, "–", palette.faint)
            else:
                start = figure(frame, end, y, format_bytes(amount), ink)
                if data.partial:
                    frame.write_right(start - 1, y, "≥", ink)
        frame.write(x, top + 5, "Ratio", palette.soft)
        frame.write_right(end, top + 5, ratio(data.ratio))

    def _disk_lines(self) -> int:
        """The lines under "Disks", above the line of the messages."""
        room = self._layout.height - 3 - (self._line_of(_DISKS) + 2)
        return min(len(self._data.disks), room)

    def _draw_disks(
        self, frame: Frame, x: int, top: int, here: int | None
    ) -> None:
        disks, lines = self._data.disks, self._disk_lines()
        if not disks:
            return
        self._draw_title(frame, x, top, "Disks", here)
        # Every save path is a line: only those drawn are formatted.
        shown = lines if lines == len(disks) else lines - 1
        said = [
            (
                "unknown"
                if disk.free_bytes is None
                else f"{format_bytes(disk.free_bytes)} free"
            )
            for disk in disks[:shown]
        ]
        end = x + self._layout.right
        room = self._layout.right - max(map(len, said), default=0) - 2
        labels = short_paths(tuple(disk.label for disk in disks[:shown]), room)
        for number, disk in enumerate(disks[:shown]):
            y, palette = top + 2 + number, frame.palette
            frame.write(x, y, labels[number], palette.soft)
            if disk.free_bytes is None:
                frame.write_right(end, y, said[number], palette.faint)
            else:
                figure(frame, end, y, said[number], palette.text)
        if shown < len(disks):
            more = f"+{len(disks) - shown} more"
            frame.write(x, top + 2 + shown, more, frame.palette.faint)

    def _draw_title(
        self, frame: Frame, x: int, y: int, text: str, here: int | None
    ) -> None:
        ink: Colour = frame.palette.text if y == here else frame.palette.faint
        frame.write(x, y, text, ink, bold=y == here)

    def _draw_country(self, frame: Frame, code: str) -> None:
        """The chosen country, in place of the right column."""
        layout, palette = self._layout, frame.palette
        flow, view = self._flow.countries[code], self._country(code)
        x = layout.right_start
        frame.write(
            x, 3, clipped(self._world.name(code), layout.right), bold=True
        )
        peers, count = plural(flow.peers, "peer"), view.torrents
        said = f"{peers}, {plural(count, 'torrent')}"
        frame.write(x, 4, said, palette.faint)
        y = 6
        for sign, rate, ramp in (
            ("↑", flow.sent, palette.upload),
            ("↓", flow.received, palette.download),
        ):
            if rate >= 1:
                number, _, unit = format_byte_rate(int(rate)).partition(" ")
                after = frame.write(x, y, sign, ramp[1]) + 1
                after = frame.write(after, y, number, ramp[1], bold=True) + 1
                frame.write(after, y, unit, palette.faint)
                y += 1
        if y == 6:
            frame.write(x, y, "Nothing moving", palette.faint)
        # A part keeps the lines it had: those under it stay where they are
        # when a torrent stops.
        top, (moving, clients, found) = 9, self._tallest
        if moving:
            self._draw_moving_now(frame, top, view)
            top += moving + 3
        self._draw_shares(frame, top, "Clients", view.clients, view.peers)
        top += clients + 3
        self._draw_shares(
            frame, top, "How They Found You", view.found, view.peers
        )
        self._draw_trackers(frame, top + found + 3, view.trackers)
        part = 1.0 if self.stage.calm else (self._age - self._chosen_at) / 0.35
        frame.appear(x, 3, layout.right, layout.height - 6, part)

    def _draw_moving_now(
        self, frame: Frame, top: int, view: CountryView
    ) -> None:
        palette, layout = frame.palette, self._layout
        x, end = layout.right_start, layout.width - 2
        frame.write(x, top, "Moving Now", palette.faint)
        if not view.moving:
            frame.write(x, top + 2, "nothing", palette.soft)
        moving = view.moving[:_MOVING_SHOWN]
        for line, (name, rate, sends) in enumerate(moving, start=top + 2):
            ramp = palette.upload if sends else palette.download
            start = figure(frame, end, line, rate_words(rate), ramp[1])
            frame.write(x, line, clipped(name, start - x - 1), palette.soft)

    def _draw_trackers(
        self, frame: Frame, top: int, trackers: Sequence[tuple[str, int]]
    ) -> None:
        """Those of the torrents exchanged with the country, in the lines
        left above the footer."""
        palette, layout = frame.palette, self._layout
        x, end, room = layout.right_start, layout.width - 2, layout.height - 5
        room -= top
        shown = trackers
        if len(trackers) > room:
            shown = trackers[: max(0, room - 1)]
        if not shown:
            return
        frame.write(x, top, "Trackers", palette.faint)
        frame.write_right(end, top, "torrents", palette.faint)
        for line, (host, count) in enumerate(shown, start=top + 2):
            start = frame.write_right(end, line, counted(count), palette.text)
            frame.write(x, line, clipped(host, start - x - 1), palette.soft)
        if len(shown) < len(trackers):
            more = f"+{len(trackers) - len(shown)} more"
            frame.write(x, top + 2 + len(shown), more, palette.faint)

    def _draw_shares(
        self,
        frame: Frame,
        top: int,
        title: str,
        rows: Sequence[tuple[str, int]],
        total: int,
    ) -> None:
        """A title, then a line per name: its share of `total` as a bar, and
        its count."""
        palette, layout = frame.palette, self._layout
        x, end = layout.right_start, layout.width - 2
        frame.write(x, top, title, palette.faint)
        digits = max((len(str(count)) for _, count in rows), default=1)
        width = min(layout.right - 20, layout.right - 17 - digits)
        ramp = (palette.faint, palette.soft, palette.text)
        for line, (name, count) in enumerate(rows, start=top + 2):
            frame.write(x, line, clipped(name, 15), palette.soft)
            bar(frame, x + 16, line, width, count / total, ramp)
            frame.write_right(end, line, str(count), palette.text)

    # -- the small window --------------------------------------------------

    def _fit(self, width: int, height: int) -> None:
        """Lay the page out for a window of this size. The cursor stays on
        the same line of the same section."""
        if (width, height) == self._size:
            return
        spot = self._spot()
        self._size = (width, height)
        self._layout = _Layout.of(width, height)
        self._small = narrow.small(width, height)
        if self._small:
            globe = narrow.overview_globe(width, height)
            self._place = globe.countries
            self._sphere = Sphere(
                globe.radius, globe.centre_x, globe.centre_y, self._world
            )
        else:
            self._sphere = self._layout.sphere()
        if spot:
            self._line = self._top_of(*spot)

    def _spot(self) -> tuple[str, int] | None:
        """The section under the cursor, and which of its lines."""
        entries = self._entries()
        cursor = self._cursor(entries)
        if cursor is None:
            return None
        here = entries[cursor]
        same = [one for one in entries if one.section == here.section]
        return here.section, same.index(here)

    def _top_of(self, section: str, rank: int) -> int | None:
        """The row of that line, or of the last thing shown without it."""
        entries = self._entries()
        same = [one.top for one in entries if one.section == section]
        if same:
            return same[min(rank, len(same) - 1)]
        return entries[-1].top if entries else None

    def _sections(self) -> list[tuple[str, int, int]]:
        data = self._data
        return narrow.overview_sections(
            self._size[1],
            len(data.attention),
            len(data.moving(self._sends)),
            len(data.disks),
            # The row above is the one that says the limits are on.
            spare=not data.limited,
        )

    def _small_entries(
        self,
        needs: Sequence[Callable[[], object]],
        moving: Sequence[Callable[[], object]],
    ) -> list[_Entry]:
        found = []
        for section, top, lines in self._sections():
            if section in ("Needs you", "Arriving"):
                presses = needs if section == "Needs you" else moving
                found += [
                    _Entry(section, y, 1, press)
                    for y, press in enumerate(presses, start=top + 1)
                ]
            elif section == "Library":
                press = self._open_statistics
                found.append(_Entry(section, top, lines + 1, press))
            else:
                space = partial(self.stage.go_to, "Space")
                found.append(_Entry(section, top, lines + 1, space))
        return found

    def _draw_small(self, frame: Frame) -> list[Zone]:
        rates = self._rates()
        if any(rates):
            now = next(filter(None, reversed(rates[-_RATES_HOLD:])), None)
            limited = self._data.limited
            overview_small.draw_rates(frame, rates, now, limited, _QUIET_RATE)
        self._draw_small_countries(frame)
        if self._camera.country:
            self._draw_small_country(frame, self._camera.country)
            return []
        return self._draw_sections(frame)

    def _draw_small_countries(self, frame: Frame) -> None:
        palette, place = frame.palette, self._place
        flows = self._listed_flows()
        said = ""
        if not self.stage.peers_by_country:
            said = "Countries are off"
        elif (traffic := self._traffic()) is None:
            found = together.members(self.stage)
            if any(each.state.peers_unread for each in found):
                said = "Peers could not be read"
        elif not flows:
            unplaced = traffic.unplaced_peers
            said = "No peer connected"
            if unplaced:
                said = f"{plural(unplaced, 'peer')} from no known country"
        elif place:
            chosen, name_of = self._camera.country, self._world.name
            overview_small.draw_countries(
                frame, place, flows, chosen, name_of, _QUIET_RATE
            )
        elif not self._camera.country:
            peers = sum(flow.peers for flow in flows)
            overview_small.draw_counts(frame, len(flows), peers)
        if said:
            overview_small.draw_said(frame, place, said, palette.faint)

    def _draw_small_country(self, frame: Frame, code: str) -> None:
        flow, name = self._flow.countries[code], self._world.name(code)
        overview_small.draw_country(frame, name, flow, self._country(code))
        part = 1.0 if self.stage.calm else (self._age - self._chosen_at) / 0.35
        width = narrow.OVERVIEW_COLUMN
        frame.appear(2, 11, width - 2, frame.height - 14, part)

    def _draw_sections(self, frame: Frame) -> list[Zone]:
        told = self._told_at
        if told is None:
            return []
        entries = self._entries()
        cursor = self._cursor(entries)
        here = None if cursor is None else entries[cursor].top
        width, zones = narrow.OVERVIEW_COLUMN, []
        in_all = together.shown(self.stage)
        for number, section in enumerate(self._sections()):
            overview_small.draw_section(
                frame,
                self._data,
                section,
                here,
                self._brief,
                self._sends,
                in_all,
            )
            name, top, lines = section
            if name == "Arriving":
                zones = self._draw_sides(frame, 2, top)
            part = self._since(told, 0.3 * number)
            frame.appear(2, top, width - 2, max(1, lines) + 1, part)
        if here is not None:
            frame.write(0, here, "▎")
        return zones + [
            Zone(0, one.top, width + 2, one.top + one.lines, one.press)
            for one in entries
        ]

    def _brief(self, attention: Attention) -> str:
        """What stands beside a title of "Needs you" in a small window."""
        if not attention.lost:
            return attention.brief
        said = self._freed(attention)
        return "" if said in (None, "nothing") else str(said)

    # -- keys and pointer --------------------------------------------------

    def hints(self) -> Sequence[Hint | None]:
        camera = self._camera
        inside, switch = self._line is not None, self._on_moving()
        away = camera.country or camera.by_hand or inside
        # With no country to choose, the arrows only move in the right column.
        arrows = inside or self.stage.peers_by_country
        return (
            *([Hint("↑↓", "Move" if inside else "Country")] if arrows else ()),
            Hint("←→", "Switch" if switch else "Turn"),
            Hint(BOTH_TABS, "Section"),
            *([Hint("enter", "Open")] if inside else ()),
            *([Hint("enter", "Its Peers")] if self._peers_of() else ()),
            *([Hint("esc", "Back")] if away else ()),
            None,
            # The corner says this one too: it leaves the arrows their room.
            *([Hint("o", "Instances")] if self._small and not switch else ()),
            Hint("+", "Add"),
            None,
            Hint("?", "Help"),
            Hint("q", "Quit"),
        )

    def press_key(self, key: str) -> bool:
        if key in ("left", "right") and self._on_moving():
            self._show_side(key == "right")
        elif key in ("left", "right"):
            self._camera.turn(1 if key == "right" else -1)
        elif key in ("up", "down"):
            self._move(1 if key == "down" else -1)
        elif key in ("tab", "shift+tab"):
            self._change_section(1 if key == "tab" else -1)
        elif key == "enter" and self._line is not None:
            if entries := self._entries():
                entries[self._cursor(entries) or 0].press()
        elif key == "enter" and (code := self._peers_of()):
            name = self._world.name(code)
            window = PeersWindow(self.stage, code, name, self._traffic)
            self.stage.show(window)
        elif key == "escape":
            self.reset()
        elif key == "space":
            self._switch_limits()
        else:
            return False
        return True

    def _peers_of(self) -> str | None:
        """The country `enter` lists the peers of: the one chosen, unless a
        line of the right column is."""
        if self._line is not None:
            return None
        return self._camera.country

    def reset(self) -> None:
        self._line = None
        self._camera.follow_traffic()

    def _switch_limits(self) -> None:
        stage = self.stage
        if together.refused(stage):
            return

        def on_screen() -> str | None:
            rows = stage.instances()
            return next((each.name for each in rows if each.current), None)

        name = on_screen()
        switch_limits(
            stage,
            stage.controller,
            name,
            wanted=lambda: not stage.leaving() and on_screen() == name,
            say=lambda text, mode, _: (
                stage.warn if mode is None else stage.tell
            )(text),
        )

    def _move(self, step: int) -> None:
        entries = self._entries()
        cursor = self._cursor(entries)
        if cursor is not None:
            cursor = max(0, min(len(entries) - 1, cursor + step))
            self._line = entries[cursor].top
            return
        if not self._order:
            return
        chosen = self._camera.country
        if chosen in self._order:
            number = (self._order.index(chosen) + step) % len(self._order)
        else:
            number = 0 if step > 0 else len(self._order) - 1
        self._choose(self._order[number])

    def _choose(self, code: str | None) -> None:
        if code != self._camera.country:
            self._chosen_at = self._age
            self._view, self._viewed = CountryView(), ()
            self._tallest = 0, 0, 0
        self._camera.choose(code)

    def _change_section(self, step: int) -> None:
        """From the countries to each section of the right column, around."""
        if self._told_at is None:
            return
        entries = self._entries()
        names = ["", *dict.fromkeys(entry.section for entry in entries)]
        cursor = self._cursor(entries)
        here = entries[cursor].section if cursor is not None else ""
        name = names[(names.index(here) + step) % len(names)]
        self._line = next(
            (entry.top for entry in entries if entry.section == name), None
        )
        self._camera.follow_traffic()

    def grab(self, x: int, y: int) -> bool:
        if not self._sphere.holds(x):
            return False
        self._grabbed, self._dragged = (x, y), False
        self._moved_at = self.stage.now
        self._camera.grab()
        return True

    def drag(self, x: int, y: int) -> None:
        if self._grabbed is None or (x, y) == self._grabbed:
            return
        dx, dy = x - self._grabbed[0], y - self._grabbed[1]
        elapsed = self.stage.now - self._moved_at
        self._camera.drag(2 * dx, 4 * dy, self._sphere.radius, elapsed)
        self._grabbed, self._dragged = (x, y), True
        self._moved_at = self.stage.now

    def release(self, x: int, y: int) -> None:
        if self._grabbed is None:
            return
        self._grabbed = None
        if self._dragged:
            self._camera.release(still=self.stage.now - self._moved_at > 0.12)
            return
        here = self._sphere.countries_at(
            x, y, self._camera.latitude, self._camera.longitude
        )
        self._line = None
        active = (code for code in here if code in self._flow.countries)
        self._choose(next(active, None))

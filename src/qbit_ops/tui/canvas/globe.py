"""The globe: a sphere of dots, lit where the library sends and receives."""

from __future__ import annotations

import math
from array import array
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from operator import itemgetter, ne
from struct import unpack
from sys import byteorder
from typing import NamedTuple

from qbit_ops.tui.canvas import atlas
from qbit_ops.tui.canvas.atlas import Atlas, Vector
from qbit_ops.tui.canvas.colours import Colour, along, mix
from qbit_ops.tui.canvas.frame import Cell, Frame
from qbit_ops.tui.canvas.palettes import Palette
from qbit_ops.tui.canvas.strokes import DOT_BITS, dots

#: The globe tilts by half degrees, which is what the map is made of, and
#: turns by quarters of that: its dots then change a few at a time.
TILT, TURN = 0.5, 0.125
_PARTS = round(TILT / TURN)
#: Every position between two tilts, for the last two seen.
_KEPT_TILTS = 2 * _PARTS
#: Those the drift goes through, back and forth over eight degrees.
_KEPT_SCENES = 72
_LIGHT = (-0.50, 0.52, 0.69)

#: The dots of a cell, line by line, then those one in two keeps.
_BITS = tuple(DOT_BITS[i, j] for j in range(4) for i in range(2))
_DOTS = len(_BITS)
_EVEN = tuple(dot for dot in range(_DOTS) if sum(divmod(dot, 2)) % 2 == 0)
_EVEN_BITS = sum(_BITS[dot] for dot in _EVEN)
#: The dots of a country too small for the map.
_SMALL = ord("⠶") - 0x2800
#: Half degrees from the north of the map to the south pole, and one more
#: for what is not on the map: further north, or beside the globe.
_NORTH = round(2 * atlas.NORTH)
_OFF = _NORTH + 181
_NORTH_SINE = math.sin(math.radians(atlas.NORTH))
#: The map is read from any column on: two turns of it for each line.
_WIDE = 2 * atlas.COLUMNS
#: Where the line of each half degree starts. The last line of the map goes
#: on to the pole, and a line of sea follows it.
_STARTS = tuple(
    _WIDE * (atlas.ROWS if half == _OFF else min(half, atlas.ROWS - 1))
    for half in range(_OFF + 1)
)
#: The parallels and the meridians drawn are 20 degrees apart: which ones
#: each half degree is between.
_PARALLELS = bytes(
    (_NORTH + 199 - half % _OFF) // 40 for half in range(_OFF + 1)
)
_MERIDIANS = bytes(column % atlas.COLUMNS // 40 for column in range(_WIDE))


@dataclass(frozen=True)
class Glow:
    """How one country shines. `reveal` is how far it has appeared, from 0
    to 1; `traffic`, `sending` and `receiving` are strengths, 0 when
    nothing moves; `share` is the part of its cells that send."""

    reveal: float
    traffic: float
    share: float = 0.0
    sending: float = 0.0
    receiving: float = 0.0


class _Scene(NamedTuple):
    """What is under each cell of the globe, before any country shines.

    `over` is the country under each dot, `lines` marks the dots of the
    meridians and parallels, one byte for each. A dot is over the place of
    the map that `places` gives it, `turned` columns further.

    Bytes and an array: an image has two thousand cells, and an object for
    each would take memory, and have Python look for garbage all the time.
    """

    over: bytes
    lines: bytes
    places: Sequence[int]
    turned: int

    def share_at(self, dot: int) -> float:
        """A number between 0 and 1 that never changes for a place: it
        decides which colour a cell takes when its country both sends and
        receives."""
        line, column = divmod(self.places[dot] + self.turned, _WIDE)
        column = column % atlas.COLUMNS
        return ((column // 6 * 7 + line // 6 * 5) % 10 + 0.5) / 10


class _Tilt(NamedTuple):
    """What stays the same while the globe turns. Turning moves every dot
    by as many columns: each reads the map that much further.

    `places` is where each dot is on `Sphere._map`, and `ground` picks them
    all. For the dots one in two keeps, `meridian` and `beside` pick what
    they and the dots on their right are between. `parallels` marks those
    on a parallel, and `open` those a meridian can take: one byte for each,
    read as a single number.
    """

    places: Sequence[int]
    ground: Callable[[bytes], tuple[int, ...]]
    meridian: Callable[[bytes], tuple[int, ...]]
    beside: Callable[[bytes], tuple[int, ...]]
    parallels: int
    open: int


class Sphere:
    """A globe of a given size and place, in dots: two per column, four
    per row."""

    def __init__(
        self, radius: float, centre_x: float, centre_y: float, world: Atlas
    ) -> None:
        self.radius = radius
        self.centre_x = centre_x
        self.centre_y = centre_y
        self._world = world
        self._points: list[Vector] = []
        self._beside_it: list[int] = []
        #: The dots one in two keeps, and their neighbours.
        self._even: list[int] = []
        self._right: list[int] = []
        self._below: list[int] = []
        self._cells = self._lay_out()
        self._by_cell = f"{len(self._cells)}I"
        self._over_cells = f"{len(self._cells)}Q"
        self._rim = self._lay_out_rim()
        self._map = b"".join(
            2 * world.grid[line * atlas.COLUMNS : (line + 1) * atlas.COLUMNS]
            for line in range(atlas.ROWS)
        ) + bytes(_WIDE)
        self._tilts: OrderedDict[tuple[float, int], _Tilt] = OrderedDict()
        self._scenes: OrderedDict[tuple[float, float], _Scene] = OrderedDict()
        #: The cells no country lights, kept while the light is the same.
        self._dark: tuple[object, dict[object, Cell]] = None, {}
        self._painted: (
            tuple[
                tuple[object, ...],
                Mapping[str, Glow],
                dict[tuple[int, int], Cell],
            ]
            | None
        ) = None

    def holds(self, column: int) -> bool:
        """Whether a column of the screen crosses the globe."""
        return abs(2 * column + 1 - self.centre_x) <= self.radius + 2

    def _lay_out(self) -> list[tuple[tuple[int, int], float]]:
        """The cells under the globe and their light. `_points` places
        their dots, cell by cell, on a sphere of radius one; those of
        `_beside_it` are not on the globe."""
        radius = self.radius
        found: dict[tuple[int, int], dict[int, Vector]] = {}
        top, left = self.centre_y - radius, self.centre_x - radius
        for j in range(int(top) - 1, int(top + 2 * radius) + 2):
            y = (self.centre_y - j - 0.5) / radius
            for i in range(int(left) - 1, int(left + 2 * radius) + 2):
                x = (i + 0.5 - self.centre_x) / radius
                if x * x + y * y < 1:
                    held = found.setdefault((i // 2, j // 4), {})
                    z = math.sqrt(1 - x * x - y * y)
                    held[j % 4 * 2 + i % 2] = x, y, z
        numbers: dict[tuple[int, int], int] = {}
        for (column, row), held in found.items():
            for dot in range(_DOTS):
                if dot in held:
                    here = 2 * column + dot % 2, 4 * row + dot // 2
                    numbers[here] = len(self._points)
                else:
                    self._beside_it.append(len(self._points))
                self._points.append(held.get(dot, (0.0, 0.0, 0.0)))
        for first, (column, row) in enumerate(found):
            for dot in _EVEN:
                i, j = 2 * column + dot % 2, 4 * row + dot // 2
                number = first * _DOTS + dot
                self._even.append(number)
                # On the edge, a dot is its own neighbour.
                self._right.append(numbers.get((i + 1, j), number))
                self._below.append(numbers.get((i, j + 1), number))
        return [
            (place, _light(list(held.values())))
            for place, held in found.items()
        ]

    def _lay_out_rim(self) -> list[tuple[int, int, int, float]]:
        """A thread of light around the globe, brighter on the lit side."""
        rim: dict[tuple[int, int], tuple[int, float]] = {}
        reach = self.radius + 0.9
        for tenth in range(0, 3600, 2):
            angle = math.radians(tenth / 10)
            x, y = math.cos(angle), math.sin(angle)
            i = int(self.centre_x + reach * x)
            j = int(self.centre_y - reach * y)
            bits, light = rim.get((i // 2, j // 4), (0, 0.0))
            rim[i // 2, j // 4] = (
                bits | DOT_BITS[i % 2, j % 4],
                max(light, (-0.69 * x + 0.72 * y + 0.35) / 1.35),
            )
        return [
            (column, row, bits, round(light * 12) / 12)
            for (column, row), (bits, light) in rim.items()
        ]

    # -- one position ----------------------------------------------------

    def _scene(self, latitude: float, longitude: float) -> _Scene:
        key = _rounded(latitude, longitude)
        scene = self._scenes.get(key)
        if scene is None:
            scene = self._scenes[key] = self._project(*key)
            if len(self._scenes) > _KEPT_SCENES:
                self._scenes.popitem(last=False)
        else:
            self._scenes.move_to_end(key)
        return scene

    def _tilt(self, latitude: float, part: int) -> _Tilt:
        """The dots at a latitude, `part` steps past a half degree."""
        tilt = self._tilts.get((latitude, part))
        if tilt is None:
            tilt = self._tilts[latitude, part] = self._place(latitude, part)
            if len(self._tilts) > _KEPT_TILTS:
                self._tilts.popitem(last=False)
        else:
            self._tilts.move_to_end((latitude, part))
        return tilt

    def _place(self, latitude: float, part: int) -> _Tilt:
        # A hair inside the sphere: rounding never leaves it.
        sine = math.sin(math.radians(latitude)) * (1 - 1e-12)
        cosine = math.cos(math.radians(latitude)) * (1 - 1e-12)
        asin, atan2, halves = math.asin, math.atan2, 360 / math.pi
        middle = 3 * atlas.COLUMNS / 2 + part / _PARTS
        heights = [y * cosine + z * sine for _, y, z in self._points]
        lines = [
            (
                int(_NORTH - halves * asin(height))
                if height < _NORTH_SINE
                else _OFF
            )
            for height in heights
        ]
        for number in self._beside_it:
            lines[number] = _OFF
        columns = [
            int(middle + halves * atan2(x, z * cosine - y * sine))
            % atlas.COLUMNS
            for x, y, z in self._points
        ]
        places = [
            _STARTS[line] + column
            for line, column in zip(lines, columns, strict=True)
        ]
        bands = [_PARALLELS[line] for line in lines]
        on_map = bytes(lines[dot] != _OFF for dot in self._even)
        crossed = bytes(
            lines[dot] != _OFF and bands[dot] != bands[below]
            for dot, below in zip(self._even, self._below, strict=True)
        )
        return _Tilt(
            places=array("I", places),
            ground=itemgetter(*places),
            meridian=itemgetter(*[columns[dot] for dot in self._even]),
            beside=itemgetter(*[columns[dot] for dot in self._right]),
            parallels=int.from_bytes(crossed),
            open=int.from_bytes(on_map),
        )

    def _project(self, latitude: float, longitude: float) -> _Scene:
        if not self._cells:  # too small a globe for a single dot
            return _Scene(b"", b"", (), 0)
        turned, part = divmod(round(longitude / TURN), _PARTS)
        tilt = self._tilt(latitude, part)
        over = bytes(tilt.ground(self._map[turned:]))
        bands = _MERIDIANS[turned:]
        crossed = bytes(map(ne, tilt.meridian(bands), tilt.beside(bands)))
        lines = int.from_bytes(crossed) & tilt.open | tilt.parallels
        marks = lines.to_bytes(len(crossed))
        return _Scene(over, marks, tilt.places, turned)

    def countries_at(
        self, column: int, row: int, latitude: float, longitude: float
    ) -> list[str]:
        """The codes of the countries that share a cell of the screen."""
        codes = self._world.codes
        scene = self._scene(latitude, longitude)
        ground = unpack(self._over_cells, scene.over)
        return [
            codes[number]
            for (place, _), over in zip(self._cells, ground, strict=True)
            if place == (column, row)
            for number, _ in _countries(over)[2]
            if codes[number]
        ]

    # -- the image ---------------------------------------------------------

    def draw(
        self,
        frame: Frame,
        latitude: float,
        longitude: float,
        glows: Mapping[str, Glow],
        *,
        daylight: float = 1.0,
    ) -> None:
        """Draw the globe, `daylight` being how far its own light is up."""
        here = (*_rounded(latitude, longitude), daylight, id(frame.palette))
        if self._painted is None or self._painted[:2] != (here, glows):
            painted = self._paint(
                frame.palette, latitude, longitude, glows, daylight
            )
            cells = {
                place: cell
                for place, cell in painted.items()
                if 0 <= place[0] < frame.width and 0 <= place[1] < frame.height
            }
            self._painted = here, dict(glows), cells
        for (column, row), cell in self._painted[2].items():
            frame.rows[row][column] = cell

    def _paint(
        self,
        palette: Palette,
        latitude: float,
        longitude: float,
        glows: Mapping[str, Glow],
        daylight: float,
    ) -> dict[tuple[int, int], Cell]:
        """The cells of the globe by column and row, some of them outside of
        the frame."""
        numbers = self._world.numbers
        lit = {
            numbers[code]: glow
            for code, glow in glows.items()
            if code in numbers and glow.reveal
        }
        light_now = id(palette), daylight
        if self._dark[0] != light_now:
            self._dark = light_now, {}
        paint = _Paint(palette, daylight, self._dark[1])
        cells: dict[tuple[int, int], Cell] = {}
        shining: set[tuple[int, int]] = set()
        scene = self._scene(latitude, longitude)
        for (place, light), first, over, lines in zip(
            self._cells,
            range(0, len(self._points), _DOTS),
            unpack(self._over_cells, scene.over),
            unpack(self._by_cell, scene.lines),
            strict=True,
        ):
            if not over and not lines:
                continue
            land, sand, owners = _countries(over)
            owner = _brightest(owners, lit)
            if owner is not None:
                glow, dot = owner
                sends = scene.share_at(first + dot) < glow.share
                cells[place] = paint.shining(land, light, glow, sends)
                shining.add(place)
            elif sand:
                cells[place] = paint.ground(sand, palette.land, light)
            elif sea := _marked(lines) & ~land:
                cells[place] = paint.ground(sea, palette.sea, light)
        small = self._paint_small_countries(latitude, longitude, glows, paint)
        cells |= small
        shining |= small.keys()
        # The rim is never broken: it shares its cell with the ground, and
        # takes the colour of a lit country.
        for column, row, bits, light in self._rim:
            place = column, row
            under = cells.get(place)
            if under is not None:
                bits |= ord(under.glyph) - 0x2800
            if under is not None and place in shining:
                cells[place] = under._replace(glyph=dots(bits))
            else:
                cells[place] = paint.rim(bits, light)
        return cells

    def _paint_small_countries(
        self,
        latitude: float,
        longitude: float,
        glows: Mapping[str, Glow],
        paint: _Paint,
    ) -> dict[tuple[int, int], Cell]:
        """A country the map is too coarse for is one lit cell, and only
        while it has peers."""
        drawn, cells = self._world.drawn, dict[tuple[int, int], Cell]()
        for code, glow in glows.items():
            country = self._world.countries.get(code)
            if country is None or code in drawn or not glow.reveal:
                continue
            x, y, z = _seen_from(
                country.latitude, country.longitude, latitude, longitude
            )
            if z < 0.12:
                continue
            column = int((self.centre_x + self.radius * x) // 2)
            row = int((self.centre_y - self.radius * y) // 4)
            light = max(0.4, z)
            sends = glow.share >= 0.5
            cells[column, row] = paint.shining(_SMALL, light, glow, sends)
        return cells


class _Paint:
    """The cells of one image, each worked out once. Those in the `dark`
    serve the next images too, while the light stays the same."""

    def __init__(
        self, palette: Palette, daylight: float, dark: dict[object, Cell]
    ) -> None:
        self._palette = palette
        self._daylight = daylight
        self._dark = dark
        self._lit: dict[object, Cell] = {}
        self._inks: dict[object, Colour] = {}

    def ground(self, bits: int, colour: Colour, light: float) -> Cell:
        key = (bits, colour, light)
        cell = self._dark.get(key)
        if cell is None:
            ink = mix(self._palette.night, colour, light)
            cell = self._dark[key] = self._unlit(bits, ink)
        return cell

    def rim(self, bits: int, light: float) -> Cell:
        key = (bits, light)
        cell = self._dark.get(key)
        if cell is None:
            ink = mix(self._palette.line, self._palette.rim, light)
            cell = self._dark[key] = self._unlit(bits, ink)
        return cell

    def _unlit(self, bits: int, ink: Colour) -> Cell:
        paper = self._palette.background
        return Cell(dots(bits), mix(paper, ink, self._daylight), False, paper)

    def shining(self, bits: int, light: float, glow: Glow, sends: bool) -> Cell:
        key = (bits, light, id(glow), sends)
        cell = self._lit.get(key)
        if cell is None:
            ink = self._ink(light, glow, sends)
            paper = self._palette.background
            cell = self._lit[key] = Cell(dots(bits), ink, False, paper)
        return cell

    def _ink(self, light: float, glow: Glow, sends: bool) -> Colour:
        key = (light, id(glow), sends)
        ink = self._inks.get(key)
        if ink is None:
            palette = self._palette
            if not glow.traffic:
                colour = palette.peer
            elif sends:
                colour = along(palette.upload, glow.sending)
            else:
                colour = along(palette.download, glow.receiving)
            night = mix(palette.night, palette.land, light * self._daylight)
            day = mix(palette.background, colour, 0.55 + 0.45 * light)
            ink = self._inks[key] = mix(night, day, glow.reveal)
        return ink


@lru_cache(4096)
def _countries(over: int) -> tuple[int, int, tuple[tuple[int, int], ...]]:
    """The dots of a cell over a country, those one in two keeps, and each
    country with its first dot. `over` is a country for each dot, one byte
    each."""
    land, first = 0, dict[int, int]()
    for dot, country in enumerate(over.to_bytes(_DOTS, byteorder)):
        if country:
            land |= _BITS[dot]
            first.setdefault(country, dot)
    return land, land & _EVEN_BITS, tuple(first.items())


@lru_cache(256)
def _marked(marks: int) -> int:
    """The dots of a cell that are marked, one byte for each that one in two
    keeps."""
    marked = zip(_EVEN, marks.to_bytes(len(_EVEN), byteorder), strict=True)
    return sum(_BITS[dot] for dot, mark in marked if mark)


def _rounded(latitude: float, longitude: float) -> tuple[float, float]:
    """The position the globe is drawn at."""
    return (
        round(latitude / TILT) * TILT,
        round(longitude % 360 / TURN) * TURN % 360,
    )


def _brightest(
    owners: tuple[tuple[int, int], ...], lit: Mapping[int, Glow]
) -> tuple[Glow, int] | None:
    """The country a cell shows when several share it: the busiest lit."""
    found = None
    for number, dot in owners:
        glow = lit.get(number)
        if glow and (found is None or glow.traffic > found[0].traffic):
            found = (glow, dot)
    return found


def _light(held: list[Vector]) -> float:
    """How much light a cell gets, in twenty steps."""
    a, b, c = _LIGHT
    total = sum(max(0.0, a * x + b * y + c * z) for x, y, z in held)
    return round((0.12 + 0.88 * (total / len(held)) ** 1.15) * 20) / 20


def _seen_from(
    latitude: float, longitude: float, eye_lat: float, eye_lon: float
) -> Vector:
    """A place in the frame of the image: right, up, and towards us."""
    x, y, z = atlas.direction(latitude, longitude - eye_lon)
    sine = math.sin(math.radians(eye_lat))
    cosine = math.cos(math.radians(eye_lat))
    return y, z * cosine - x * sine, x * cosine + z * sine

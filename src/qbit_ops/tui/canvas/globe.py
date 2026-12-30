"""The globe: a sphere of dots, lit where the library sends and receives."""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from typing import NamedTuple

from qbit_ops.tui.canvas import atlas
from qbit_ops.tui.canvas.atlas import Atlas, Vector
from qbit_ops.tui.canvas.colours import Colour, along, mix
from qbit_ops.tui.canvas.frame import Cell, Frame
from qbit_ops.tui.canvas.palettes import Palette
from qbit_ops.tui.canvas.strokes import DOT_BITS, dots

#: The globe turns by half degrees: the map has no finer cell, and a
#: position seen once is drawn again from memory.
STEP = 0.5
_KEPT_SCENES, _KEPT_TILTS = 48, 4
_LIGHT = (-0.50, 0.52, 0.69)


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


class _GroundCell(NamedTuple):
    """One cell of the sphere, before any country shines.

    `land` is every dot over a country, `sand` the half of them a dark
    country shows, `sea` the dots of the meridians and parallels.
    `owners` pairs each country in the cell with a number between 0 and 1
    that belongs to the place: it decides which colour a cell takes when
    its country both sends and receives.
    """

    column: int
    row: int
    light: float
    land: int
    sand: int
    sea: int
    owners: tuple[tuple[int, float], ...]


class _Dot(NamedTuple):
    """`right` and `below` are the numbers of its neighbours, or its own
    on the edge."""

    number: int
    bit: int
    even: bool
    right: int
    below: int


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
        self._cells = self._lay_out()
        self._rim = self._lay_out_rim()
        self._tilts: OrderedDict[float, tuple[list[float], list[float]]] = (
            OrderedDict()
        )
        self._scenes: OrderedDict[
            tuple[float, float], tuple[_GroundCell, ...]
        ] = OrderedDict()
        self._painted: (
            tuple[
                tuple[object, ...],
                Mapping[str, Glow],
                list[tuple[int, int, Cell]],
            ]
            | None
        ) = None

    def holds(self, column: int) -> bool:
        """Whether a column of the screen crosses the globe."""
        return abs(2 * column + 1 - self.centre_x) <= self.radius + 2

    def _lay_out(self) -> list[tuple[int, int, float, list[_Dot]]]:
        """The cells under the globe, their light, and their dots, each
        placed on a sphere of radius one in `_points`."""
        radius, numbers = self.radius, dict[tuple[int, int], int]()
        top, left = self.centre_y - radius, self.centre_x - radius
        for j in range(int(top) - 1, int(top + 2 * radius) + 2):
            y = (self.centre_y - j - 0.5) / radius
            for i in range(int(left) - 1, int(left + 2 * radius) + 2):
                x = (i + 0.5 - self.centre_x) / radius
                if x * x + y * y < 1:
                    numbers[i, j] = len(self._points)
                    self._points.append((x, y, math.sqrt(1 - x * x - y * y)))
        cells: dict[tuple[int, int], list[_Dot]] = {}
        for (i, j), number in numbers.items():
            cells.setdefault((i // 2, j // 4), []).append(
                _Dot(
                    number=number,
                    bit=DOT_BITS[i % 2, j % 4],
                    even=(i + j) % 2 == 0,
                    right=numbers.get((i + 1, j), number),
                    below=numbers.get((i, j + 1), number),
                )
            )
        return [
            (
                column,
                row,
                _light([self._points[dot.number] for dot in held]),
                held,
            )
            for (column, row), held in cells.items()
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

    def _scene(
        self, latitude: float, longitude: float
    ) -> tuple[_GroundCell, ...]:
        key = _rounded(latitude, longitude)
        scene = self._scenes.get(key)
        if scene is None:
            scene = self._scenes[key] = self._project(*key)
            if len(self._scenes) > _KEPT_SCENES:
                self._scenes.popitem(last=False)
        else:
            self._scenes.move_to_end(key)
        return scene

    def _tilt(self, latitude: float) -> tuple[list[float], list[float]]:
        """The latitude of every dot, and its longitude from the middle."""
        tilt = self._tilts.get(latitude)
        if tilt is None:
            sine = math.sin(math.radians(latitude))
            cosine = math.cos(math.radians(latitude))
            heights = (y * cosine + z * sine for _, y, z in self._points)
            tilt = (
                [
                    math.degrees(math.asin(max(-1.0, min(1.0, height))))
                    for height in heights
                ],
                [
                    math.degrees(math.atan2(x, z * cosine - y * sine))
                    for x, y, z in self._points
                ],
            )
            self._tilts[latitude] = tilt
            if len(self._tilts) > _KEPT_TILTS:
                self._tilts.popitem(last=False)
        else:
            self._tilts.move_to_end(latitude)
        return tilt

    def _project(
        self, latitude: float, longitude: float
    ) -> tuple[_GroundCell, ...]:
        latitudes, offsets = self._tilt(latitude)
        grid, base, scene = self._world.grid, longitude + 180 + 360, []
        for column, row, light, held in self._cells:
            land = sand = sea = 0
            owners: dict[int, float] = {}
            for number, bit, even, right, below in held:
                lat = latitudes[number]
                if lat >= atlas.NORTH:
                    continue
                lon = (offsets[number] + base) % 360
                line = min(atlas.ROWS - 1, int((atlas.NORTH - lat) * 2))
                country = grid[line * atlas.COLUMNS + int(lon * 2)]
                if country:
                    land |= bit
                    if even:
                        sand |= bit
                    if country not in owners:
                        owners[country] = _draw(line, lon)
                elif even and (
                    lat // 20 != latitudes[below] // 20
                    or lon // 20 != (offsets[right] + base) % 360 // 20
                ):
                    sea |= bit
            if land or sea:
                scene.append(
                    _GroundCell(
                        column,
                        row,
                        light,
                        land,
                        sand,
                        sea,
                        tuple(owners.items()),
                    )
                )
        return tuple(scene)

    def countries_at(
        self, column: int, row: int, latitude: float, longitude: float
    ) -> list[str]:
        """The codes of the countries that share a cell of the screen."""
        codes = self._world.codes
        return [
            codes[number]
            for cell in self._scene(latitude, longitude)
            if (cell.column, cell.row) == (column, row)
            for number, _ in cell.owners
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
            blank = Frame(frame.width, frame.height, frame.palette)
            self._paint(blank, latitude, longitude, glows, daylight)
            cells = [
                (x, y, cell)
                for y, row in enumerate(blank.rows)
                for x, cell in enumerate(row)
                if cell.glyph != " "
            ]
            self._painted = here, dict(glows), cells
        for x, y, cell in self._painted[2]:
            frame.rows[y][x] = cell

    def _paint(
        self,
        frame: Frame,
        latitude: float,
        longitude: float,
        glows: Mapping[str, Glow],
        daylight: float,
    ) -> None:
        palette = frame.palette
        numbers = self._world.numbers
        lit = {
            numbers[code]: glow
            for code, glow in glows.items()
            if code in numbers and glow.reveal
        }
        paint = _Paint(palette, daylight)
        shining: set[tuple[int, int]] = set()
        for cell in self._scene(latitude, longitude):
            owner = _brightest(cell.owners, lit)
            if owner is not None:
                glow, draw = owner
                ink = paint.shining(cell.light, glow, draw < glow.share)
                frame.put(cell.column, cell.row, dots(cell.land), ink)
                shining.add((cell.column, cell.row))
            elif cell.sand:
                ink = paint.ground(palette.land, cell.light)
                frame.put(cell.column, cell.row, dots(cell.sand), ink)
            elif cell.sea:
                ink = paint.ground(palette.sea, cell.light)
                frame.put(cell.column, cell.row, dots(cell.sea), ink)
        shining |= self._draw_small_countries(
            frame, latitude, longitude, glows, paint
        )
        # The rim is never broken: it shares its cell with the ground, and
        # takes the colour of a lit country.
        for column, row, bits, light in self._rim:
            if 0 <= row < frame.height and 0 <= column < frame.width:
                under = frame.rows[row][column]
                if under.glyph != " ":
                    bits |= ord(under.glyph) - 0x2800
                if (column, row) in shining:
                    ink = under.ink
                else:
                    ink = mix(palette.line, palette.rim, light)
                    ink = mix(palette.background, ink, daylight)
                frame.put(column, row, dots(bits), ink)

    def _draw_small_countries(
        self,
        frame: Frame,
        latitude: float,
        longitude: float,
        glows: Mapping[str, Glow],
        paint: _Paint,
    ) -> set[tuple[int, int]]:
        """A country the map is too coarse for is one lit cell, and only
        while it has peers. Returns the cells it lit."""
        drawn, lit = self._world.drawn, set[tuple[int, int]]()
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
            ink = paint.shining(light, glow, glow.share >= 0.5)
            frame.put(column, row, "⠶", ink)
            lit.add((column, row))
        return lit


class _Paint:
    """The colours of one image, each worked out once."""

    def __init__(self, palette: Palette, daylight: float) -> None:
        self._palette = palette
        self._daylight = daylight
        self._known: dict[object, Colour] = {}

    def ground(self, colour: Colour, light: float) -> Colour:
        key = (colour, light)
        ink = self._known.get(key)
        if ink is None:
            palette = self._palette
            ink = self._known[key] = mix(
                palette.background,
                mix(palette.night, colour, light),
                self._daylight,
            )
        return ink

    def shining(self, light: float, glow: Glow, sends: bool) -> Colour:
        key = (light, id(glow), sends)
        ink = self._known.get(key)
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
            ink = self._known[key] = mix(night, day, glow.reveal)
        return ink


def _rounded(latitude: float, longitude: float) -> tuple[float, float]:
    """The position the globe is drawn at."""
    return (
        round(latitude / STEP) * STEP,
        round(longitude % 360 / STEP) * STEP % 360,
    )


def _brightest(
    owners: tuple[tuple[int, float], ...], lit: Mapping[int, Glow]
) -> tuple[Glow, float] | None:
    """The country a cell shows when several share it: the busiest lit."""
    found = None
    for number, draw in owners:
        glow = lit.get(number)
        if glow and (found is None or glow.traffic > found[0].traffic):
            found = (glow, draw)
    return found


def _light(held: list[Vector]) -> float:
    """How much light a cell gets, in twenty steps."""
    a, b, c = _LIGHT
    total = sum(max(0.0, a * x + b * y + c * z) for x, y, z in held)
    return round((0.12 + 0.88 * (total / len(held)) ** 1.15) * 20) / 20


def _draw(line: int, longitude: float) -> float:
    """A number between 0 and 1 that never changes for a place."""
    return ((int(longitude // 3) * 7 + line // 6 * 5) % 10 + 0.5) / 10


def _seen_from(
    latitude: float, longitude: float, eye_lat: float, eye_lon: float
) -> Vector:
    """A place in the frame of the image: right, up, and towards us."""
    x, y, z = atlas.direction(latitude, longitude - eye_lon)
    sine = math.sin(math.radians(eye_lat))
    cosine = math.cos(math.radians(eye_lat))
    return y, z * cosine - x * sine, x * cosine + z * sine

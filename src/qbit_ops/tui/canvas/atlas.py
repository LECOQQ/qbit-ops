"""The countries and the map of the globe, shipped in `data/`.

Natural Earth, public domain; rebuilt by `scripts/build_world_map.py`.
"""

from __future__ import annotations

import csv
import math
import zlib
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import NamedTuple

COLUMNS, ROWS, NORTH = 720, 300, 85.0

type Vector = tuple[float, float, float]


class Country(NamedTuple):
    code: str
    name: str
    latitude: float
    longitude: float


@dataclass(frozen=True)
class Atlas:
    """`grid` holds a country number per half degree, 0 for the sea.

    `drawn` names the countries it is fine enough to show.
    """

    grid: bytes
    countries: dict[str, Country]
    numbers: dict[str, int]
    codes: tuple[str, ...]
    drawn: frozenset[str]
    places: dict[str, Vector]

    def name(self, code: str) -> str:
        """The name of a country, or its code when the map ignores it."""
        country = self.countries.get(code)
        return country.name if country else code


def direction(latitude: float, longitude: float) -> Vector:
    """A place as a vector of length one from the centre of the Earth."""
    lat, lon = math.radians(latitude), math.radians(longitude)
    return (
        math.cos(lat) * math.cos(lon),
        math.cos(lat) * math.sin(lon),
        math.sin(lat),
    )


@lru_cache(1)
def load_atlas() -> Atlas:
    data = resources.files("qbit_ops.tui.canvas") / "data"
    grid = zlib.decompress((data / "world.bin").read_bytes())
    lines = (data / "countries.csv").read_text(encoding="utf-8").splitlines()
    listed = [
        Country(
            row["code"],
            row["name"],
            float(row["latitude"]),
            float(row["longitude"]),
        )
        for row in csv.DictReader(lines)
    ]
    countries = {country.code: country for country in listed if country.code}
    return Atlas(
        grid=grid,
        countries=countries,
        numbers={
            country.code: number
            for number, country in enumerate(listed, start=1)
            if country.code
        },
        codes=("", *(country.code for country in listed)),
        drawn=frozenset(
            listed[number - 1].code for number in set(grid) if number
        ),
        places={
            code: direction(country.latitude, country.longitude)
            for code, country in countries.items()
        },
    )

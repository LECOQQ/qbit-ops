#!/usr/bin/env python3
"""Rebuild the world map the TUI's globe is drawn from.

    python3 scripts/build_world_map.py LAND.geojson NAMES.geojson

Both files are Natural Earth's "Admin 0 - Countries", public domain:
LAND at 1:110m (`ne_110m_admin_0_countries`), whose shapes suit a globe
drawn with characters, and NAMES at 1:50m, which also lists the small
countries LAND leaves out.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import zlib
from pathlib import Path
from typing import Any

DATA_DIR = (
    Path(__file__).resolve().parent.parent / "src/qbit_ops/tui/canvas/data"
)

# Half a degree per cell, from 85 degrees north to 65 south: the ice of
# Antarctica holds no peer.
COLUMNS, ROWS, NORTH = 720, 300, 85.0

# Shapes too small for the grid: a square of two degrees stands for them.
_ENLARGED = {"NL": (5.5, 52.3), "BE": (4.4, 50.6), "CH": (8.0, 46.8)}

# The map's labels are cut to fit a printed page.
_NAMES = {
    "AG": "Antigua and Barbuda",
    "BA": "Bosnia and Herzegovina",
    "BL": "Saint Barthélemy",
    "CD": "DR Congo",
    "CF": "Central African Republic",
    "CK": "Cook Islands",
    "DO": "Dominican Republic",
    "EH": "Western Sahara",
    "FK": "Falkland Islands",
    "FO": "Faroe Islands",
    "GQ": "Equatorial Guinea",
    "GS": "South Georgia",
    "HM": "Heard Island",
    "IO": "British Indian Ocean Territory",
    "KN": "Saint Kitts and Nevis",
    "KY": "Cayman Islands",
    "MF": "Saint Martin",
    "MH": "Marshall Islands",
    "MP": "Northern Mariana Islands",
    "PF": "French Polynesia",
    "PM": "Saint Pierre and Miquelon",
    "PN": "Pitcairn Islands",
    "SB": "Solomon Islands",
    "SS": "South Sudan",
    "ST": "São Tomé and Príncipe",
    "TC": "Turks and Caicos Islands",
    "TF": "French Southern Lands",
    "US": "United States",
    "VC": "Saint Vincent",
    "VG": "British Virgin Islands",
    "VI": "US Virgin Islands",
    "WF": "Wallis and Futuna",
}

# Places with a code of their own, which the maps draw as a part of a
# country or not at all.
_PLACED = {
    "BQ": ("Caribbean Netherlands", 12.2, -68.3),
    "BV": ("Bouvet Island", -54.4, 3.4),
    "CC": ("Cocos Islands", -12.2, 96.8),
    "CX": ("Christmas Island", -10.5, 105.6),
    "GF": ("French Guiana", 4.0, -53.0),
    "GI": ("Gibraltar", 36.1, -5.3),
    "GP": ("Guadeloupe", 16.2, -61.6),
    "MQ": ("Martinique", 14.7, -61.0),
    "RE": ("Réunion", -21.1, 55.5),
    "SJ": ("Svalbard and Jan Mayen", 78.2, 15.6),
    "TK": ("Tokelau", -9.2, -171.8),
    "UM": ("US Outlying Islands", 19.3, 166.6),
    "YT": ("Mayotte", -12.8, 45.2),
}


def _features(path: Path) -> list[dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8"))["features"]


def _code(feature: dict[str, Any]) -> str:
    code = feature["properties"].get("ISO_A2_EH") or ""
    return code if len(code) == 2 and code.isalpha() else ""


def _crossings(polygon: list[Any], latitude: float) -> list[float]:
    """Where a parallel enters and leaves a polygon, in columns."""
    found = []
    for ring in polygon:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:], strict=False):
            if (y1 > latitude) != (y2 > latitude):
                x = x1 + (latitude - y1) * (x2 - x1) / (y2 - y1)
                found.append((x + 180) * 2)
    return sorted(found)


def _paint(grid: list[bytearray], feature: dict[str, Any], value: int) -> None:
    geometry = feature["geometry"]
    polygons = geometry["coordinates"]
    if geometry["type"] != "MultiPolygon":
        polygons = [polygons]
    for polygon in polygons:
        for row in range(ROWS):
            edges = _crossings(polygon, NORTH - (row + 0.5) / 2)
            for start, end in zip(edges[::2], edges[1::2], strict=True):
                first, last = math.ceil(start - 0.5), math.floor(end - 0.5)
                for column in range(first, last + 1):
                    grid[row][column % COLUMNS] = value


def build(land: Path, names: Path) -> tuple[bytes, list[tuple[Any, ...]]]:
    """The grid, a country number per cell, and the numbered countries.

    `0` is the sea, `1` a land without a country code. A country drawn by
    no cell comes after the others.
    """
    known: dict[str, tuple[Any, ...]] = {}
    for feature in _features(names):
        code, properties = _code(feature), feature["properties"]
        if code and code not in known:
            known[code] = (
                code,
                _NAMES.get(code, properties["NAME"]),
                round(properties["LABEL_Y"], 1),
                round(properties["LABEL_X"], 1),
            )

    order = [""]
    grid = [bytearray(COLUMNS) for _ in range(ROWS)]
    for feature in _features(land):
        code = _code(feature)
        if code == "AQ":
            continue
        if code not in order:
            order.append(code)
        _paint(grid, feature, order.index(code) + 1)
    for code, (longitude, latitude) in _ENLARGED.items():
        row = round((NORTH - latitude) * 2)
        column = round((longitude + 180) * 2)
        for line in grid[row - 2 : row + 2]:
            line[column - 2 : column + 2] = bytes([order.index(code) + 1]) * 4

    drawn = [known[code] if code else ("", "", 0, 0) for code in order]
    others = [country for code, country in known.items() if code not in order]
    placed = [
        (code, *place) for code, place in _PLACED.items() if code not in known
    ]
    return b"".join(grid), [*drawn, *sorted(others + placed)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("land", type=Path)
    parser.add_argument("names", type=Path)
    arguments = parser.parse_args()

    grid, countries = build(arguments.land, arguments.names)
    (DATA_DIR / "world.bin").write_bytes(zlib.compress(grid, 9))
    with (DATA_DIR / "countries.csv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        # Country names, read by this program: no spreadsheet opens them.
        # nosemgrep: use-defusedcsv
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(("code", "name", "latitude", "longitude"))
        writer.writerows(countries)
    print(f"{len(countries)} countries, {DATA_DIR / 'world.bin'}")


if __name__ == "__main__":
    main()

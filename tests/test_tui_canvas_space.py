"""The Space page of the canvas: where its tiles go, what it says, and its
keys."""

from __future__ import annotations

import random
from collections.abc import Sequence

import pytest

from qbit_ops.tui.canvas.mosaic import Tile, mosaic


def _covers(tiles: dict[str, Tile], area: Tile) -> None:
    """No tile leaves the area or covers another, and none of it is left."""
    cells: set[tuple[int, int]] = set()
    for tile in tiles.values():
        assert tile.width > 0 and tile.height > 0
        assert area.x <= tile.x and tile.x + tile.width <= area.x + area.width
        assert area.y <= tile.y and tile.y + tile.height <= area.y + area.height
        own = {
            (x, y)
            for x in range(tile.x, tile.x + tile.width)
            for y in range(tile.y, tile.y + tile.height)
        }
        assert not own & cells
        cells |= own
    assert len(cells) == (area.width * area.height if tiles else 0)


def _named(sizes: Sequence[int | None]) -> list[tuple[str, int | None]]:
    return [(f"{number:05d}", size) for number, size in enumerate(sizes)]


_FRAMES = (
    Tile(2, 6, 116, 18),
    Tile(0, 0, 156, 27),
    Tile(3, 1, 1, 1),
    Tile(0, 0, 1, 9),
    Tile(0, 0, 40, 1),
    Tile(5, 5, 7, 3),
)

_EXTREMES = {
    "alone": [7],
    "equal": [512] * 37,
    "one huge, a thousand tiny": [10**15] + [1] * 1000,
    "nothing known": [None, None],
    "some unknown or empty": [None, 0, 40, None, 2, 0],
    "negative": [-1, 3],
    "falling by halves": [2**power for power in range(40)],
}


@pytest.mark.parametrize("area", _FRAMES, ids=str)
@pytest.mark.parametrize("sizes", _EXTREMES.values(), ids=_EXTREMES)
def test_the_tiles_of_an_extreme_cover_the_area_exactly(sizes, area):
    tiles = mosaic(_named(sizes), area)

    _covers(tiles, area)
    assert bool(tiles) == any(size is not None and size > 0 for size in sizes)
    assert all(
        (sizes[int(key)] or 0) > 0 for key in tiles
    ), "a torrent of no known size has no tile"


def test_no_torrent_gives_no_tile():
    assert mosaic([], Tile(0, 0, 80, 20)) == {}


@pytest.mark.parametrize("area", (Tile(0, 0, 0, 5), Tile(0, 0, 5, 0)), ids=str)
def test_an_empty_area_takes_no_tile(area):
    assert mosaic(_named([3, 2]), area) == {}


@pytest.mark.parametrize("seed", range(120))
def test_random_sizes_cover_the_area_whatever_order_they_arrive_in(seed):
    chance = random.Random(seed)
    sizes = [
        chance.choice((None, 0, chance.randint(1, 10 ** chance.randint(0, 13))))
        for _ in range(chance.randint(1, 90))
    ]
    area = Tile(
        chance.randint(0, 5),
        chance.randint(0, 5),
        chance.randint(1, 160),
        chance.randint(1, 45),
    )
    keyed = _named(sizes)
    tiles = mosaic(keyed, area)
    chance.shuffle(keyed)

    _covers(tiles, area)
    assert mosaic(keyed, area) == tiles


def test_equal_sizes_keep_their_places_in_any_order():
    keyed = _named([64] * 12)
    area = Tile(0, 0, 48, 9)

    assert mosaic(reversed(keyed), area) == mosaic(keyed, area)


def test_a_tile_is_about_as_large_as_its_share():
    area = Tile(0, 0, 120, 20)
    tiles = mosaic(_named([600, 300, 200, 100]), area)

    shares = [
        tiles[key].width * tiles[key].height / (area.width * area.height)
        for key in sorted(tiles)
    ]
    assert shares == pytest.approx([0.5, 0.25, 1 / 6, 1 / 12], abs=0.03)

"""Where each tile of a mosaic goes, in character cells.

The tiles cover the area exactly, each about as large as its weight and
about as square as cells allow, a cell being twice as high as it is wide.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple


class Tile(NamedTuple):
    x: int
    y: int
    width: int
    height: int


def _strip_end(
    weights: list[int], start: int, left: int, area: Tile
) -> tuple[int, int]:
    """How far the next strip goes, and what it weighs: it grows while its
    tiles get squarer."""
    short = min(area.width, 2 * area.height)
    scale = area.width * 2 * area.height / left
    end, total, worst = start, 0, float("inf")
    heavy = light = weights[start]
    while end < len(weights):
        grown = total + weights[end]
        heavy = max(heavy, weights[end])
        light = min(light, weights[end])
        thick = grown * scale / short
        # The heaviest and the lightest are the two tiles furthest from
        # square.
        longest = heavy * scale / thick
        shortest = light * scale / thick
        aspect = max(longest / thick, thick / shortest)
        if aspect > worst:
            break
        end, total, worst = end + 1, grown, aspect
    return end, total


def _share(part: int, whole: int, cells: int) -> int:
    """`cells * part / whole`, rounded, without leaving the integers."""
    return (2 * part * cells + whole) // (2 * whole)


def mosaic(
    weights: Iterable[tuple[str, int | None]],
    area: Tile,
    *,
    last: str | None = None,
) -> dict[str, Tile]:
    """Place each key of positive weight in `area`, the heaviest top left,
    and `last` in what remains, whatever it weighs.

    The keys are distinct, and the order they arrive in changes nothing. A
    key of no or unknown weight has no tile, nor one whose share rounds to
    no cell.
    """
    ranked = sorted(
        ((key, weight) for key, weight in weights if weight and weight > 0),
        key=lambda item: (item[0] == last, -item[1], item[0]),
    )
    sizes = [weight for _, weight in ranked]
    tiles: dict[str, Tile] = {}
    left, start = sum(sizes), 0
    x, y, width, height = area
    while start < len(ranked) and width > 0 and height > 0:
        end, total = _strip_end(sizes, start, left, Tile(x, y, width, height))
        column = width >= 2 * height
        along, across = (height, width) if column else (width, height)
        # The last strip weighs all that is left: it takes all that is left.
        thick = max(1, _share(total, left, across))
        done, mark = 0, 0
        for key, weight in ranked[start:end]:
            done += weight
            reached = _share(done, total, along)
            if reached > mark:
                tiles[key] = (
                    Tile(x, y + mark, thick, reached - mark)
                    if column
                    else Tile(x + mark, y, reached - mark, thick)
                )
            mark = reached
        if column:
            x, width = x + thick, width - thick
        else:
            y, height = y + thick, height - thick
        left, start = left - total, end
    return tiles

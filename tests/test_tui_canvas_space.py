"""The Space page of the canvas: where its tiles go, what it says, and its
keys."""

from __future__ import annotations

import math
import random
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi
from textual.worker import Worker, WorkerState

from qbit_core.features.space import build_space_usage
from qbit_ops.tui.canvas import app as canvas_app
from qbit_ops.tui.canvas import frame as frame_module
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.canvas.frame import width_of
from qbit_ops.tui.canvas.mosaic import Tile, mosaic
from qbit_ops.tui.canvas.pages.space import SpacePage
from qbit_ops.tui.canvas.pages.space_data import (
    Block,
    filled,
    first_block,
    folders_of,
    neighbour,
    plan,
    wrapped,
)
from qbit_ops.tui.canvas.palettes import PALETTES
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.formatting import visible
from tests import canvas_app as driving
from tests.canvas_library import (
    HOST,
    library_client,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.support import FakeQbitClient

pytestmark = pytest.mark.tui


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


def test_the_one_to_place_last_takes_the_far_corner():
    keyed = [*_named([40, 30, 20]), ("rest", 500)]
    area = Tile(0, 0, 100, 12)

    tiles = mosaic(keyed, area, last="rest")

    _covers(tiles, area)
    corner = tiles["rest"]
    assert (corner.x + corner.width, corner.y + corner.height) == (100, 12)
    assert tiles["00000"][:2] == (0, 0)


def test_a_tile_is_about_as_large_as_its_share():
    area = Tile(0, 0, 120, 20)
    tiles = mosaic(_named([600, 300, 200, 100]), area)

    shares = [
        tiles[key].width * tiles[key].height / (area.width * area.height)
        for key in sorted(tiles)
    ]
    assert shares == pytest.approx([0.5, 0.25, 1 / 6, 1 / 12], abs=0.03)


# -- the page ----------------------------------------------------------------

GIB = 1024**3
SIZES = [(120, 36), (140, 40), (190, 52), (260, 80)]
HOSTILE = "\x1b[2J\x1b]52;c;ZXZpbA==\x07\r\n\x9b31m\u202eevil"


def _held(number: int, gib: float, **fields: Any) -> dict[str, Any]:
    """A torrent whole on disk."""
    size = int(gib * GIB)
    settings = {
        "size": size,
        "completed": size,
        "save_path": "/data",
        "content_path": f"/data/example-{number}.iso",
        "state": "stalledUP",
        "num_complete": 71,
    }
    return torrent(number, **{**settings, **fields})


def _client(**settings: Any) -> FakeQbitClient:
    torrents = [
        _held(1, 600, category="films", ratio=0.88),
        _held(2, 300, category="films", state="uploading", upspeed=9_000),
        _held(3, 200, category="films", state="missingFiles"),
        _held(4, 90, category="books", state="stalledDL", progress=0.5),
        _held(5, 40, category="books", state="stoppedUP"),
        _held(6, 100, state="downloading", progress=0.5, dlspeed=9_000),
        *(_held(k, 0.01, category="films") for k in range(100, 120)),
    ]
    return library_client(torrents=torrents, **settings)


def _read(shell: Shell) -> None:
    """What the application reads beside the library."""
    controller = shell.stage.controller
    controller.apply_space(controller.collect_space())
    controller.apply_free_space(controller.collect_free_space())
    controller.apply_trackers(controller.collect_trackers(lambda: True))


def _sized(shell: Shell) -> None:
    """The read of what a delete frees, once the page asks for it."""
    controller = shell.stage.controller
    shell.draw(120, 36)
    hashes = shell.page.wants_freed()
    if hashes:
        controller.apply_freed(controller.collect_freed(hashes))


def _space(client: FakeQbitClient, *keys: str) -> Shell:
    shell = shell_on(client)
    _read(shell)
    shell.press_key("4")
    shell.draw(120, 36)
    for key in keys:
        shell.press_key(key)
    _sized(shell)
    return shell


def _page(shell: Shell) -> SpacePage:
    assert isinstance(shell.page, SpacePage)
    return shell.page


def _cursor(shell: Shell) -> int:
    """The number of the largest torrent the frame is about."""
    return int(_page(shell).wants_freed()[0], 16)


def _rows(shell: Shell) -> list[str]:
    return screen(shell).split("\n")


def _figure(shell: Shell, title: str) -> str:
    """What the sum says beside `title`."""
    (row,) = [row for row in _rows(shell) if title in row]
    return row.split(title)[1].strip()


def _picture(shell: Shell) -> list[tuple[object, ...]]:
    return [tuple(cell) for row in shell.draw(120, 36).rows for cell in row]


@pytest.mark.parametrize("theme", PALETTES)
def test_sending_is_drawn_orange_and_receiving_blue_in_every_theme(
    theme: str,
) -> None:
    client = _client()
    # At full speed a block takes the colour itself.
    for torrent_ in client.torrents:
        torrent_["upspeed"] = 10 * 1024**2 if torrent_["upspeed"] else 0
        torrent_["dlspeed"] = 10 * 1024**2 if torrent_["dlspeed"] else 0
    shell = _space(client)
    shell.stage.palette = palette = PALETTES[theme]

    rows = shell.draw(120, 36).rows

    # The legend is the eleventh row from the bottom.
    legend = rows[-11]
    blocks = {c.ink for row in rows for c in row if "⠁" <= c.glyph <= "⣿"}
    for sign, ramp in (("↑", palette.upload), ("↓", palette.download)):
        assert {c.ink for c in legend if c.glyph == sign} == {ramp[1]}
        assert ramp[1] in blocks


@pytest.mark.parametrize(
    "state, rate",
    [("uploading", "upspeed"), ("downloading", "dlspeed")],
)
def test_a_faster_block_shines_brighter(state: str, rate: str) -> None:
    held = [
        _held(1, 600),
        _held(2, 400, state=state, **{rate: 10 * 1024**2}),
        _held(3, 400, state=state, **{rate: 1024}),
    ]
    shell = _space(library_client(torrents=held))
    paper = shell.stage.palette.background

    inks = []
    for number in (2, 3):
        tile = _block_of(shell, number).tile
        inks.append(shell.draw(120, 36).rows[tile.y][tile.x + 1].ink)

    fast, slow = (
        sum(abs(a - b) for a, b in zip(ink, paper, strict=True)) for ink in inks
    )
    assert slow < fast


def test_the_tabs_are_the_folders_largest_first() -> None:
    rows = _rows(_space(_client()))

    assert rows[2].split() == [
        "Whole",
        "Disk",
        "films",
        "books",
        "(uncategorized)",
        # The key of the switches, at the end of the tabs.
        *("f", "Filters"),
    ]
    # Sizes: the torrent of films that lost its files counts too.
    assert rows[3].split() == [
        *("1.3", "TiB"),
        *("1.1", "TiB"),
        *("130.0", "GiB"),
        *("100.0", "GiB"),
    ]


def test_a_heading_of_the_map_steps_back_the_unit_of_its_size() -> None:
    shell = _space(_client())
    palette, frame = shell.stage.palette, shell.draw(120, 36)
    row, at = next(
        (number, line.index("TiB ─"))
        for number, line in enumerate(frame.text().splitlines())
        if "TiB ─" in line
    )

    assert frame.rows[row][at].ink == palette.faint
    assert frame.rows[row][at - 2].ink == palette.soft


def _dots(shell: Shell, tile: Tile) -> list[int]:
    """The dots of each column of the first row of `tile`: no name is there."""
    row = shell.draw(120, 36).rows[tile.y][tile.x : tile.x + tile.width]
    return [(ord(cell.glyph) - 0x2800).bit_count() for cell in row]


def _block_of(shell: Shell, number: int) -> Block:
    wanted = f"{number:040x}"
    (found,) = [b for b in _page(shell)._plan.blocks if wanted in b.hashes]
    return found


def _part(number: int, gib: float, done: float, **fields: Any) -> dict:
    """A torrent of which the share `done` is on disk."""
    completed = int(int(gib * GIB) * done)
    return _held(number, gib, completed=completed, **fields)


def test_a_torrent_is_as_large_as_its_size_whatever_it_holds() -> None:
    held = [
        _part(1, 400, 0.1, category="films", state="downloading"),
        _held(2, 100, category="films"),
    ]

    shell = _space(library_client(torrents=held))

    assert _rows(shell)[3].split() == ["500.0", "GiB", "500.0", "GiB"]
    assert _cursor(shell) == 1
    large, small = _block_of(shell, 1).tile, _block_of(shell, 2).tile
    ratio = large.width * large.height / (small.width * small.height)
    assert 3 < ratio < 5
    assert _fact(shell, "Size") == "400.0"
    assert _fact(shell, "Of Library") == "80.0%"
    assert "↓ Receiving 400.0 GiB" in screen(shell, 160, 45)


def test_deleting_frees_what_is_on_disk_and_the_card_says_so() -> None:
    held = [_part(1, 400, 0.1, state="downloading"), _held(2, 100)]
    shell = _space(library_client(torrents=held))

    assert _fact(shell, "Size") == "400.0"
    assert _fact(shell, "On Disk") == "40.0"
    assert _fact(shell, "Of Library") == "80.0%"
    assert _figure(shell, "Deleting frees") == "+ 40.0 GiB"

    shell.press_key("right")
    _sized(shell)

    assert _cursor(shell) == 2
    assert "On Disk" not in screen(shell)


def test_what_is_not_on_disk_yet_is_drawn_hollow() -> None:
    held = [
        _part(1, 400, 0.25, category="films"),
        _part(2, 100, 0.5, category="films", state="stoppedDL"),
    ]
    shell = _space(library_client(torrents=held))
    shell.press_key("right")

    for number, share, full, hollow in ((1, 0.25, 8, 4), (2, 0.5, 4, 2)):
        tile = _block_of(shell, number).tile
        done = math.ceil(share * tile.width)
        # The outer columns are rounded or shared with the next block.
        seen = _dots(shell, tile)
        assert set(seen[1:done]) == {full}, number
        assert set(seen[done:-1]) == {hollow}, number
        inks = [c.ink for c in shell.draw(120, 36).rows[tile.y][tile.x :]]
        assert inks[1] != inks[tile.width - 2], number


def test_a_grouped_block_is_drawn_full_for_its_part_on_disk() -> None:
    tiny = [_part(k, 1, k % 2, category="films") for k in range(100, 140)]
    held = [_held(1, 600, category="films"), *tiny]
    shell = _space(library_client(torrents=held))
    (rest,) = [b for b in _page(shell)._plan.blocks if b.rest]

    assert filled(rest, 10) == 5
    done = filled(rest, rest.tile.width)
    seen = _dots(shell, rest.tile)
    assert set(seen[1:done]) == {4} and set(seen[done:-1]) == {2}


def test_a_torrent_short_of_one_piece_is_not_drawn_whole() -> None:
    held = [_held(1, 4), _held(2, 4)]
    held[0]["completed"] -= 1
    shell = shell_on(library_client(torrents=held))
    usage = build_space_usage(shell.stage.controller._raw_torrents)
    blocks = plan(folders_of(usage), 0, Tile(2, 6, 116, 18)).blocks
    short, whole = sorted(blocks, key=lambda b: min(b.hashes))

    assert [filled(short, width) for width in (1, 2, 40)] == [0, 1, 39]
    assert [filled(whole, width) for width in (1, 2, 40)] == [1, 2, 40]


def test_a_torrent_of_unknown_progress_says_so() -> None:
    held = [
        _held(1, 400, category="films", state="missingFiles"),
        _held(2, 100, category="films"),
    ]
    shell = _space(library_client(torrents=held))
    shell.press_key("right")
    lost, whole = _block_of(shell, 1), _block_of(shell, 2)
    rows = shell.draw(120, 36).rows

    assert filled(lost, lost.tile.width) is None
    marks = [
        "".join(c.glyph for c in rows[t.y][t.x : t.x + t.width]).count("?")
        for t in (lost.tile, whole.tile)
    ]
    assert marks == [1, 0]
    # Neither full nor the dimmed hollow of what is known to be missing.
    seen = _dots(shell, lost.tile)
    assert set(seen[1:-2]) == {4}
    assert len({c.ink for c in rows[lost.tile.y][lost.tile.x + 1 :][:5]}) == 1
    assert "? On disk unknown" in screen(shell, 160, 45)


def _marks(shell: Shell, number: int) -> str:
    """What the first row of a block says, its dots left out."""
    x, y, width, _ = _block_of(shell, number).tile
    row = shell.draw(120, 36).rows[y][x : x + width]
    return "".join(c.glyph for c in row if not "⠀" <= c.glyph <= "⣿")


def test_a_block_that_needs_someone_says_so_without_its_colour() -> None:
    shell = _space(_client())

    assert _marks(shell, 1) == _marks(shell, 2) == ""
    # What it holds on disk is not known either.
    assert _marks(shell, 3) == "×?"
    assert _marks(shell, 4) == "!"

    shell.stage.state.selected_hashes = {f"{n:040x}" for n in (1, 3, 4)}
    assert [_marks(shell, n) for n in (1, 3, 4)] == ["✓", "✓×?", "✓!"]


@pytest.mark.parametrize("waits", ["stalledDL", "forcedDL"])
def test_a_block_that_no_switch_lights_keeps_its_sign_to_itself(
    waits: str,
) -> None:
    client = _client()
    client.torrents[2]["last_activity"] = int(time.time())
    client.torrents[3] |= {"state": waits, "last_activity": 1_600_000_000}
    shell = _space(client, "f", "down", "space", "enter")

    assert _page(shell).switched == (False, True)
    assert _marks(shell, 3) == "?"
    assert _marks(shell, 4) == ""


def test_the_same_library_gives_the_same_image_in_any_order() -> None:
    chance = random.Random(3)
    held = [
        _part(
            k,
            chance.choice([0.01, 1, 1, 5, 90]),
            chance.choice([0, 0.3, 1]),
            category=chance.choice("abc"),
            state=chance.choice(["stalledUP", "missingFiles", "stoppedDL"]),
        )
        for k in range(1, 60)
    ]
    first = _picture(_space(library_client(torrents=held)))
    chance.shuffle(held)

    assert _picture(_space(library_client(torrents=held))) == first


def test_two_folders_of_one_name_are_told_apart() -> None:
    usage = build_space_usage(
        [
            _held(1, 2, category="films", save_path="/data"),
            _held(2, 1, category="films", save_path="/mnt/cold"),
        ]
    )

    assert [folder.label for folder in folders_of(usage)] == [
        "films · data",
        "films · cold",
    ]


def test_every_torrent_is_in_one_block_inside_the_map() -> None:
    chance = random.Random(7)
    for trial in range(40):
        torrents = [
            _held(
                k,
                chance.paretovariate(0.7),
                category=chance.choice("abcd"),
                state=chance.choice(["stalledUP", "missingFiles"]),
            )
            for k in range(chance.randrange(1, 120))
        ]
        for item in torrents:
            item["completed"] = chance.randrange(item["size"] + 1)
            item["size"] = chance.choice([item["size"]] * 9 + [-1])
        folders = folders_of(build_space_usage(torrents))
        area = Tile(2, 6, *chance.choice([(116, 18), (256, 62), (30, 6)]))
        for view in range(len(folders) + 1):
            blocks = plan(folders, view, area).blocks

            cells = [
                (x, y)
                for block in blocks
                for x in range(block.tile.x, block.tile.x + block.tile.width)
                for y in range(block.tile.y, block.tile.y + block.tile.height)
            ]
            assert len(cells) == len(set(cells)), (trial, view)
            assert all(
                (done := filled(block, block.tile.width)) is None
                or 0 <= done <= block.tile.width
                for block in blocks
            ), (trial, view)
            assert all(
                area.x <= x < area.x + area.width
                and area.y <= y < area.y + area.height
                for x, y in cells
            ), (trial, view)
            hashes = [t.hash for block in blocks for t in block.torrents]
            assert len(hashes) == len(set(hashes)), (trial, view)
            if view:
                mine = {t.hash for t in folders[view - 1].torrents}
                assert set(hashes) == mine, (trial, view)


def test_every_block_is_reached_by_the_arrows() -> None:
    chance = random.Random(11)
    for trial in range(12):
        torrents = [
            _held(k, chance.paretovariate(0.8), category=chance.choice("abc"))
            for k in range(chance.randrange(1, 90))
        ]
        folders = folders_of(build_space_usage(torrents))
        for view in range(len(folders) + 1):
            blocks = plan(folders, view, Tile(2, 6, 116, 18)).blocks
            here = first_block(blocks)
            assert here is not None
            seen, left = {here.tile}, [here]
            while left:
                block = left.pop()
                for key in ("up", "down", "left", "right"):
                    other = neighbour(blocks, block, key)
                    if other.tile not in seen:
                        seen.add(other.tile)
                        left.append(other)
            assert len(seen) == len(blocks), (trial, view)


def test_the_frame_sums_what_deleting_the_torrent_would_free() -> None:
    shell = _space(_client())

    assert "example-1.iso" in screen(shell)
    assert _figure(shell, "Free now") == "931.3 GiB"
    assert _figure(shell, "Deleting frees") == "+ 600.0 GiB"
    assert _figure(shell, "Free after") == "1.5 TiB"


def test_what_is_not_known_is_said_never_nothing() -> None:
    client = library_client(
        torrents=[_held(1, 5, state="missingFiles", size=-1)], free_space=-1
    )

    shell = _space(client)

    assert "0 B" not in screen(shell)
    assert _rows(shell)[3].split() == ["unknown", "unknown"]
    assert _figure(shell, "Free now") == "unknown"
    assert _figure(shell, "Deleting frees") == "unknown"
    assert _figure(shell, "Free after") == "unknown"


def test_files_two_torrents_share_are_freed_once() -> None:
    shared = {"content_path": "/data/both", "category": "films"}
    client = library_client(
        torrents=[_held(1, 8, **shared), _held(2, 8, **shared)],
        free_space=0,
    )
    shell = _space(client)

    assert _figure(shell, "Deleting frees") == "nothing, shared"
    assert _figure(shell, "Free after") == "0 B"

    for number in (1, 2):
        shell.stage.controller.toggle_selection(f"{number:040x}")
    _sized(shell)

    assert _figure(shell, "Deleting frees") == "+ 8.0 GiB"
    assert _figure(shell, "Free after") == "8.0 GiB"
    assert "2 torrents selected" in screen(shell)


def test_a_selection_of_another_folder_is_said_not_shown() -> None:
    shell = _space(_client())
    shell.stage.controller.toggle_selection(f"{1:040x}")  # of films

    for key in ("tab", "tab", "a"):  # books
        shell.press_key(key)
    assert "(1 not shown)" in screen(shell)
    shell.press_key("p")

    assert "1 of them not shown here." in screen(shell)


def test_a_torrent_tagged_keep_says_so_before_it_is_deleted() -> None:
    client = library_client(
        torrents=[_held(1, 8, tags="Keep, old"), _held(2, 4)]
    )
    shell = _space(client)

    assert _fact(shell, "Tagged Keep") == "yes"

    for number in (1, 2):
        shell.stage.controller.toggle_selection(f"{number:040x}")
    _sized(shell)

    assert _fact(shell, "Tagged Keep") == "1"


def test_a_torrent_without_the_tag_says_nothing_of_it() -> None:
    shell = _space(library_client(torrents=[_held(1, 8, tags="keepsake")]))

    assert "Tagged Keep" not in screen(shell)


def test_tab_goes_round_the_folders() -> None:
    shell = _space(_client())

    seen = []
    for _ in range(4):
        shell.press_key("tab")
        _sized(shell)
        seen.append(_cursor(shell))

    # Each folder's largest, then the whole disk's: the cursor was never moved.
    assert seen == [1, 4, 6, 1]
    shell.press_key("shift+tab")
    _sized(shell)
    assert _cursor(shell) == 6
    assert "example-1.iso" not in screen(shell)


def test_enter_opens_the_folder_then_the_torrent_in_torrents() -> None:
    shell = _space(_client(), "right")
    inside = _cursor(shell)
    assert inside != 1

    shell.press_key("enter")
    _sized(shell)
    assert shell.page.title == "Space"
    shell.press_key("enter")

    assert shell.page.title == "Torrents"
    assert f"▎  example-{inside}.iso" in screen(shell)


def test_space_selects_the_block_and_escape_clears_then_goes_back() -> None:
    shell = _space(_client(), "tab", "space")
    state = shell.stage.state

    assert state.selected_hashes == {f"{1:040x}"}
    assert "✓" in screen(shell)
    assert "selected" in screen(shell)

    shell.press_key("space")
    assert state.selected_hashes == set()

    shell.press_key("space")
    shell.press_key("escape")
    assert state.selected_hashes == set()
    # The title of another folder, on the map of the whole disk alone.
    assert "books 130.0 GiB" not in screen(shell)

    shell.press_key("escape")
    assert "books 130.0 GiB" in screen(shell)


def test_a_torrent_hidden_in_torrents_is_not_selected() -> None:
    shell = _space(_client())
    shell.stage.controller.set_search("example-2")

    shell.press_key("space")

    assert shell.stage.state.selected_hashes == set()
    assert "1 torrent hidden in Torrents" in screen(shell)


def test_a_click_puts_the_cursor_on_the_block() -> None:
    shell = _space(_client())
    assert _cursor(shell) == 1
    (row,) = [n for n, line in enumerate(_rows(shell)) if "example-4" in line]
    column = _rows(shell)[row].index("example-4")

    shell.press(column, row)
    shell.release(column, row)
    shell.draw(120, 36)

    assert _cursor(shell) == 4


@pytest.mark.parametrize(
    ("state", "answer", "first", "second"),
    [
        (
            "stoppedUP",
            "Unregistered torrent",
            "Stopped.",
            "No tracker registers it any more.",
        ),
        ("downloading", "timed out", "Downloading", "Its announces fail."),
    ],
)
def test_what_the_trackers_say_comes_after_what_the_torrent_does(
    state: str, answer: str, first: str, second: str
) -> None:
    client = _client()
    client.torrents[0]["state"] = state
    client.trackers_by_hash[f"{1:040x}"] = [
        {"url": "https://dead.example/announce", "status": 4, "msg": answer}
    ]

    shell = _space(client)

    assert _cursor(shell) == 1
    said = screen(shell, 160, 45)
    assert 0 < said.index(first) < said.index(second)


def test_a_seed_whose_every_tracker_fails_is_failing() -> None:
    client = _client()
    client.torrents[2]["size"] = -1
    client.trackers_by_hash[f"{1:040x}"] = [
        {"url": "https://dead.example/announce", "status": 4, "msg": ""}
    ]

    shell = _space(client)

    assert "Its announces fail." in screen(shell)
    # At least: the one with missing files does not say its size.
    # Wide enough for the legend to keep its sizes.
    assert "× Failing ≥ 600.0 GiB" in screen(shell, 160, 45)


@pytest.mark.parametrize("lost", [1, 40])
def test_a_folder_of_unknown_size_stays_on_the_whole_disk(lost: int) -> None:
    client = library_client(
        torrents=[
            _held(1, 600, category="films"),
            *(
                _held(k, 1, category="books", state="missingFiles", size=-1)
                for k in range(2, 2 + lost)
            ),
        ]
    )

    shell = _space(client)

    rows = shell.draw(160, 45).rows
    assert "× Failing unknown" in screen(shell, 160, 45)
    # The map is above the legend, and its block of them is drawn failing.
    drawn = {c.ink for row in rows[:-11] for c in row if "⠁" <= c.glyph <= "⣿"}
    assert shell.stage.palette.error in drawn


def test_no_torrent_of_unknown_size_leaves_the_whole_disk() -> None:
    chance = random.Random(29)
    for trial in range(200):
        # Folders of very different weights, some of nothing known.
        folders = []
        for number in range(chance.randrange(1, 30)):
            unsized = chance.choice([False, False, True])
            members = [
                _held(
                    1000 * number + k,
                    chance.paretovariate(0.4),
                    category=f"c{number}",
                )
                for k in range(chance.randrange(1, 5))
            ]
            for item in members:
                if unsized and chance.choice([True, False]):
                    item["size"] = -1
            folders += members
        found = folders_of(build_space_usage(folders))
        area = Tile(2, 6, *chance.choice([(116, 18), (136, 22), (256, 62)]))

        shown = {
            h for block in plan(found, 0, area).blocks for h in block.hashes
        }

        unsized = {
            torrent.hash
            for folder in found
            for torrent in folder.torrents
            if torrent.size is None
        }
        assert unsized <= shown, trial


def _measured_characters(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every character the canvas asks the width of, as it asks."""
    asked: list[str] = []
    size = frame_module.get_character_cell_size

    def counting(character: str) -> int:
        asked.append(character)
        return size(character)

    monkeypatch.setattr(frame_module, "get_character_cell_size", counting)
    return asked


_LONG_NAMES = {
    "one word": "x" * 3000,
    "short words": "ab." * 1000,
    "wide letters": "漢" * 3000,
    "letters no cell shows": "a" + "\u0301" * 3000,
    "spaces and marks": "- _ . " * 500,
}


@pytest.mark.parametrize("name", _LONG_NAMES.values(), ids=_LONG_NAMES)
def test_wrapping_a_name_works_as_much_as_its_place(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _measured_characters(monkeypatch)

    rows = wrapped(name, 20, 4)

    # One look at the name, then a few at what its four lines can hold.
    assert len(asked) <= len(name) + 1000
    assert len(rows) <= 4
    assert all(width_of(row) <= 20 for row in rows)


def test_a_long_name_costs_an_image_a_few_reads_of_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = "x" * 2000
    held = {**_held(1, 600), "name": name}
    shell = _space(library_client(torrents=[held]))
    asked = _measured_characters(monkeypatch)

    said = shell.draw(120, 36).text()

    assert len(asked) <= 40 * len(name)
    assert "xxxx…" in said


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("keys", ["", "tab", "space", "tab tab", "down"])
def test_every_image_of_space_keeps_its_shape(
    size: tuple[int, int], keys: str
) -> None:
    shell = _space(_client(), *keys.split())

    frame = shell.draw(*size)

    assert (len(frame.rows), {len(row) for row in frame.rows}) == (
        size[1],
        {size[0]},
    )
    for line in frame.text().split("\n"):
        assert width_of(line) <= size[0]
    assert "Free after" in frame.text()


@pytest.mark.parametrize("opened", ["", "right", "tab", "space"])
def test_every_key_space_announces_does_something(opened: str) -> None:
    spelled = {
        "↑↓←→": ("up", "down", "left", "right"),
        "tab/shift tab": ("tab", "shift+tab"),
        "esc": ("escape",),
    }

    def fresh() -> Shell:
        return _space(_client(), *opened.split())

    hints = [hint.key for hint in fresh().page.hints() if hint]
    assert "enter" in hints
    for hint in hints:
        moved = []
        for key in spelled.get(hint, (hint,)):
            shell = fresh()
            before = _picture(shell)
            shell.press_key(key)
            moved.append(shell.finished or before != _picture(shell))
        # An arrow with nothing on its side stays where it is.
        assert any(moved) if hint == "↑↓←→" else all(moved), (opened, hint)


def test_the_servers_text_on_space_brings_no_control_character() -> None:
    client = _client()
    for item in client.torrents:
        item.update(name=HOSTILE, category=HOSTILE, save_path="/\x1b[2J")

    shell = _space(client)

    for key in ("", "tab", "space"):
        shell.press_key(key)
        _sized(shell)
        frame = shell.draw(120, 36)
        assert visible(HOSTILE)[:6] in frame.text()
        # What a frame would keep of a text written as it came.
        assert "[2J]" not in frame.text()
        for cell in (cell for row in frame.rows for cell in row):
            assert cell.glyph == "" or cell.glyph.isprintable()


def test_space_never_shows_an_announce_key() -> None:
    key = "0a1b2c3d" * 4
    client = _client()
    for item in client.torrents:
        item.update(
            name=f"One https://tracker.example/{key}/announce",
            category=f"tracker.example/{key}/announce",
        )
    shell = _space(client)

    drawn = [screen(shell)]
    for pressed in ("tab", "down", "enter", "space"):
        shell.press_key(pressed)
        _sized(shell)
        drawn.append(screen(shell))

    assert key[:4] not in "".join(drawn)
    assert "<redacted>" in "".join(drawn)


def test_an_empty_library_says_so() -> None:
    shell = _space(library_client(torrents=[]), "down", "enter", "space")

    assert shell.page.title == "Space"
    assert "No torrent yet" in screen(shell)


def test_the_map_stays_when_the_instance_is_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client()
    shell = _space(client)

    def fail(*args: object, **kwargs: object) -> None:
        raise ConnectionError("refused")

    monkeypatch.setattr(client, "sync_maindata", fail)
    shell.stage.controller.refresh()
    wait(shell, 1)

    said = screen(shell)
    assert "×" in said.split("\n")[0]
    assert "example-1.iso" in said
    assert "Whole Disk" in said


def test_the_page_waits_for_the_first_reading() -> None:
    shell = shell_on(_client())
    shell.press_key("4")

    assert "Reading the library" in screen(shell)


async def test_the_application_sizes_up_the_block_under_the_cursor(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    client = _client()
    app = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=0.05
    )

    async with app.run_test(size=(120, 36)) as pilot:

        async def until(reached: Callable[[], bool]) -> None:
            for _ in range(1500):
                if reached():
                    return
                await pilot.pause(0.02)
            raise AssertionError("never reached")

        state = app.controller.state
        await until(lambda: state.space.value is not None)
        await pilot.press("4")

        def sized() -> tuple[str, ...]:
            return state.freed.value[0] if state.freed.value else ()

        await until(lambda: bool(sized()))
        first = sized()
        await pilot.press("right")
        await until(lambda: sized() != first)

    assert not [name for name, *_ in client.calls if "delete" in name]


# -- what a delete frees, read list by list -----------------------------------

_FOUR = (f"{1:040x}",)


def _rootless(count: int) -> FakeQbitClient:
    """Torrents without a root folder in one download folder: judging one of
    them reads every list."""
    numbers = range(1, count + 1)
    client = library_client(
        torrents=[_held(n, 4, content_path="/data") for n in numbers]
    )
    client.files_by_hash = {f"{n:040x}": [f"own-{n}.iso"] for n in numbers}
    return client


def _lists_read(client: FakeQbitClient) -> int:
    return [name for name, *_ in client.calls].count("torrents_files")


def test_each_file_list_is_read_on_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _rootless(4)
    shell = shell_on(client)
    _read(shell)
    controller = shell.stage.controller
    lend, listing = controller._remote_operation, client.torrents_files
    # How many lists each borrowing of the client read.
    turns: list[int] = []

    @contextmanager
    def lending(still_wanted: Callable[[], bool]) -> Iterator[Any]:
        with lend(still_wanted) as lent:
            turns.append(0)
            yield lent

    def listed(torrent_hash: str) -> list[dict[str, Any]]:
        turns[-1] += 1
        return listing(torrent_hash)

    monkeypatch.setattr(controller, "_remote_operation", lending)
    monkeypatch.setattr(client, "torrents_files", listed)

    freed = controller.collect_freed(_FOUR)

    assert turns == [1, 1, 1, 1]
    assert freed is not None and freed[1].freed_bytes == 4 * GIB


def test_no_list_is_read_once_nobody_wants_the_figure() -> None:
    client = _rootless(4)
    shell = shell_on(client)
    _read(shell)

    freed = shell.stage.controller.collect_freed(
        _FOUR, lambda: not _lists_read(client)
    )

    assert freed is None
    assert _lists_read(client) == 1


@pytest.mark.parametrize(
    "error, reads",
    [
        (qbittorrentapi.APIConnectionError("cut"), 1),
        (qbittorrentapi.Forbidden403Error("refused"), 1),
        # An answer, even a bad one, keeps those files and goes on.
        (qbittorrentapi.NotFound404Error("gone"), 4),
        (qbittorrentapi.InternalServerError500Error("no"), 4),
    ],
    ids=["no answer", "refused", "not found", "server error"],
)
def test_the_lists_stop_at_the_first_one_that_gets_no_answer(
    error: Exception, reads: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _rootless(4)
    shell = shell_on(client)
    _read(shell)
    asked: list[str] = []

    def fail(torrent_hash: str) -> list[dict[str, Any]]:
        asked.append(torrent_hash)
        raise error

    monkeypatch.setattr(client, "torrents_files", fail)
    controller = shell.stage.controller

    if reads == 1:
        with pytest.raises(type(error)):
            controller.collect_freed(_FOUR)
    else:
        assert controller.collect_freed(_FOUR) is not None

    assert len(asked) == reads


async def test_the_application_reads_the_lists_again_only_for_a_change(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(canvas_app, "SPACE_SECONDS", 0.05)
    client = _rootless(3)
    listing, cut = client.torrents_files, [True]

    def listed(torrent_hash: str) -> list[dict[str, Any]]:
        if cut:
            cut.pop()
            raise qbittorrentapi.APIConnectionError("cut")
        return listing(torrent_hash)

    monkeypatch.setattr(client, "torrents_files", listed)
    app = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=0.05
    )

    async with app.run_test(size=(120, 36)) as pilot:

        async def until(reached: Callable[[], bool]) -> None:
            for _ in range(1500):
                if reached():
                    return
                await pilot.pause(0.02)
            raise AssertionError("never reached")

        state = app.controller.state

        async def listed_again() -> None:
            """Until the library was sized up several times more."""
            for _ in range(3):
                seen = state.space.value
                await until(lambda seen=seen: state.space.value is not seen)

        await until(lambda: state.space.value is not None)
        await pilot.press("4")
        # The first list got no answer: the next reading asks again.
        await until(
            lambda: state.freed.value is not None
            and state.freed.failure is None
        )
        await listed_again()
        before = _lists_read(client)

        for item in client.torrents:
            item["upspeed"] = 5_000
        await listed_again()
        assert _lists_read(client) == before

        assert state.freed.value is not None
        (target,) = state.freed.value[0]
        (item,) = [i for i in client.torrents if i["hash"] == target]
        item["completed"] -= 1
        await until(lambda: _lists_read(client) > before)
        await listed_again()
        before = _lists_read(client)

        # Another torrent comes to use the same folder.
        client.torrents.append(_held(9, 4, content_path="/data"))
        await until(lambda: _lists_read(client) > before)


async def test_no_list_is_asked_again_before_the_last_answer_is_taken_in(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    client = _rootless(3)
    app = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=60.0
    )
    handle = CanvasApp.on_worker_state_changed
    answers: list[Worker[Any]] = []

    def late(self: CanvasApp, event: Worker.StateChanged) -> None:
        # The library is sized up and the clock ticks before the answer.
        if event.worker.name == "freed" and event.state is WorkerState.SUCCESS:
            answers.append(event.worker)
            self.controller.apply_space(self.controller.collect_space())
            self._read_freed()
        handle(self, event)

    monkeypatch.setattr(CanvasApp, "on_worker_state_changed", late)

    async with app.run_test(size=(120, 36)) as pilot:
        space = app.controller.state.space
        await driving.until(
            pilot, lambda: app.controller.state.space is not space
        )
        await pilot.press("4")
        await driving.until(pilot, lambda: len(answers) >= 4)

        assert _lists_read(client) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("key, lists", [("right", 4), ("1", 1)])
async def test_a_read_under_way_is_neither_weighed_again_nor_left_running(
    key: str,
    lists: int,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    client = _rootless(3)
    listing, release = client.torrents_files, threading.Event()

    def listed(torrent_hash: str) -> list[dict[str, Any]]:
        files = listing(torrent_hash)
        release.wait(10)
        return files

    monkeypatch.setattr(client, "torrents_files", listed)
    app = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=0.05
    )
    weigh = app.controller.freed_basis
    # Whether each weighing of the listing held the interface.
    weighed: list[bool] = []

    def counted(hashes: tuple[str, ...]) -> object:
        weighed.append(threading.current_thread() is threading.main_thread())
        return weigh(hashes)

    monkeypatch.setattr(app.controller, "freed_basis", counted)

    async with app.run_test(size=(120, 36)) as pilot:

        async def until(reached: Callable[[], bool]) -> None:
            for _ in range(1500):
                if reached():
                    return
                await pilot.pause(0.02)
            raise AssertionError("never reached")

        controller, state = app.controller, app.controller.state
        await until(lambda: state.space.value is not None)
        await pilot.press("4")
        await until(lambda: _lists_read(client) == 1)
        # Many turns of the clock that asks, while the first list is read.
        await pilot.pause(0.3)
        assert weighed == [False]

        await pilot.press(key)
        # The clock tells the read under way that it is given up.
        await until(lambda: app._freed_aim == app.shell.page.wants_freed())
        release.set()
        if key == "right":
            await until(lambda: state.freed.value is not None)
            freed = state.freed.value
            assert freed is not None
            assert freed[0] == app.shell.page.wants_freed()
        await until(lambda: not app._under_way("freed", controller))

        assert _lists_read(client) == lists


def test_a_failure_met_after_its_read_was_forgotten_is_dropped() -> None:
    client = _rootless(1)
    app = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=1.0
    )

    # A read given up, handled once the next one had started, forgot it.
    app._apply_freed(app.controller, None, RuntimeError("cut"))

    assert app.controller.state.freed.failure is None


@pytest.mark.asyncio
@pytest.mark.parametrize("cut", [False, True], ids=["given up", "failed"])
async def test_a_late_answer_leaves_the_next_read_of_a_delete_alone(
    cut: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    client = _rootless(3)
    listing, turns = client.torrents_files, threading.Semaphore(0)
    asked: list[str] = []

    def listed(torrent_hash: str) -> list[dict[str, Any]]:
        asked.append(torrent_hash)
        first = len(asked) == 1
        files = listing(torrent_hash)
        turns.acquire(timeout=10)
        if cut and first:
            raise qbittorrentapi.APIConnectionError("cut")
        return files

    monkeypatch.setattr(client, "torrents_files", listed)
    app = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=0.05
    )
    apply = app._apply_freed
    # The first answer, kept back until the next read is under way.
    late: list[tuple[Any, ...]] = []
    answered: list[tuple[Any, ...]] = []

    def held(*answer: Any) -> None:
        if late:
            answered.append(answer)
            apply(*answer)
        else:
            late.append(answer)

    monkeypatch.setattr(app, "_apply_freed", held)

    async with app.run_test(size=(120, 36)) as pilot:

        async def until(reached: Callable[[], bool]) -> None:
            for _ in range(1500):
                if reached():
                    return
                await pilot.pause(0.02)
            raise AssertionError("never reached")

        controller, state = app.controller, app.controller.state
        await until(lambda: state.space.value is not None)
        await pilot.press("4")
        await until(lambda: len(asked) == 1)
        await pilot.press("right")
        app._read_freed()
        turns.release()
        await until(lambda: bool(late))
        app._read_freed()
        await until(lambda: len(asked) == 2)

        apply(*late[0])

        assert state.freed.failure is None
        turns.release(100)
        await until(lambda: bool(answered))
        app._read_freed()

        assert not app._under_way("freed", controller)
        assert len(asked) == 4


# -- a block that stands for several torrents ---------------------------------


def _grouped() -> FakeQbitClient:
    """One large torrent, and twenty too small to be drawn alone."""
    small = [
        {**_held(k, 0.01, category="films"), "name": f"keep-{k}"}
        for k in range(100, 119)
    ]
    odd = {**_held(119, 0.01, category="films"), "name": "odd-119"}
    large = _held(1, 600, category="films")
    return library_client(torrents=[large, *small, odd])


def _on_the_grouped_block(shell: Shell) -> frozenset[str]:
    for key in ("right", "down") * 4:
        if len(_page(shell).wants_freed()) > 1:
            break
        shell.press_key(key)
    block = frozenset(_page(shell).wants_freed())
    assert len(block) > 1
    return block


def test_space_twice_on_a_grouped_block_takes_back_what_it_put() -> None:
    shell = _space(_grouped())
    shell.stage.controller.set_search("keep")
    block = _on_the_grouped_block(shell)
    state = shell.stage.state

    shell.press_key("space")

    assert state.selected_hashes == block - {f"{119:040x}"}
    assert "✓" in screen(shell)

    shell.press_key("space")

    assert state.selected_hashes == set()
    assert "✓" not in screen(shell)


# -- from one reading to the next ---------------------------------------------


def _listed_again(shell: Shell) -> None:
    controller = shell.stage.controller
    controller.refresh()
    controller.apply_space(controller.collect_space())
    _sized(shell)


def test_the_cursor_stays_on_its_torrent_from_one_reading_to_the_next() -> None:
    client = _client()
    shell = _space(client)
    assert _cursor(shell) == 1
    (item,) = [i for i in client.torrents if i["hash"] == f"{6:040x}"]
    item.update(size=900 * GIB, completed=900 * GIB)

    _listed_again(shell)

    assert _cursor(shell) == 1

    client.torrents[:] = [
        i for i in client.torrents if i["hash"] != f"{1:040x}"
    ]
    _listed_again(shell)

    assert _cursor(shell) == 6


def test_a_free_space_that_could_not_be_read_again_is_not_said_current() -> (
    None
):
    shell = _space(_client())
    assert _figure(shell, "Free now") == "931.3 GiB"

    shell.stage.controller.apply_read_failure(
        "free_space", ConnectionError("cut")
    )

    assert _figure(shell, "Free now") == "unknown"
    assert _figure(shell, "Free after") == "unknown"
    assert _figure(shell, "Deleting frees") == "+ 600.0 GiB"


# -- what the frame may claim --------------------------------------------------


def _fact(shell: Shell, title: str) -> str:
    """The first word drawn under `title`."""
    rows = _rows(shell)
    (number,) = [n for n, row in enumerate(rows) if title in row]
    return rows[number + 1][rows[number].index(title) :].split()[0]


def test_a_torrent_being_moved_is_not_said_shared() -> None:
    client = library_client(torrents=[_held(1, 8, state="moving"), _held(2, 4)])

    shell = _space(client)

    assert _figure(shell, "Deleting frees") == "nothing, kept"


def test_no_share_is_drawn_from_a_total_that_is_only_a_minimum() -> None:
    held = _held(1, 3)
    known = _space(library_client(torrents=[held, _held(2, 1)]))
    unsized = _held(2, 1, size=-1)

    shell = _space(library_client(torrents=[held, unsized]))

    assert _fact(known, "Of Library") == "75.0%"
    assert _fact(shell, "Of Library") == "unknown"


def test_a_torrent_beside_another_is_never_said_the_whole_library() -> None:
    shell = _space(library_client(torrents=[_held(1, 9999), _held(2, 1)]))

    assert _fact(shell, "Of Library") == "99.9%"


async def test_the_application_ties_a_failed_read_to_its_torrents(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    client = _rootless(3)
    listing, answers = client.torrents_files, threading.Event()
    cut = [True]

    def listed(torrent_hash: str) -> list[dict[str, Any]]:
        if cut[0]:
            raise qbittorrentapi.APIConnectionError("cut")
        answers.wait(10)
        return listing(torrent_hash)

    monkeypatch.setattr(client, "torrents_files", listed)
    app = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=0.05
    )

    async with app.run_test(size=(120, 36)) as pilot:

        async def until(reached: Callable[[], bool]) -> None:
            for _ in range(1500):
                if reached():
                    return
                await pilot.pause(0.02)
            raise AssertionError("never reached")

        state = app.controller.state
        await until(lambda: state.space.value is not None)
        await pilot.press("4")
        await until(lambda: state.freed.failure is not None)
        assert _figure(app.shell, "Deleting frees") == "unknown"

        cut[0] = False
        first = app.shell.page.wants_freed()
        await pilot.press("right")

        assert app.shell.page.wants_freed() != first
        assert _figure(app.shell, "Deleting frees") == "…"
        answers.set()
        await until(lambda: _figure(app.shell, "Deleting frees") != "…")

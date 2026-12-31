from __future__ import annotations

import math

import pytest

from qbit_core.features.peers import (
    PeerTraffic,
    TorrentTraffic,
    merge_peer_traffic,
)
from qbit_ops.tui.canvas.atlas import COLUMNS, NORTH, ROWS, load_atlas
from qbit_ops.tui.canvas.camera import MEMORY, PATIENCE, Camera
from qbit_ops.tui.canvas.colours import mix
from qbit_ops.tui.canvas.flow import Flow
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.globe import TILT, TURN, Glow, Sphere, _seen_from
from qbit_ops.tui.canvas.pages.overview import OverviewPage
from qbit_ops.tui.canvas.palettes import DEFAULT_PALETTE, PALETTES
from tests.canvas_library import library_client, shell_on, wait

pytestmark = pytest.mark.tui

WORLD = load_atlas()
PALETTE = PALETTES[DEFAULT_PALETTE]
WIDTH, HEIGHT = 80, 40
LIT = Glow(reveal=1.0, traffic=1.0, share=1.0, sending=1.0)
#: The dots of a braille character, line by line.
_DOT_BITS = (0x01, 0x08, 0x02, 0x10, 0x04, 0x20, 0x40, 0x80)


@pytest.fixture(scope="module")
def sphere() -> Sphere:
    return Sphere(72, WIDTH, 2 * HEIGHT, WORLD)


def _globe(
    sphere: Sphere,
    latitude: float,
    longitude: float,
    glows: dict[str, Glow] | None = None,
    *,
    daylight: float = 1.0,
) -> Frame:
    frame = Frame(WIDTH, HEIGHT, PALETTE)
    sphere.draw(frame, latitude, longitude, glows or {}, daylight=daylight)
    return frame


def _under(
    sphere: Sphere, i: int, j: int, latitude: float, longitude: float
) -> tuple[float, float, int] | None:
    """The place under a dot and its country on the map, 0 for the sea,
    worked out the plain way. `None` beside the globe."""
    x = (i + 0.5 - sphere.centre_x) / sphere.radius
    y = (sphere.centre_y - j - 0.5) / sphere.radius
    if x * x + y * y >= 1:
        return None
    z = math.sqrt(1 - x * x - y * y)
    sine = math.sin(math.radians(latitude))
    cosine = math.cos(math.radians(latitude))
    lat = math.degrees(math.asin(y * cosine + z * sine))
    turned = math.degrees(math.atan2(x, z * cosine - y * sine))
    lon = (turned + longitude + 180) % 360
    if lat >= NORTH:
        return lat, lon, 0
    line = min(ROWS - 1, int((NORTH - lat) * 2))
    return lat, lon, WORLD.grid[line * COLUMNS + int(lon * 2)]


def _is_on_a_line(
    sphere: Sphere, i: int, j: int, latitude: float, longitude: float
) -> bool:
    """Whether a parallel or a meridian passes just after a dot."""
    here = _under(sphere, i, j, latitude, longitude)
    right = _under(sphere, i + 1, j, latitude, longitude) or here
    below = _under(sphere, i, j + 1, latitude, longitude) or here
    assert here and right and below
    return here[1] // 20 != right[1] // 20 or here[0] // 20 != below[0] // 20


# -- the map -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "latitude", "longitude"),
    [
        ("FR", 46.5, 2.5),
        ("BR", -10, -52),
        ("AU", -25, 134),
        ("US", 40, -100),
        ("JP", 36, 138),
        ("NZ", -44, 170.5),
        ("RU", 65, 178),
    ],
)
def test_a_country_stands_where_it_is(
    sphere: Sphere, code: str, latitude: float, longitude: float
) -> None:
    middle = WIDTH // 2, HEIGHT // 2

    assert sphere.countries_at(*middle, latitude, longitude) == [code]


def test_the_sea_belongs_to_nobody(sphere: Sphere) -> None:
    assert sphere.countries_at(WIDTH // 2, HEIGHT // 2, 0, -30) == []


# -- the image ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("latitude", "longitude"),
    [(46.5, 10.125), (-20, -52.375), (70, 179.875), (0, -30)],
)
def test_each_cell_shows_what_is_under_its_dots(
    latitude: float, longitude: float
) -> None:
    # Off the middle of a dot: none then falls right on a line.
    sphere = Sphere(40, 44.3, 45.8, WORLD)
    lit = {"FR", "BR", "RU", "US", "CN"}
    # The same countries send everywhere, receive everywhere, or do both.
    sending, receiving, both = (
        _globe(
            sphere,
            latitude,
            longitude,
            {code: Glow(1.0, 1.0, share, 1.0, 1.0) for code in lit},
        )
        for share in (1.0, 0.0, 0.4)
    )
    rim = {(column, row) for column, row, *_ in sphere._rim}
    shining = {WORLD.numbers[code] for code in lit}
    met = set()

    for row in range(HEIGHT):
        for column in range(WIDTH):
            if (column, row) in rim:
                continue
            land = sand = lines = 0
            sends = None
            for dot, bit in enumerate(_DOT_BITS):
                i, j = 2 * column + dot % 2, 4 * row + dot // 2
                place = _under(sphere, i, j, latitude, longitude)
                if place is None or place[0] >= NORTH:
                    continue
                lat, lon, country = place
                kept = (dot + dot // 2) % 2 == 0
                if country:
                    land |= bit
                    sand |= bit if kept else 0
                elif kept and _is_on_a_line(sphere, i, j, latitude, longitude):
                    lines |= bit
                if country in shining and sends is None:
                    patch = (
                        int(lon * 2) // 6 * 7 + int((NORTH - lat) * 2) // 6 * 5
                    )
                    sends = (patch % 10 + 0.5) / 10 < 0.4
            shown = lines if not sand else sand
            if sends is not None:
                shown = land
                like = sending if sends else receiving
                assert both.rows[row][column] == like.rows[row][column]
            glyph = chr(0x2800 + shown) if shown else " "
            assert both.rows[row][column].glyph == glyph
            met.add((bool(lines), bool(sand), sends))

    assert {(True, False, None), (False, True, None)} <= met
    assert {(False, True, True), (False, True, False)} <= met


def test_a_globe_half_outside_does_not_come_back_on_the_other_side() -> None:
    shown = _globe(Sphere(20, 0, 0, WORLD), 46, 10, {"FR": LIT}).rows

    assert any(cell.glyph != " " for row in shown[:6] for cell in row[:11])
    assert all(cell.glyph == " " for row in shown for cell in row[12:])
    assert all(cell.glyph == " " for row in shown[7:] for cell in row)


def test_the_globe_turns_a_few_dots_at_a_time(sphere: Sphere) -> None:
    here, next_to = (_globe(sphere, 46, 10 + by) for by in (0, TURN))

    cells = [
        (was, now)
        for old, new in zip(here.rows, next_to.rows, strict=True)
        for was, now in zip(old, new, strict=True)
        if was.glyph != " "
    ]

    assert 0 < sum(was != now for was, now in cells) < len(cells) / 12


@pytest.mark.parametrize("radius", [0.1, 0.4, 0.7, 1, 2])
def test_a_globe_of_hardly_a_dot_is_drawn(radius: float) -> None:
    _globe(Sphere(radius, 3, 3, WORLD), 46, 10, {"FR": LIT, "SG": LIT})


def test_an_image_owes_nothing_to_the_ones_before_it(sphere: Sphere) -> None:
    lit = {"FR": LIT, "BE": Glow(1.0, 0.4, 0.5, 0.2, 0.9), "SG": LIT}
    for latitude, longitude, glows, daylight in (
        (46, 10, lit, 0.2),
        (46, 10, lit, 0.6),
        (46, 10, {}, 0.6),
        (46, 10.125, lit, 1.0),
        (20, 100, lit, 1.0),
        (46, 10, lit, 1.0),
    ):
        used = _globe(sphere, latitude, longitude, glows, daylight=daylight)

        new = Sphere(sphere.radius, sphere.centre_x, sphere.centre_y, WORLD)
        fresh = _globe(new, latitude, longitude, glows, daylight=daylight)

        assert used.rows == fresh.rows


def test_a_country_lights_its_own_cells_and_no_other(sphere: Sphere) -> None:
    dark = _globe(sphere, 46, 10)
    lit = _globe(sphere, 46, 10, {"FR": LIT})

    changed = [
        (column, row)
        for row in range(HEIGHT)
        for column in range(WIDTH)
        if dark.rows[row][column] != lit.rows[row][column]
    ]

    assert changed
    for column, row in changed:
        assert "FR" in sphere.countries_at(column, row, 46, 10)


def test_a_country_that_sends_and_receives_shows_both(sphere: Sphere) -> None:
    both = Glow(1.0, 1.0, share=0.5, sending=0.6, receiving=0.6)
    inks = {
        cell.ink
        for row in _globe(sphere, 40, -100, {"US": both}).rows
        for cell in row
    }

    assert any(red > blue + 60 for red, _, blue in inks)
    assert any(blue > red + 60 for red, _, blue in inks)


def test_a_country_too_small_for_the_map_shows_with_a_peer(
    sphere: Sphere,
) -> None:
    place = WORLD.countries["SG"]
    seen = place.latitude, place.longitude

    dark, lit = _globe(sphere, *seen), _globe(sphere, *seen, {"SG": LIT})

    assert "SG" not in WORLD.drawn
    assert dark.text() != lit.text()


def test_the_image_follows_the_theme(sphere: Sphere) -> None:
    for name in ("Midnight", "Paper", "Midnight"):
        frame = Frame(WIDTH, HEIGHT, PALETTES[name])
        sphere.draw(frame, 46, 10, {"FR": LIT})
        papers = {cell.paper for row in frame.rows for cell in row}
        assert papers == {PALETTES[name].background}


# -- the rim -----------------------------------------------------------------

_EYES = [(30.0, 0.0), (70.0, -40.0), (-20.0, 135.0), (0.0, -100.0)]
_WINDOWS = [(80, 24), (110, 32), (120, 36), (260, 80)]


def _braille(glyph: str) -> int:
    return ord(glyph) - 0x2800 if "\u2800" <= glyph <= "\u28ff" else 0


def _missing_rim(frame: Frame, sphere: Sphere) -> list[tuple[int, int]]:
    rim = [
        (column, row, bits)
        for column, row, bits, _ in sphere._rim
        if 0 <= row < frame.height and 0 <= column < frame.width
    ]
    assert rim
    return [
        (column, row)
        for column, row, bits in rim
        if _braille(frame.rows[row][column].glyph) & bits != bits
    ]


@pytest.mark.parametrize("size", _WINDOWS)
def test_the_rim_of_the_overview_globe_is_never_broken(
    size: tuple[int, int],
) -> None:
    shell = shell_on(library_client())
    wait(shell, 8)
    page = shell.page
    assert isinstance(page, OverviewPage)

    for latitude, longitude in _EYES:
        page._camera.latitude, page._camera.longitude = latitude, longitude
        frame = shell.draw(*size)

        assert not _missing_rim(frame, page._sphere), (latitude, longitude)


@pytest.mark.parametrize("size", _WINDOWS)
def test_the_rim_of_the_welcome_globe_is_never_broken(
    size: tuple[int, int],
) -> None:
    shell = shell_on(library_client(), read=False, first_run=lambda *_: None)
    wait(shell, 8)
    page = shell.welcome
    assert page is not None

    for latitude, longitude in _EYES:
        page._camera.latitude, page._camera.longitude = latitude, longitude
        frame = Frame(*size, PALETTE)
        page.draw(frame)

        assert page._sphere is not None
        assert not _missing_rim(frame, page._sphere), (latitude, longitude)


def _without_rim() -> Sphere:
    sphere = Sphere(72, WIDTH, 2 * HEIGHT, WORLD)
    sphere._rim = []
    return sphere


@pytest.mark.parametrize("daylight", [1.0, 0.5])
def test_the_rim_keeps_the_ground_and_takes_a_lit_country_colour(
    sphere: Sphere, daylight: float
) -> None:
    glows = {code: LIT for code in [*sorted(WORLD.countries)[::2], "SG"]}
    bare = _without_rim()
    met: set[str] = set()

    for latitude, longitude in [*_EYES, (-60.0, 40.0)]:
        frames = []
        for drawn, shining in ((sphere, glows), (bare, glows), (bare, {})):
            frame = Frame(WIDTH, HEIGHT, PALETTE)
            drawn.draw(frame, latitude, longitude, shining, daylight=daylight)
            frames.append(frame)
        whole, ground, dark = frames
        for column, row, bits, light in sphere._rim:
            if not (0 <= row < HEIGHT and 0 <= column < WIDTH):
                continue
            cell, under = whole.rows[row][column], ground.rows[row][column]
            lit = under != dark.rows[row][column]
            rim = mix(PALETTE.line, PALETTE.rim, light)
            rim = mix(PALETTE.background, rim, daylight)

            assert _braille(cell.glyph) == bits | _braille(under.glyph)
            assert cell.ink == (under.ink if lit else rim)
            met.add("lit" if lit else "rest" if under != whole.blank else "-")

    assert met == {"lit", "rest", "-"}


def test_a_small_country_on_the_rim_keeps_its_colour(sphere: Sphere) -> None:
    place = WORLD.countries["SG"]
    x, y, _ = _seen_from(place.latitude, place.longitude, -60, 40)
    column = int((sphere.centre_x + sphere.radius * x) // 2)
    row = int((sphere.centre_y - sphere.radius * y) // 4)
    rim = {(c, r): bits for c, r, bits, _ in sphere._rim}

    lit = _globe(sphere, -60, 40, {"SG": LIT}).rows[row][column]
    alone = _globe(_without_rim(), -60, 40, {"SG": LIT}).rows[row][column]

    assert (column, row) in rim
    assert _braille(lit.glyph) == rim[column, row] | _braille("⠶")
    assert lit.ink == alone.ink


# -- what it looks at --------------------------------------------------------


def _watch(camera: Camera, seconds: float, **rates: float) -> None:
    traffic = {code: (rate, 1) for code, rate in rates.items()}
    for _ in range(round(seconds / 0.1)):
        camera.advance(0.1, traffic)


def _is_near(camera: Camera, code: str) -> bool:
    place = WORLD.countries[code]
    turn = (camera.longitude - place.longitude + 180) % 360 - 180
    return abs(turn) < 25 and abs(camera.latitude - place.latitude) < 25


def test_the_globe_goes_to_the_busiest_place() -> None:
    camera = Camera(WORLD)

    _watch(camera, 15, JP=5e6, FR=1e5)

    assert _is_near(camera, "JP")


def test_a_burst_elsewhere_does_not_move_it_but_a_new_habit_does() -> None:
    camera = Camera(WORLD)
    _watch(camera, 30, FR=1e6)

    # Long enough for the average to change sides, not to have settled.
    _watch(camera, MEMORY + PATIENCE / 3, FR=1e6, BR=9e6)
    assert _is_near(camera, "FR")

    _watch(camera, 2 * PATIENCE, FR=1e6, BR=9e6)
    assert _is_near(camera, "BR")


def test_a_chosen_country_comes_to_the_middle_until_released() -> None:
    camera = Camera(WORLD)
    _watch(camera, 15, FR=1e6, AU=1e3)

    camera.choose("AU")
    _watch(camera, 10, FR=1e6, AU=1e3)
    assert _is_near(camera, "AU")

    camera.follow_traffic()
    _watch(camera, 10, FR=1e6, AU=1e3)
    assert _is_near(camera, "FR")


def test_a_push_turns_the_globe_then_it_comes_back() -> None:
    camera = Camera(WORLD)
    _watch(camera, 15, FR=1e6)
    before = camera.longitude

    camera.turn(1)
    _watch(camera, 3, FR=1e6)
    assert camera.by_hand
    assert camera.longitude > before + 10

    _watch(camera, 60, FR=1e6)
    assert not camera.by_hand
    assert _is_near(camera, "FR")


def test_without_animation_the_globe_rests() -> None:
    camera = Camera(WORLD, calm=True)
    _watch(camera, 20, FR=1e6)
    before = camera.latitude, camera.longitude

    _watch(camera, 20, FR=1e6)

    assert (camera.latitude, camera.longitude) == pytest.approx(before, abs=0.1)
    assert not camera.busy


def test_the_drift_says_when_the_image_will_change() -> None:
    camera = Camera(WORLD)
    _watch(camera, 20, FR=1e6)

    for _ in range(50):
        wait = min(camera.seconds_to_next(TILT, TURN), 0.5)
        before = round(camera.latitude / TILT), round(camera.longitude / TURN)
        camera.advance(0.8 * wait, {"FR": (1e6, 1)})
        after = round(camera.latitude / TILT), round(camera.longitude / TURN)
        assert before == after
        camera.advance(0.4 * wait, {"FR": (1e6, 1)})


# -- the countries as they come and go ----------------------------------------


def _reading(**rates: int) -> PeerTraffic:
    return merge_peer_traffic(
        TorrentTraffic("a", code, 1, rate, 0) for code, rate in rates.items()
    )


def _let(flow: Flow, seconds: float, read: PeerTraffic) -> None:
    for _ in range(round(seconds / 0.1)):
        flow.advance(0.1, read)


def test_a_country_settles_on_its_rate_then_the_image_rests() -> None:
    flow, read = Flow(), _reading(FR=100_000, NL=5_000_000)

    flow.advance(0.1, read)
    assert flow.moving and flow.appearing
    assert flow.countries["FR"].sent < 100_000

    _let(flow, 20, read)
    assert not flow.moving
    assert flow.countries["FR"].sent == 100_000


def test_a_country_without_peers_fades_away() -> None:
    flow = Flow()
    _let(flow, 10, _reading(FR=100_000, NL=100_000))

    without = _reading(FR=100_000)
    flow.advance(0.1, without)
    assert "NL" in flow.countries
    assert "NL" not in flow.traffic()

    _let(flow, 10, without)
    assert list(flow.countries) == ["FR"]


def test_choosing_a_country_dims_the_others() -> None:
    flow = Flow(calm=True)
    flow.advance(0.1, _reading(FR=100_000, NL=100_000))

    glows = flow.glows("FR")

    assert glows["FR"].reveal > glows["NL"].reveal > 0

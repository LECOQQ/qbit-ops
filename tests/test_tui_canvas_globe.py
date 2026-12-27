from __future__ import annotations

import pytest

from qbit_core.features.peers import (
    PeerTraffic,
    TorrentTraffic,
    merge_peer_traffic,
)
from qbit_ops.tui.canvas.atlas import load_atlas
from qbit_ops.tui.canvas.camera import MEMORY, PATIENCE, Camera
from qbit_ops.tui.canvas.flow import Flow
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.globe import STEP, Glow, Sphere
from qbit_ops.tui.canvas.palettes import DEFAULT_PALETTE, PALETTES

pytestmark = pytest.mark.tui

WORLD = load_atlas()
PALETTE = PALETTES[DEFAULT_PALETTE]
WIDTH, HEIGHT = 80, 40
LIT = Glow(reveal=1.0, traffic=1.0, share=1.0, sending=1.0)


@pytest.fixture(scope="module")
def sphere() -> Sphere:
    return Sphere(72, WIDTH, 2 * HEIGHT, WORLD)


def _globe(
    sphere: Sphere,
    latitude: float,
    longitude: float,
    glows: dict[str, Glow] | None = None,
) -> Frame:
    frame = Frame(WIDTH, HEIGHT, PALETTE)
    sphere.draw(frame, latitude, longitude, glows or {})
    return frame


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
        wait = min(camera.seconds_to_next(STEP), 0.5)
        before = round(camera.latitude / STEP), round(camera.longitude / STEP)
        camera.advance(0.8 * wait, {"FR": (1e6, 1)})
        after = round(camera.latitude / STEP), round(camera.longitude / STEP)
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

"""Where the globe looks: the busiest place, a chosen country, or a hand."""

from __future__ import annotations

import math
from collections.abc import Mapping

from qbit_ops.tui.canvas.atlas import Atlas, Vector

#: Seconds of traffic the focus remembers, then how long and by how much
#: another place must lead before the globe leaves the one it is on.
MEMORY, PATIENCE, LEAD = 30.0, 15.0, 1.25

_HAND_SECONDS = 6.0
_SWAY_DEGREES = 4.0
_AT_REST = (25.0, 10.0)
#: What a connected peer weighs next to bytes per second: enough to
#: choose a place when nothing moves, nothing once data does.
_PEER_WEIGHT = 2048.0


class Focus:
    """The busiest place, on an average, so that it does not flicker."""

    def __init__(self, world: Atlas) -> None:
        self._world = world
        self.shares: dict[str, float] = {}
        self._country: str | None = None
        self._resting: str | None = None
        self._challenged = 0.0

    def follow(
        self, dt: float, traffic: Mapping[str, tuple[float, int]]
    ) -> tuple[float, float] | None:
        """Take one step with `(rate, peers)` by country code. Returns the
        latitude and longitude to look at, `None` while nobody is known."""
        weights = {
            code: rate + peers * _PEER_WEIGHT
            for code, (rate, peers) in traffic.items()
            if code in self._world.places
        }
        total = sum(weights.values())
        if not total:
            return None
        self._remember(dt, weights, total)
        self._choose(dt)
        return self._place()

    def _remember(
        self, dt: float, weights: Mapping[str, float], total: float
    ) -> None:
        gain = 1 - math.exp(-dt / MEMORY) if self.shares else 1.0
        for code in self.shares.keys() | weights.keys():
            share = weights.get(code, 0.0) / total
            kept = self.shares.get(code, 0.0)
            self.shares[code] = kept + (share - kept) * gain
        self.shares = {
            code: share for code, share in self.shares.items() if share > 1e-4
        }

    def _weight_around(self, code: str) -> float:
        place = self._world.places[code]
        return sum(
            share * _nearness(self._world.places[other], place)
            for other, share in self.shares.items()
        )

    def _choose(self, dt: float) -> None:
        best = max(sorted(self.shares), key=self._weight_around)
        if self._country not in self.shares:
            self._country, self._challenged = best, 0.0
            return
        assert self._country is not None
        ahead = self._weight_around(best) > LEAD * self._weight_around(
            self._country
        )
        self._challenged = self._challenged + dt if ahead else 0.0
        if self._challenged > PATIENCE:
            self._country, self._challenged = best, 0.0

    def _place(self) -> tuple[float, float]:
        """The middle of what is active around, brought to the nearest
        active country: never a point at sea."""
        places = self._world.places
        assert self._country is not None
        middle = places[self._country]
        for _ in range(6):
            pull = [0.0, 0.0, 0.0]
            for code, share in self.shares.items():
                weight = math.sqrt(share) * _nearness(places[code], middle)
                for axis in range(3):
                    pull[axis] += weight * places[code][axis]
            length = math.sqrt(sum(value * value for value in pull))
            middle = (
                pull[0] / length,
                pull[1] / length,
                pull[2] / length,
            )
        nearest = min(
            sorted(self.shares),
            key=lambda code: _angle(places[code], middle),
        )
        if self._resting not in self.shares or _angle(
            places[self._resting or nearest], middle
        ) > _angle(places[nearest], middle) + math.radians(4):
            self._resting = nearest
        country = self._world.countries[self._resting or nearest]
        # A little lower: the country then sits in the upper half, as on a
        # real globe.
        lower = 5 if country.latitude > 20 else 0
        return country.latitude - lower, country.longitude


class Camera:
    """The position of the globe, and what moves it."""

    def __init__(self, world: Atlas, *, calm: bool = False) -> None:
        self._world = world
        self._focus = Focus(world)
        self._time = 0.0
        self._target = _AT_REST
        self._speed_lat = 0.0
        self._speed_lon = 0.0 if calm else 60.0
        self._released_at: float | None = None
        self.calm = calm
        self.latitude, self.longitude = _AT_REST
        self.country: str | None = None
        self.held = False

    @property
    def by_hand(self) -> bool:
        return self._released_at is not None

    @property
    def busy(self) -> bool:
        """Whether the globe moves faster than its own drift."""
        speed = abs(self._speed_lat) + abs(self._speed_lon)
        return self.held or self.by_hand or speed > (0.2 if self.calm else 3)

    def seconds_to_next(self, tilt: float, turn: float) -> float:
        """How long the drift takes to round to another `tilt` degrees of
        latitude, or `turn` degrees of longitude."""
        waits = []
        for place, speed, step in (
            (self.latitude, self._speed_lat, tilt),
            (self.longitude, self._speed_lon, turn),
        ):
            if abs(speed) > 1e-3:
                past = place / step - round(place / step)
                ahead = 0.5 - past if speed > 0 else 0.5 + past
                waits.append(ahead * step / abs(speed))
        return min(waits, default=math.inf)

    def share_of(self, code: str) -> float:
        """The part of the recent traffic a country takes."""
        return self._focus.shares.get(code, 0.0)

    def advance(
        self, dt: float, traffic: Mapping[str, tuple[float, int]]
    ) -> None:
        self._time += dt
        self._target = self._focus.follow(dt, traffic) or self._target
        if self.held:
            return
        if self._released_at is not None:
            if self._time - self._released_at < _HAND_SECONDS:
                self._coast(dt)
                return
            self._released_at = None
        self._spring(dt)

    def _coast(self, dt: float) -> None:
        brake = math.exp(-dt / 0.7)
        self.longitude += self._speed_lon * dt
        self.latitude = _tilt(self.latitude + self._speed_lat * dt)
        self._speed_lon *= brake
        self._speed_lat *= brake

    def _spring(self, dt: float) -> None:
        """A damped spring: it leaves and arrives without a jolt."""
        latitude, longitude = self._target
        stiffness = 1.3
        chosen = self._world.countries.get(self.country or "")
        if chosen is not None:
            latitude, longitude = chosen.latitude, chosen.longitude
            stiffness = 2.6
        elif not self.calm:
            longitude += _SWAY_DEGREES * math.sin(self._time * 0.3)
        latitude = max(-35.0, min(60.0, latitude))
        steps = max(1, round(dt / 0.02))
        h = dt / steps
        for _ in range(steps):
            gap = (longitude - self.longitude + 180) % 360 - 180
            self._speed_lon += (
                stiffness**2 * gap - 2 * stiffness * self._speed_lon
            ) * h
            self._speed_lat += (
                stiffness**2 * (latitude - self.latitude)
                - 2 * stiffness * self._speed_lat
            ) * h
            self.longitude += self._speed_lon * h
            self.latitude += self._speed_lat * h

    # -- by hand -----------------------------------------------------------

    def choose(self, country: str | None) -> None:
        self.country, self._released_at = country, None

    def follow_traffic(self) -> None:
        self.country = self._released_at = None

    def grab(self) -> None:
        self._speed_lat = self._speed_lon = 0.0

    def drag(self, dx: float, dy: float, radius: float, dt: float) -> None:
        """The place under the pointer stays under it. `dx` and `dy` are in
        dots."""
        cosine = max(0.35, math.cos(math.radians(self.latitude)))
        turn = -math.degrees(dx / radius) / cosine
        tilt = math.degrees(dy / radius)
        self.longitude += turn
        self.latitude = _tilt(self.latitude + tilt)
        dt = max(dt, 0.03)
        self._speed_lon = 0.5 * self._speed_lon + 0.5 * turn / dt
        self._speed_lat = 0.5 * self._speed_lat + 0.5 * tilt / dt
        self.country, self._released_at, self.held = None, self._time, True

    def release(self, *, still: bool) -> None:
        """Let go: the globe keeps its momentum, unless it was `still`."""
        if still:
            self.grab()
        self.held = False

    def turn(self, way: int) -> None:
        """A push from the keyboard, added to the one before."""
        speed = self._speed_lon if self.by_hand else 0.0
        self._speed_lon = max(-150.0, min(150.0, speed + 34 * way))
        self._speed_lat = 0.0
        self.country, self._released_at = None, self._time


def _tilt(latitude: float) -> float:
    return max(-55.0, min(75.0, latitude))


def _nearness(one: Vector, other: Vector) -> float:
    """1 in the same place, nearly nothing a quarter of the globe away."""
    return max(0.0, _dot(one, other)) ** 3


def _angle(one: Vector, other: Vector) -> float:
    return math.acos(max(-1.0, min(1.0, _dot(one, other))))


def _dot(one: Vector, other: Vector) -> float:
    # Written out: each image asks for one per pair of active countries.
    return one[0] * other[0] + one[1] * other[1] + one[2] * other[2]

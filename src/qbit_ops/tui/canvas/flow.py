"""The countries on screen, brought gently to what was last read."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from qbit_core.features.peers import PeerTraffic
from qbit_ops.tui.canvas.colours import eased
from qbit_ops.tui.canvas.globe import Glow

#: Seconds a rate takes to settle, and a country to appear or leave.
_SETTLE, _REVEAL = 0.6, 0.9
#: Seconds between two countries appearing together.
_STAGGER = 0.13
#: The rate that shines at full strength, however quiet the library is.
_FULL_STRENGTH = 256 * 1024
#: What the others keep of their light while one country is chosen.
_ASIDE = 0.42


@dataclass
class CountryFlow:
    """One country as it is shown: `sent` and `received` in bytes per
    second. `reveal` runs from 0 to 1, below 0 while it waits its turn."""

    code: str
    peers: int = 0
    sent: float = 0.0
    received: float = 0.0
    reveal: float = 0.0
    leaving: bool = False

    @property
    def total(self) -> float:
        return self.sent + self.received


class Flow:
    """Every country with a peer, and those that just lost their last."""

    def __init__(self, *, calm: bool = False) -> None:
        self._calm = calm
        self._read: PeerTraffic | None = None
        self._targets: dict[str, tuple[float, float]] = {}
        self.countries: dict[str, CountryFlow] = {}
        self.moving = self.appearing = False

    def advance(self, dt: float, read: PeerTraffic | None) -> None:
        if read is not self._read:
            self._read = read
            self._aim(read or PeerTraffic())
        if self._calm:
            dt = 60.0
        gain = 1 - math.exp(-dt / _SETTLE)
        self.moving = self.appearing = False
        for flow in list(self.countries.values()):
            sent, received = self._targets.get(flow.code, (0.0, 0.0))
            flow.sent = self._towards(flow.sent, sent, gain)
            flow.received = self._towards(flow.received, received, gain)
            self._reveal(flow, dt)

    def _aim(self, read: PeerTraffic) -> None:
        self._targets = {
            country.code: (country.upload_rate, country.download_rate)
            for country in read.countries
        }
        waiting = 0
        for country in read.countries:
            flow = self.countries.get(country.code)
            if flow is None:
                late = -waiting * _STAGGER / _REVEAL
                flow = CountryFlow(country.code, reveal=late)
                self.countries[country.code] = flow
                waiting += 1
            flow.peers, flow.leaving = country.peers, False
        for code, flow in self.countries.items():
            flow.leaving = code not in self._targets

    def _towards(self, value: float, target: float, gain: float) -> float:
        gap = target - value
        if abs(gap) <= max(512.0, 0.02 * target):
            return float(target)
        self.moving = True
        return value + gap * gain

    def _reveal(self, flow: CountryFlow, dt: float) -> None:
        if flow.leaving:
            flow.reveal = min(1.0, flow.reveal) - dt / _REVEAL
            if flow.reveal <= 0:
                del self.countries[flow.code]
        elif flow.reveal < 1:
            flow.reveal = min(1.0, flow.reveal + dt / _REVEAL)
        else:
            return
        self.moving = self.appearing = True

    def traffic(self) -> dict[str, tuple[float, int]]:
        """What the camera follows: the rate and the peers of each."""
        return {
            code: (flow.total, flow.peers)
            for code, flow in self.countries.items()
            if not flow.leaving
        }

    def glows(self, chosen: str | None = None) -> Mapping[str, Glow]:
        top = max(
            _FULL_STRENGTH,
            max((flow.total for flow in self.countries.values()), default=0),
        )
        glows = {}
        for code, flow in self.countries.items():
            reveal = round(20 * eased(flow.reveal)) / 20
            if chosen is not None and code != chosen:
                reveal *= _ASIDE
            glows[code] = Glow(
                reveal=reveal,
                traffic=_stepped(strength(flow.total, top), 24),
                share=_stepped(flow.sent / max(flow.total, 1.0), 10),
                sending=_stepped(strength(flow.sent, top), 24),
                receiving=_stepped(strength(flow.received, top), 24),
            )
        return glows


def _stepped(value: float, steps: int) -> float:
    """Too small a change to be seen is no change: nothing is drawn."""
    return round(value * steps) / steps


def strength(rate: float, top: float) -> float:
    """How bright a rate shines next to the highest one. A square root:
    the small ones stay visible."""
    if rate < 1:
        return 0.0
    return min(1.0, 0.10 + 0.90 * math.sqrt(rate / top))

"""Behind the connection sheet of an install that has none: the globe at
rest and the name."""

from __future__ import annotations

from qbit_ops import __version__
from qbit_ops.tui.canvas import narrow
from qbit_ops.tui.canvas.atlas import load_atlas
from qbit_ops.tui.canvas.camera import Camera
from qbit_ops.tui.canvas.chrome import Zone
from qbit_ops.tui.canvas.colours import eased
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.globe import TILT, TURN, Glow, Sphere
from qbit_ops.tui.canvas.stage import DRIFTING, MOVING, STILL, Page, Stage
from qbit_ops.tui.canvas.strokes import draw_name

_FADE = 0.6
#: Lit one after the other on this screen only, without a colour: no traffic
#: is known yet.
_COUNTRIES = "FR NL DE US CA SE GB ES BE CH PL BR JP AU MA".split()
_LIGHTS_AT, _APART, _LIGHTING = 1.9, 0.13, 0.9
_ARRIVED = _LIGHTS_AT + _APART * (len(_COUNTRIES) - 1) + _LIGHTING


class WelcomePage(Page):
    title = "Welcome"

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        self._camera = Camera(load_atlas(), calm=stage.calm)
        self._sphere: Sphere | None = None
        self._size = (0, 0)
        self._age = 0.0

    def advance(self, dt: float) -> None:
        self._age += dt
        self._camera.advance(dt, {})

    def pace(self) -> float:
        if self._camera.calm:
            return STILL
        if self._age < _ARRIVED:
            return MOVING
        drift = self._camera.seconds_to_next(TILT, TURN)
        return max(DRIFTING, min(STILL, drift))

    def draw(self, frame: Frame) -> list[Zone]:
        if self._size != (frame.width, frame.height):
            self._size = (frame.width, frame.height)
            inside = 2 * (frame.height - 4)
            radius = min(frame.width * 0.5, inside - 6.5, 112)
            centre = (frame.width, inside + 8)
            if narrow.small(frame.width, frame.height):
                globe = narrow.overview_globe(frame.width, frame.height)
                radius, centre = globe.radius, (globe.centre_x, globe.centre_y)
            self._sphere = Sphere(radius, *centre, load_atlas())
        assert self._sphere is not None
        age = 60.0 if self.stage.calm else self._age
        glows = {
            code: Glow(
                reveal=eased((age - _LIGHTS_AT - _APART * turn) / _LIGHTING),
                traffic=0.0,
            )
            for turn, code in enumerate(_COUNTRIES)
        }
        self._sphere.draw(
            frame,
            self._camera.latitude,
            self._camera.longitude,
            glows,
            daylight=round(12 * eased((age - 0.1) / 1.6)) / 12,
        )
        draw_name(frame, 2, 3, age)
        version = __version__
        frame.write_right(30, 6, version, frame.palette.faint)
        frame.appear(30 - len(version), 6, len(version), 1, (age - 1.2) / _FADE)
        return []

"""Behind the connection sheet of an install that has none: the globe at
rest and the name."""

from __future__ import annotations

from qbit_ops import __version__
from qbit_ops.tui.canvas.atlas import load_atlas
from qbit_ops.tui.canvas.camera import Camera
from qbit_ops.tui.canvas.chrome import Zone
from qbit_ops.tui.canvas.colours import eased
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.globe import STEP, Sphere
from qbit_ops.tui.canvas.stage import DRIFTING, MOVING, STILL, Page, Stage
from qbit_ops.tui.canvas.strokes import draw_name

_FADE = 0.6
_ARRIVED = 2.0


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
        return max(DRIFTING, min(STILL, self._camera.seconds_to_next(STEP)))

    def draw(self, frame: Frame) -> list[Zone]:
        if self._size != (frame.width, frame.height):
            self._size = (frame.width, frame.height)
            inside = 2 * (frame.height - 4)
            radius = min(frame.width * 0.5, inside - 6.5, 112)
            self._sphere = Sphere(radius, frame.width, inside + 8, load_atlas())
        assert self._sphere is not None
        age = 60.0 if self.stage.calm else self._age
        self._sphere.draw(
            frame,
            self._camera.latitude,
            self._camera.longitude,
            {},
            daylight=round(12 * eased((age - 0.1) / 1.6)) / 12,
        )
        draw_name(frame, 2, 3, age)
        version = __version__
        frame.write_right(30, 6, version, frame.palette.faint)
        frame.appear(30 - len(version), 6, len(version), 1, (age - 1.2) / _FADE)
        return []

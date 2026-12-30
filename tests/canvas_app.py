"""Driving the canvas application in a test."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from textual.pilot import Pilot

from qbit_ops.tui.canvas.app import CanvasApp
from tests.canvas_library import HOST

SIZE = (120, 36)

#: Wide: a loaded machine is slow, and a test that passes waits for none of it.
_PATIENCE = 30.0


def app_on(client: Any, **fields: Any) -> CanvasApp:
    settings = {"refresh_interval": 60.0, "host": HOST, **fields}
    return CanvasApp(client_factory=lambda: client, **settings)


def screen_of(app: CanvasApp) -> str:
    return "\n".join(
        app.canvas.render_line(row).text for row in range(app.size.height)
    )


async def until(pilot: Pilot[None], reached: Callable[[], bool]) -> None:
    deadline = time.monotonic() + _PATIENCE
    while time.monotonic() < deadline:
        if reached():
            return
        await pilot.pause(0.02)
    raise AssertionError("never reached")


async def settled(pilot: Pilot[None], app: CanvasApp) -> None:
    """Every read the last keys started has come back and been applied."""
    await pilot.pause()
    await until(pilot, lambda: all(each.is_finished for each in app.workers))
    await pilot.pause()

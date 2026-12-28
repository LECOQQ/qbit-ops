"""Run the canvas headless against a read that never answers, then quit.

Run as a process of its own by the tests: it prints `quit` as it asks to
leave, and the parent times what remains until the process is gone.
"""

from __future__ import annotations

import sys
import threading
import time

from textual.pilot import Pilot

from qbit_ops.tui.canvas.app import CanvasApp
from tests.canvas_library import HOST, library_client

#: Longer than any test waits for the process.
NEVER = 60.0


def main(blocked: str) -> None:
    client = library_client()
    entered = threading.Event()

    def never(*args: object, **kwargs: object) -> None:
        entered.set()
        time.sleep(NEVER)

    setattr(client, blocked, never)
    app = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=0.05
    )

    async def quit_once_blocked(pilot: Pilot[None]) -> None:
        while not entered.is_set():
            await pilot.pause(0.02)
        # The application captures `print` while it runs.
        assert sys.__stdout__ is not None
        sys.__stdout__.write("quit\n")
        sys.__stdout__.flush()
        await pilot.press("q")

    app.run(headless=True, size=(120, 36), auto_pilot=quit_once_blocked)


if __name__ == "__main__":
    main(sys.argv[1])

"""Run the canvas headless against a read that never answers, then quit.

Run as a process of its own by the tests: it prints `quit` as it asks to
leave, and the parent times what remains until the process is gone.

The argument names what never answers: a method of the client, the judging
of a delete (it reads file lists), or one of `LOCAL`, the reads and writes of
this machine.
"""

from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

from textual.pilot import Pilot

import qbit_ops.tui.canvas.app as canvas_app
import qbit_ops.tui.state as tui_state
from tests.canvas_library import HOST, library_client

#: Longer than any test waits for the process.
NEVER = 60.0

LOCAL = (
    "describe_instances",
    "load_history",
    "read_changes",
    "record",
    "close",
)


def main(blocked: str) -> None:
    # A server recent enough to tell the free space of each path, and old
    # enough to be asked for the trackers of each torrent.
    client = library_client(api_version="2.16.0")
    entered = threading.Event()

    def never(*args: object, **kwargs: object) -> None:
        entered.set()
        time.sleep(NEVER)

    def recorder(**methods: object) -> object:
        stand_in = SimpleNamespace(outcome=None, history=None, **methods)
        return lambda host: stand_in

    if blocked == "describe_instances":
        canvas_app.describe_instances = never
    elif blocked in ("load_history", "read_changes"):
        setattr(tui_state, blocked, never)
    elif blocked == "judge_delete_files":
        tui_state.judge_delete_files_lent = never
    elif blocked == "record":
        tui_state.recorder_for = recorder(observe=never, close=lambda: None)
    elif blocked == "close":
        tui_state.recorder_for = recorder(
            observe=lambda reading: entered.set(), close=never
        )
    else:
        assert hasattr(client, blocked), blocked
        setattr(client, blocked, never)
    app = canvas_app.CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=0.05
    )

    async def quit_once_blocked(pilot: Pilot[object]) -> None:
        if blocked == "judge_delete_files":
            # Only the Space page asks what a delete would free.
            await pilot.press("4")
        while not entered.is_set():
            await pilot.pause(0.02)
        # The application captures `print` while it runs.
        assert sys.__stdout__ is not None
        sys.__stdout__.write("quit\n")
        sys.__stdout__.flush()
        await pilot.press("q")

    app.run(headless=True, size=(120, 36), auto_pilot=quit_once_blocked)
    app.close_history()


if __name__ == "__main__":
    main(sys.argv[1])

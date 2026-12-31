"""Run the canvas headless against a read that never answers, then quit.

Run as a process of its own by the tests: it prints the seconds from the
key which quits to the application left, then those of closing the history,
which has a deadline of its own. What the interpreter takes to shut down
depends on the machine, not on the read, and is not counted.

The argument names what never answers: a method of the client, the judging
of a delete (it reads file lists), or one of `LOCAL`, the reads and writes of
this machine. `read_files` is the read of the files on the Space page,
`check_folder` the same read asked by the Find the Files window, left open.
"""

from __future__ import annotations

import sys
import threading
import time
from types import SimpleNamespace

from textual.pilot import Pilot

import qbit_core.features.hardlinks as hardlinks
import qbit_ops.tui.canvas.app as canvas_app
import qbit_ops.tui.state as tui_state
from tests.canvas_library import HOST, library_client, torrent
from tests.support import FakeQbitClient

#: Longer than any test waits for the process.
NEVER = 60.0

LOCAL = (
    "describe_instances",
    "load_history",
    "read_changes",
    "record",
    "close",
    "read_files",
    "check_folder",
)


def _library(blocked: str) -> FakeQbitClient:
    # A server recent enough to tell the free space of each path, and old
    # enough to be asked for the trackers of each torrent.
    fields: dict[str, object] = {"api_version": "2.16.0"}
    if blocked in ("read_files", "check_folder"):
        # A file to look for, which this machine does not hold.
        fields["torrents"] = [
            torrent(
                1,
                save_path="/downloads",
                content_path="/downloads/film.mkv",
                size=1000,
                completed=1000,
            )
        ]
    return library_client(**fields)


def main(blocked: str) -> None:
    client = _library(blocked)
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
    elif blocked == "read_files":
        hardlinks._Walk.__call__ = never  # type: ignore[assignment]
    elif blocked == "record":
        tui_state.recorder_for = recorder(observe=never, close=lambda: None)
    elif blocked == "close":
        tui_state.recorder_for = recorder(
            observe=lambda reading: entered.set(), close=never
        )
    elif blocked != "check_folder":
        # `check_folder` sticks once the page has read and found nothing.
        assert hasattr(client, blocked), blocked
        setattr(client, blocked, never)
    app = canvas_app.CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=0.05
    )

    asked = 0.0

    async def quit_once_blocked(pilot: Pilot[object]) -> None:
        if blocked in ("judge_delete_files", "read_files", "check_folder"):
            # Only the Space page reads files or asks what a delete frees.
            await pilot.press("4")
        if blocked == "check_folder":
            while app.shell.stage.links is None:
                await pilot.pause(0.02)
            hardlinks._Walk.__call__ = never  # type: ignore[assignment]
            # The switches, then the window of the one which is greyed.
            await pilot.press("f", "enter", "slash", "s", "r", "v", "enter")
        while not entered.is_set():
            await pilot.pause(0.02)
        # Some reads stick as the application starts: let the first image and
        # reading be drawn, so that starting is not counted as leaving.
        await pilot.pause(0.5)
        nonlocal asked
        asked = time.monotonic()
        # A window with a field takes `q` for a letter.
        await pilot.press("ctrl+q" if blocked == "check_folder" else "q")

    app.run(headless=True, size=(120, 36), auto_pilot=quit_once_blocked)
    left = time.monotonic()
    app.close_history()
    print(left - asked, time.monotonic() - left, flush=True)


if __name__ == "__main__":
    main(sys.argv[1])

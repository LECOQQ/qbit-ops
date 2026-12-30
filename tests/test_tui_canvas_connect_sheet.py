"""What the connection sheet says of the files it was filled from."""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest
from textual.pilot import Pilot

from qbit_ops.config import (
    APP_ENV_FILE_VARIABLE,
    WithheldCredentialsError,
    load_qbit_config,
)
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.canvas.window import wrapped
from qbit_ops.tui.canvas.windows.connection import ConnectWindow
from tests.canvas_library import HOST, library_client, screen
from tests.test_tui_canvas_instances import (
    SIZE,
    _type,
    _until,
    _welcome,
    target,
)

pytestmark = pytest.mark.tui

__all__ = ["target"]

_FILE = "qbit.env"
_LINES = (
    "QBIT_HOST=http://file.invalid:8080\n"
    "QBIT_USER=file-user\n"
    "QBIT_PASSWORD=UNMISTAKABLE-pass\n"
)
_SIZES = [(80, 24), SIZE]


def _left_out(monkeypatch: pytest.MonkeyPatch) -> str:
    """The exported host contradicts the file; what a command then says."""
    # A short relative name, for the message to fit whatever the tree.
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, _FILE)
    Path(_FILE).write_text(_LINES)
    monkeypatch.setenv("QBIT_HOST", "http://shell.invalid:8080")
    with pytest.raises(WithheldCredentialsError) as said:
        load_qbit_config(apply_settings=False)
    return str(said.value)


def _assert_says(shown: str, message: str) -> None:
    for row in wrapped(message, ConnectWindow.note_width):
        assert row in shown
    for value in ("file.invalid", "shell.invalid", "file-user", "UNMISTAKABLE"):
        assert value not in shown


async def _opened(app: CanvasApp, pilot: Pilot[None]) -> ConnectWindow:
    """The sheet of the instance on screen."""
    await _until(pilot, lambda: app.instances.value is not None)
    await pilot.press("o", "e")
    await _until(
        pilot, lambda: isinstance(app.shell.stage.window, ConnectWindow)
    )
    window = app.shell.stage.window
    assert isinstance(window, ConnectWindow)
    return window


def _app() -> CanvasApp:
    return CanvasApp(
        client_factory=library_client, host=HOST, refresh_interval=60.0
    )


@pytest.mark.parametrize("size", _SIZES)
def test_a_first_run_says_why_the_credentials_of_a_file_are_left_out(
    target: Path, monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    message = _left_out(monkeypatch)

    shell, _said = _welcome()

    _assert_says(screen(shell, *size), message)
    _type(shell, "h")
    assert "QBIT_PASSWORD" not in screen(shell, *size)


@pytest.mark.skipif(sys.platform == "win32", reason="needs a named pipe")
def test_a_first_run_does_not_read_a_pipe_again(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The launch has read it: nothing will write to it a second time.
    os.mkfifo(_FILE)
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, _FILE)

    built = threading.Thread(target=_welcome, daemon=True)
    built.start()
    built.join(10)
    waiting = built.is_alive()
    if waiting:  # release the read before the test ends
        os.close(os.open(_FILE, os.O_WRONLY | os.O_NONBLOCK))
        built.join(10)

    assert not waiting


async def test_an_edit_says_why_the_credentials_of_a_file_are_left_out(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    message = _left_out(monkeypatch)

    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        await _opened(app, pilot)

        for size in _SIZES:
            _assert_says(screen(app.shell, *size), message)

"""What the connection sheet says of the files it was filled from."""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from typing import NoReturn

import pytest
from textual import events
from textual.pilot import Pilot

from qbit_core.errors import InvalidInputError, QbitConnectionError
from qbit_ops import connecting
from qbit_ops.config import APP_ENV_FILE_VARIABLE, load_qbit_config
from qbit_ops.connecting import Current, current_connection
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.canvas.window import wrapped
from qbit_ops.tui.canvas.windows.connection import ConnectWindow
from qbit_ops.tui.formatting import visible
from tests.canvas_library import HOST, library_client, screen
from tests.test_qbit_client import _FakeQbit
from tests.test_tui_canvas_instances import (
    SIZE,
    _sheet,
    _type,
    _until,
    _welcome,
    server,
    target,
)

pytestmark = pytest.mark.tui

__all__ = ["server", "target"]

_FILE = "qbit.env"
_LINES = (
    "QBIT_HOST=http://file.invalid:8080\n"
    "QBIT_USER=file-user\n"
    "QBIT_PASSWORD=UNMISTAKABLE-pass\n"
)
_SIZES = [(80, 24), SIZE]
_LEFT_OUT = (
    "This shell sets QBIT_HOST for another instance than your settings "
    "file, so its user and password are not used. Unset QBIT_HOST to go "
    "back to the file."
)


def _left_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """The exported host contradicts the file."""
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, _FILE)
    Path(_FILE).write_text(_LINES)
    monkeypatch.setenv("QBIT_HOST", "http://shell.invalid:8080")


def _assert_says(shown: str, note: str) -> None:
    rows = wrapped(note, ConnectWindow.note_width)
    assert len(rows) <= 4
    for row in rows:
        assert row in shown
    for value in ("file.invalid", "shell.invalid", "file-user", "UNMISTAKABLE"):
        assert value not in shown


@pytest.mark.parametrize(
    ("lines", "name", "variable", "secret"),
    [
        (
            "QBIT_HOST=http://file.invalid:8080\n"
            "QBIT_API_KEY=UNMISTAKABLE-key\n",
            "default",
            "QBIT_HOST",
            "API key is",
        ),
        (
            "QBIT_INSTANCES=nas\n"
            "QBIT_NAS_HOST=http://file.invalid:8080\n"
            "QBIT_NAS_USER=file-user\n"
            "QBIT_NAS_PASSWORD=UNMISTAKABLE-pass\n",
            "nas",
            "QBIT_NAS_HOST",
            "user and password are",
        ),
    ],
    ids=["api-key", "named"],
)
def test_the_note_names_the_variable_and_the_secret_left_out(
    target: Path,
    monkeypatch: pytest.MonkeyPatch,
    lines: str,
    name: str,
    variable: str,
    secret: str,
) -> None:
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, _FILE)
    Path(_FILE).write_text(lines)
    monkeypatch.setenv(variable, "http://shell.invalid:8080")

    note = current_connection(name).note

    assert variable in note
    assert f"its {secret} not used" in note
    assert "UNMISTAKABLE" not in note and ".invalid" not in note


async def _opened(app: CanvasApp, pilot: Pilot[None]) -> ConnectWindow:
    """The sheet of the instance on screen."""
    # A file that cannot be read gives a failure and no list.
    await _until(
        pilot,
        lambda: app.instances.value is not None
        or app.instances.failure is not None,
    )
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


_FOLDER_NOTE = "This host comes from the .env in the current folder."
_SHELL = {
    "QBIT_HOST": "http://file.invalid:8080",
    "QBIT_USER": "shell-user",
    "QBIT_PASSWORD": "UNMISTAKABLE-shell",
}


@pytest.mark.parametrize(
    ("files", "exported", "noted"),
    [
        (["folder"], {}, True),
        (["user"], {}, False),
        ([], _SHELL, False),
        (["other"], {APP_ENV_FILE_VARIABLE: "other"}, False),
        (["folder"], {APP_ENV_FILE_VARIABLE: ".env"}, True),
    ],
    ids=["folder", "user", "shell", "chosen", "chosen-folder"],
)
async def test_an_edit_says_when_the_address_comes_from_the_current_folder(
    target: Path,
    monkeypatch: pytest.MonkeyPatch,
    files: list[str],
    exported: dict[str, str],
    noted: bool,
) -> None:
    paths = {"folder": Path(".env"), "user": target, "other": Path("other")}
    for name in files:
        paths[name].parent.mkdir(parents=True, exist_ok=True)
        paths[name].write_text(_LINES)
    for variable, value in exported.items():
        monkeypatch.setenv(variable, value)
    # As the launch does: the values of the files are then the process's.
    load_qbit_config()

    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        sheet = await _opened(app, pilot)

        assert sheet.address.value == "http://file.invalid:8080"
        for size in _SIZES:
            assert (_FOLDER_NOTE in screen(app.shell, *size)) is noted
        # Of another address it would be false.
        await pilot.press("1")
        assert _FOLDER_NOTE not in screen(app.shell, *SIZE)


@pytest.mark.parametrize("size", _SIZES)
def test_a_first_run_says_why_the_credentials_of_a_file_are_left_out(
    target: Path, monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    _left_out(monkeypatch)

    shell, _said = _welcome()

    _assert_says(screen(shell, *size), _LEFT_OUT)
    _type(shell, "h")
    assert "QBIT_HOST" not in screen(shell, *size)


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


@pytest.mark.skipif(sys.platform == "win32", reason="needs a named pipe")
def test_an_edit_reads_a_pipe_once(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.mkfifo(_FILE)
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, _FILE)
    writer = threading.Thread(
        target=Path(_FILE).write_text, args=(_LINES,), daemon=True
    )
    writer.start()
    said: list[Current] = []

    read = threading.Thread(
        target=lambda: said.append(current_connection("default")), daemon=True
    )
    read.start()
    read.join(10)
    waiting = read.is_alive()
    if waiting:  # release the read before the test ends
        os.close(os.open(_FILE, os.O_WRONLY | os.O_NONBLOCK))
        read.join(10)

    assert not waiting
    assert [each.address for each in said] == ["http://file.invalid:8080"]


async def test_an_edit_says_why_the_credentials_of_a_file_are_left_out(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _left_out(monkeypatch)

    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        await _opened(app, pilot)

        for size in _SIZES:
            _assert_says(screen(app.shell, *size), _LEFT_OUT)


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX modes")
async def test_an_edit_of_an_unreadable_file_opens_an_empty_sheet(
    target: Path,
) -> None:
    target.parent.mkdir(parents=True)
    target.write_text(_LINES)
    target.chmod(0)
    if os.access(target, os.R_OK):
        pytest.skip("this user reads any file")

    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        sheet = await _opened(app, pilot)

        assert (sheet.address.value, sheet.user.value) == ("", "")


@pytest.mark.skipif(
    sys.platform == "win32", reason="a current folder cannot be removed"
)
async def test_an_edit_opens_when_the_current_folder_is_gone(
    target: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A file chosen by an absolute path is still read then.
    chosen = tmp_path / "chosen.env"
    chosen.write_text(_LINES)
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(chosen))
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()

    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        sheet = await _opened(app, pilot)

        assert sheet.address.value == "http://file.invalid:8080"
        assert sheet.user.value == "file-user"


async def test_an_edit_hides_what_a_saved_address_holds_to_sign_in(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for variable, value in _SHELL.items():
        monkeypatch.setenv(variable, value)
    monkeypatch.setenv(
        "QBIT_HOST", "http://admin:UNMISTAKABLE-address@file.invalid:8080"
    )

    app = _app()
    async with app.run_test(size=SIZE) as pilot:
        sheet = await _opened(app, pilot)

        # The field holds it: an empty one would hide it for nothing.
        assert "UNMISTAKABLE-address" in sheet.address.value
        for size in _SIZES:
            shown = screen(app.shell, *size)
            assert "file.invalid" in shown
            assert "UNMISTAKABLE" not in shown


async def test_the_first_connection_names_the_host_without_its_credentials(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    address = f"http://admin:UNMISTAKABLE-address@127.0.0.1:{server.port}"
    app = CanvasApp(first_run=True, refresh_interval=60.0)

    async with app.run_test(size=SIZE) as pilot:
        app.canvas.post_message(events.Paste(address))
        await pilot.press("down", "down", "down")
        app.canvas.post_message(events.Paste("UNMISTAKABLE-typed"))
        await pilot.press("enter")
        await _until(pilot, lambda: "Connected to " in screen(app.shell, *SIZE))
        shown = screen(app.shell, *SIZE)

        assert "UNMISTAKABLE" not in shown
        assert f"to 127.0.0.1:{server.port}" in shown


# A title change, a bell and a colour: none may reach the terminal.
_REPLY = "ERR\x1b]0;t\x07\x1b[31m"


@pytest.mark.parametrize(
    ("asked", "error"),
    [
        ("check_instance_save", InvalidInputError(_REPLY)),
        ("create_qbit_client", QbitConnectionError(_REPLY)),
    ],
    ids=["nothing sent", "failed try"],
)
def test_the_connection_window_paints_an_error_as_written(
    target: Path,
    monkeypatch: pytest.MonkeyPatch,
    asked: str,
    error: Exception,
) -> None:
    def raising(*args: object, **kwargs: object) -> NoReturn:
        raise error

    monkeypatch.setattr(connecting, asked, raising)
    shell, _ = _sheet()
    _type(shell, "http://file.invalid:8080")
    shell.press_key("down")
    _type(shell, "nas")
    for key in ("down", "down", "down"):
        shell.press_key(key)
    _type(shell, "UNMISTAKABLE-typed")

    shell.press_key("enter")

    assert visible(_REPLY) in screen(shell)
    assert "\x1b" not in screen(shell) and "\x07" not in screen(shell)

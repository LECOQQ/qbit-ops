"""`QBIT_PASSWORD_COMMAND` in the interface: what stops it, what runs it
again, and what a save says it removed."""

from __future__ import annotations

from pathlib import Path

import pytest
from textual import events

from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.state import ConnectionState
from tests.canvas_app import SIZE, screen_of, settled, until
from tests.canvas_library import library_client
from tests.test_password_command import (
    SECRET,
    FakeCommand,
    _assert_gone,
    _sleeper,
    _started,
)
from tests.test_qbit_client import _FakeQbit
from tests.test_tui_canvas_instances import (
    PASSWORD,
    _address,
    _saved_home,
    server,
    target,
)
from tests.test_tui_canvas_signins import _after_ticks, _timed

pytestmark = pytest.mark.tui

__all__ = ["server", "target"]


@pytest.fixture(autouse=True)
def history_elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _saved_command(target: Path, address: str, line: str) -> None:
    """One instance whose password comes from the command `line`."""
    _saved_home(target, address)
    target.write_text(
        target.read_text().replace(
            f"QBIT_HOME_PASSWORD={PASSWORD}",
            f"QBIT_HOME_PASSWORD_COMMAND='{line}'",
        )
    )


async def test_quitting_stops_the_command_waited_for(
    target: Path, server: _FakeQbit, tmp_path: Path
) -> None:
    line, pid = _sleeper(tmp_path / "bin")
    _saved_command(target, _address(server), line)
    app = CanvasApp(refresh_interval=3600.0)

    async with app.run_test(size=SIZE) as pilot:
        await until(pilot, lambda: pid.exists() and pid.read_text() != "")
        number = _started(pid)
        await pilot.press("q")

        _assert_gone(number)


async def test_saving_the_connection_runs_a_failed_command_again(
    target: Path, server: _FakeQbit, tmp_path: Path
) -> None:
    command = FakeCommand(tmp_path / "bin")
    _saved_command(target, _address(server), command.line(code=1))
    app = CanvasApp(refresh_interval=0.05)
    ticks = _timed(app)

    async with app.run_test(size=SIZE) as pilot:
        await until(
            pilot,
            lambda: (
                app.controller.state.connection is ConnectionState.CONFIG_FAILED
            ),
        )
        await until(pilot, lambda: app.instances.value is not None)
        command.line()  # the password manager answers now
        await pilot.press("2", "1", "o", "escape")
        await _after_ticks(pilot, app, ticks)
        await settled(pilot, app)
        assert len(command.runs) == 1
        assert not server.requests

        await pilot.press("o", "e", "enter")
        await until(pilot, lambda: app.shell.stage.window is None)
        # The try of the window signs in, then the session it opens.
        await until(pilot, lambda: _signed_in(server) >= 2)

        assert len(command.runs) == 2


def _signed_in(server: _FakeQbit) -> int:
    """The logins that carried the password the command gives."""
    return sum(SECRET.encode() in body for _, body, _ in server.seen)


async def test_the_first_save_says_the_command_line_it_removed(
    target: Path, server: _FakeQbit, tmp_path: Path
) -> None:
    command = FakeCommand(tmp_path / "bin")
    target.parent.mkdir(parents=True)
    # No address goes with this command: a save for one removes it.
    target.write_text(
        f"QBIT_USER=admin\nQBIT_PASSWORD_COMMAND='{command.line()}'\n"
    )
    target.chmod(0o600)
    app = CanvasApp(
        client_factory=library_client, refresh_interval=3600.0, first_run=True
    )

    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause()
        app.canvas.post_message(events.Paste(_address(server)))
        await pilot.press("down", "down", "down")
        app.canvas.post_message(events.Paste("typed"))
        await pilot.press("enter")
        # The file exists: writing over it is confirmed.
        await until(pilot, lambda: "Replace" in screen_of(app))
        await pilot.press("enter")
        await until(pilot, lambda: app.shell.stage.window is None)
        await pilot.pause()

        assert "QBIT_PASSWORD_COMMAND" not in target.read_text()
        assert "QBIT_PASSWORD_COMMAND" in screen_of(app)
        assert command.runs == []

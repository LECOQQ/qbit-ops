"""How often the interface signs in: a refused login is never sent again, and
a session that ended is owed one more."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi
from textual.pilot import Pilot

from qbit_core.errors import QbitAuthenticationError, QbitBannedError
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.state import ConnectionState
from tests.canvas_app import SIZE, screen_of, settled, until
from tests.canvas_library import HOST, library_client
from tests.support import FakeQbitClient
from tests.test_qbit_client import _FakeQbit
from tests.test_tui_canvas_instances import (
    _address,
    _saved_home,
    server,
    target,
)

pytestmark = pytest.mark.tui

__all__ = ["server", "target"]

_REFUSALS = [
    QbitAuthenticationError("qBittorrent rejected the credentials."),
    QbitBannedError("qBittorrent banned this address."),
]
_TICK = 0.05
# Pages, rows, a selection, the instance window and the help: none of these
# is a reason to sign in.
_KEYS = (
    "2",
    "j",
    "space",
    "enter",
    "escape",
    "3",
    "4",
    "5",
    "1",
    "o",
    "escape",
    "?",
    "escape",
)


class _Server:
    """A client factory standing for one server: it counts the logins,
    refuses them when told to, and ends the sessions already open."""

    def __init__(self, refusal: Exception | None = None) -> None:
        self.logins = 0
        self.reads = 0
        self.refusal = refusal
        #: Sessions of a login up to this one are refused.
        self.ended = 0

    def __call__(self) -> FakeQbitClient:
        self.logins += 1
        if self.refusal is not None:
            raise self.refusal
        client = library_client()
        for name in ("sync_maindata", "transfer_info"):
            read = getattr(client, name)
            setattr(client, name, self._session(read, self.logins))
        return client

    def _session(
        self, read: Callable[..., Any], number: int
    ) -> Callable[..., Any]:
        def answer(*args: Any, **kwargs: Any) -> Any:
            if number <= self.ended:
                raise qbittorrentapi.Forbidden403Error()
            self.reads += 1
            return read(*args, **kwargs)

        return answer


def _timed(app: CanvasApp) -> list[None]:
    """One entry for each run of the refresh timer, from the mount on."""
    ticks: list[None] = []
    refresh = app._refresh_library

    def counted() -> None:
        ticks.append(None)
        refresh()

    app._refresh_library = counted  # type: ignore[method-assign]
    return ticks


def _app(server: _Server, **fields: Any) -> tuple[CanvasApp, list[None]]:
    app = CanvasApp(
        client_factory=server, refresh_interval=_TICK, host=HOST, **fields
    )
    return app, _timed(app)


async def _after_ticks(
    pilot: Pilot[None], app: CanvasApp, ticks: list[None]
) -> None:
    due = len(ticks) + 6
    await until(pilot, lambda: len(ticks) >= due)


def _connection(app: CanvasApp) -> ConnectionState:
    return app.controller.state.connection


async def _connected(
    pilot: Pilot[None], app: CanvasApp, server: _Server
) -> None:
    read = server.reads
    await until(
        pilot,
        lambda: _connection(app) is ConnectionState.CONNECTED
        and server.reads > read,
    )


async def _left_alone(
    pilot: Pilot[None], app: CanvasApp, ticks: list[None]
) -> None:
    """The keys and the timer go on, until everything they started is done."""
    await pilot.press(*_KEYS)
    await _after_ticks(pilot, app, ticks)
    await settled(pilot, app)


@pytest.mark.parametrize("refusal", _REFUSALS, ids=["refused", "banned"])
async def test_a_refused_login_is_sent_once(refusal: Exception) -> None:
    server = _Server(refusal)
    app, ticks = _app(server)

    async with app.run_test(size=SIZE) as pilot:
        await until(
            pilot, lambda: _connection(app) is ConnectionState.AUTH_FAILED
        )
        await _left_alone(pilot, app, ticks)

        assert server.logins == 1
        assert "Login refused" in screen_of(app)


async def _ends_the_session(
    pilot: Pilot[None], app: CanvasApp, server: _Server
) -> None:
    """End the open session, and wait for a library read with the next."""
    server.ended = server.logins
    await until(pilot, lambda: server.logins > server.ended)
    await _connected(pilot, app, server)


async def test_a_session_that_ended_is_signed_in_again_each_time() -> None:
    server = _Server()
    app, ticks = _app(server)

    async with app.run_test(size=SIZE) as pilot:
        await _connected(pilot, app, server)
        await _ends_the_session(pilot, app, server)
        await _ends_the_session(pilot, app, server)
        await _after_ticks(pilot, app, ticks)

        assert server.logins == 3


@pytest.mark.parametrize("refusal", _REFUSALS, ids=["refused", "banned"])
async def test_a_session_ended_and_then_refused_signs_in_once_more(
    refusal: Exception,
) -> None:
    server = _Server()
    app, ticks = _app(server)

    async with app.run_test(size=SIZE) as pilot:
        await _connected(pilot, app, server)
        server.refusal = refusal
        server.ended = server.logins
        await until(pilot, lambda: server.logins == 2)
        await _left_alone(pilot, app, ticks)

        assert server.logins == 2
        assert "Login refused" in screen_of(app)


async def test_a_session_refused_again_after_its_login_is_left_alone() -> None:
    server = _Server()
    app, ticks = _app(server)

    async with app.run_test(size=SIZE) as pilot:
        await _connected(pilot, app, server)
        server.ended = 1000
        await until(pilot, lambda: server.logins == 2)
        await _left_alone(pilot, app, ticks)

        assert server.logins == 2
        assert _connection(app) is ConnectionState.AUTH_FAILED


async def test_a_connection_corrected_after_a_refusal_signs_in_once(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    _saved_home(target, _address(server))
    refused, corrected = _Server(_REFUSALS[0]), _Server()
    app, ticks = _app(refused, connect=lambda name: (corrected, HOST))

    async with app.run_test(size=SIZE) as pilot:
        await until(
            pilot, lambda: _connection(app) is ConnectionState.AUTH_FAILED
        )
        await until(pilot, lambda: app.instances.value is not None)
        await pilot.press("o", "e", "enter")
        await until(pilot, lambda: app.shell.stage.window is None)
        await _connected(pilot, app, corrected)
        await _after_ticks(pilot, app, ticks)

        assert (refused.logins, corrected.logins) == (1, 1)
        assert "Login refused" not in screen_of(app)

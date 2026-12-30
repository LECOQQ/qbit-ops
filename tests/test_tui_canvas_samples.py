"""What the second-by-second rate sample may do: it signs in nowhere, and
is kept with the instance it was read from."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

import pytest
import qbittorrentapi

from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.state import ConnectionState
from tests.canvas_app import SIZE, settled, until
from tests.canvas_library import HOST, library_client
from tests.support import FakeQbitClient
from tests.test_tui_canvas_instances import (
    _app,
    _other_library,
    _ready,
    _switch_to_nas,
    listed,
    target,
)

pytestmark = pytest.mark.tui

__all__ = ["listed", "target"]

_SENT = 987_654


@pytest.fixture(autouse=True)
def samples_on_demand(monkeypatch: pytest.MonkeyPatch) -> None:
    """The timer samples nothing: each test asks for its samples."""
    monkeypatch.setattr("qbit_ops.tui.canvas.app.SAMPLE_SECONDS", 3600.0)


class _Held:
    """A call of a client that waits until it is let go."""

    def __init__(self, client: FakeQbitClient, name: str) -> None:
        self.asked = threading.Event()
        self.let_go = threading.Event()
        self.holding = True
        self._read: Callable[..., Any] = getattr(client, name)
        setattr(client, name, self)

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if self.holding:
            self.asked.set()
            assert self.let_go.wait(30)
        return self._read(*args, **kwargs)


def _sample_under_way(app: CanvasApp) -> bool:
    return app._under_way("rates", app.controller)


async def test_a_sample_asks_nothing_once_the_session_is_dropped() -> None:
    logins: list[FakeQbitClient] = []

    def sign_in() -> FakeQbitClient:
        logins.append(library_client())
        return logins[-1]

    app = CanvasApp(client_factory=sign_in, refresh_interval=3600.0, host=HOST)

    async with app.run_test(size=SIZE) as pilot:
        await until(
            pilot,
            lambda: app.controller.state.connection
            is ConnectionState.CONNECTED,
        )
        await settled(pilot, app)
        read = _Held(logins[0], "sync_maindata")
        app._refresh_library()
        await until(pilot, read.asked.is_set)
        # The sample waits for the session, which drops meanwhile.
        app._sample_rates()
        assert _sample_under_way(app)
        app.controller.apply_refresh_failure(
            qbittorrentapi.APIConnectionError("gone")
        )
        read.holding = False
        read.let_go.set()
        await settled(pilot, app)

        assert len(logins) == 1
        assert app.controller.state.rate_history.measured == 0


async def test_a_sample_of_a_session_never_opened_asks_nothing() -> None:
    attempts: list[None] = []

    def sign_in() -> FakeQbitClient:
        attempts.append(None)
        raise qbittorrentapi.APIConnectionError("no answer")

    app = CanvasApp(client_factory=sign_in, refresh_interval=3600.0, host=HOST)

    async with app.run_test(size=SIZE) as pilot:
        await until(
            pilot,
            lambda: (
                app.controller.state.connection is ConnectionState.RECONNECTING
            ),
        )
        for _ in range(3):
            app._sample_rates()
            await settled(pilot, app)

        assert len(attempts) == 1
        assert app.controller.state.connection is ConnectionState.RECONNECTING


async def test_a_sample_that_lands_late_stays_with_its_own_instance(
    listed: None,
) -> None:
    home = library_client()
    home.download_speed = _SENT
    app = _app(home, _other_library(), refresh_interval=3600.0)

    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await settled(pilot, app)
        former = app.controller
        rates = _Held(home, "transfer_info")
        app._sample_rates()
        await until(pilot, rates.asked.is_set)

        await _switch_to_nas(app, pilot)
        await until(
            pilot,
            lambda: app.controller.state.connection
            is ConnectionState.CONNECTED,
        )
        app._sample_rates()
        rates.let_go.set()
        await settled(pilot, app)

        assert _SENT in former.state.rate_history.downloads
        assert _SENT not in app.controller.state.rate_history.downloads

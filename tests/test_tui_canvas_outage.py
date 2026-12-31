"""What the canvas keeps, says and reads when the instance stops answering."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from qbit_core.qbit.client import QbitAuthenticationError
from qbit_ops.app_services import create_qbit_client
from qbit_ops.config import ConfigError
from qbit_ops.tui.canvas import app as canvas_app
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.state import ConnectionState, TuiController
from tests.canvas_app import SIZE, app_on, screen_of, settled, until
from tests.canvas_library import HOST, library_client, screen, shell_on, wait
from tests.fake_web_api import BODY_MARKER, FakeWebApi, fake_web_api
from tests.support import make_config

pytestmark = pytest.mark.tui

_EVERY = 0.05


@pytest.fixture
def web() -> Iterator[FakeWebApi]:
    with fake_web_api() as served:
        yield served


def _app_of(web: FakeWebApi) -> CanvasApp:
    return CanvasApp(
        client_factory=lambda: create_qbit_client(make_config(host=web.host)),
        host=web.host,
        refresh_interval=_EVERY,
    )


def _state(app: CanvasApp) -> ConnectionState:
    return app.controller.state.connection


def _lit(app: CanvasApp) -> bool:
    """The first line says the instance is gone."""
    return "×" in app.canvas.render_line(0).text


@pytest.mark.parametrize("path", ["transfer/info", "sync/maindata"])
async def test_a_page_in_place_of_a_listing_keeps_the_rows_then_recovers(
    web: FakeWebApi, path: str
) -> None:
    app = _app_of(web)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        await until(pilot, lambda: "Fake Torrent" in screen_of(app))

        web.broken = {path}
        await until(pilot, lambda: _state(app) is ConnectionState.RECONNECTING)
        await until(pilot, lambda: _lit(app))
        assert "Fake Torrent" in screen_of(app)
        assert BODY_MARKER not in screen_of(app)

        web.broken = set()
        await until(pilot, lambda: _state(app) is ConnectionState.CONNECTED)
        await until(pilot, lambda: not _lit(app))


async def test_a_page_on_every_path_after_a_reading_recovers_by_itself(
    web: FakeWebApi,
) -> None:
    app = _app_of(web)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        await until(pilot, lambda: "Fake Torrent" in screen_of(app))

        web.down = True
        await until(pilot, lambda: _state(app) is ConnectionState.RECONNECTING)
        # The login is answered with the page too, and is asked again.
        logins = web.asked.count("auth/login")
        await until(pilot, lambda: web.asked.count("auth/login") > logins + 1)
        assert _state(app) is ConnectionState.RECONNECTING
        assert app.shell.stage.window is None
        assert "Fake Torrent" in screen_of(app)
        assert BODY_MARKER not in screen_of(app)

        web.down = False
        await until(pilot, lambda: _state(app) is ConnectionState.CONNECTED)


async def test_a_page_on_every_path_at_the_first_launch_recovers_by_itself(
    web: FakeWebApi,
) -> None:
    web.down = True
    app = _app_of(web)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        await until(pilot, lambda: web.asked.count("auth/login") > 1)
        await until(pilot, lambda: _lit(app))
        assert _state(app) is ConnectionState.RECONNECTING
        assert app.shell.stage.window is None
        assert BODY_MARKER not in screen_of(app)

        web.down = False
        await until(pilot, lambda: "Fake Torrent" in screen_of(app))
        assert _state(app) is ConnectionState.CONNECTED


async def test_a_version_written_another_way_leaves_the_library_on_screen(
    web: FakeWebApi,
) -> None:
    web.answers["app/version"] = "v5.0.0 (git)"
    web.answers["app/webapiVersion"] = "Ok."
    app = _app_of(web)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        await until(pilot, lambda: "Fake Torrent" in screen_of(app))
        assert _state(app) is ConnectionState.CONNECTED
        status = app.controller.state.status
        assert status is not None
        assert status.qbittorrent_version is None
        assert status.api_version is None


async def test_a_page_in_place_of_the_trackers_does_not_halt_the_tui(
    web: FakeWebApi,
) -> None:
    web.broken = {"torrents/trackers"}
    app = _app_of(web)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        await until(pilot, lambda: "Fake Torrent" in screen_of(app))
        await pilot.press("enter")
        await until(pilot, lambda: "Could not be read" in screen_of(app))

        read = web.asked.count("sync/maindata")
        await until(pilot, lambda: web.asked.count("sync/maindata") > read + 1)
        assert _state(app) is ConnectionState.CONNECTED
        assert BODY_MARKER not in screen_of(app)


async def test_an_internal_error_ends_every_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(canvas_app, "SAMPLE_SECONDS", _EVERY)
    client = library_client()
    app = app_on(client, refresh_interval=_EVERY)
    ticks = {"_refresh_library": 0, "_sample_rates": 0}

    def counted(name: str) -> Callable[[], None]:
        real = getattr(app, name)

        def tick() -> None:
            ticks[name] += 1
            real()

        return tick

    # Before the timers are made: they keep what they were given.
    for name in ticks:
        monkeypatch.setattr(app, name, counted(name))
    applied = app.controller.apply_refresh_success
    readings: list[object] = []

    def defect_on_the_second(result: Any) -> None:
        readings.append(result)
        if len(readings) > 1:
            raise TypeError("'str' object has no attribute 'keys'")
        applied(result)

    monkeypatch.setattr(
        app.controller, "apply_refresh_success", defect_on_the_second
    )
    async with app.run_test(size=SIZE) as pilot:
        await until(pilot, lambda: _state(app) is ConnectionState.HALTED)
        await settled(pilot, app)
        asked = len(client.calls)

        after = dict(ticks)
        await until(
            pilot,
            lambda: all(ticks[name] > after[name] + 3 for name in ticks),
        )
        await pilot.press("r", "3", "r", "4", "r", "5", "r", "1", "r")
        await settled(pilot, app)

    assert len(client.calls) == asked


def _lost(error: Exception) -> Shell:
    def refuse() -> Any:
        raise error

    controller = TuiController(client_factory=refuse, host=HOST)
    shell = Shell(controller)
    controller.refresh()
    wait(shell, 6)
    return shell


def _halted() -> Shell:
    shell = _lost(ConnectionError("refused"))
    controller = shell.stage.controller
    error = controller.state.last_error
    assert error is not None
    controller.mark_halted(error)
    wait(shell, 1)
    return shell


def _ended() -> Shell:
    shell = shell_on(library_client())
    controller = shell.stage.controller
    controller.apply_refresh_failure(QbitAuthenticationError("no"))
    wait(shell, 1)
    return shell


def test_each_way_of_losing_the_instance_says_its_own_words() -> None:
    shells = {
        ConnectionState.RECONNECTING: _lost(ConnectionError("refused")),
        ConnectionState.SESSION_ENDED: _ended(),
        ConnectionState.AUTH_FAILED: _lost(QbitAuthenticationError("no")),
        ConnectionState.CONFIG_FAILED: _lost(ConfigError("Missing host")),
        ConnectionState.HALTED: _halted(),
    }
    said = {}
    for state, shell in shells.items():
        assert shell.stage.state.connection is state
        line = screen(shell).splitlines()[-3]
        assert line.strip().startswith("×")
        # The words of the state come first, the reason after two blanks.
        said[state] = line.strip().removeprefix("×").strip().split("  ")[0]

    assert all(said.values())
    assert len(set(said.values())) == len(shells)
    # Nothing to check yet: one login more decides.
    ended = screen(shells[ConnectionState.SESSION_ENDED])
    assert "Signing in again" in ended and "QBIT_" not in ended
    assert set(shells) == set(ConnectionState) - {
        ConnectionState.CONNECTED,
        ConnectionState.CONNECTING,
    }


@pytest.mark.parametrize("opening", ["slash", "question_mark"])
async def test_a_reading_that_hangs_holds_no_key(opening: str) -> None:
    client = library_client()
    held, answer, returned = (threading.Event() for _ in range(3))
    maindata = client.sync_maindata
    hang = [False]

    def slow(rid: str | int = 0) -> dict[str, Any]:
        if hang[0]:
            held.set()
            answer.wait(10)
            returned.set()
        return maindata(rid)

    client.sync_maindata = slow  # type: ignore[method-assign]
    app = app_on(client, refresh_interval=_EVERY)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        await until(pilot, lambda: "example-1.iso" in screen_of(app))
        hang[0] = True
        await until(pilot, held.is_set)
        before = screen_of(app)

        await pilot.press(opening)
        if opening == "slash":
            await pilot.press(*"example-3")
            await until(pilot, lambda: "example-1.iso" not in screen_of(app))
        else:
            await until(pilot, lambda: app.shell.stage.window is not None)
            await until(pilot, lambda: screen_of(app) != before)

        # The keys were answered while the read was still under way.
        assert not returned.is_set()
        answer.set()

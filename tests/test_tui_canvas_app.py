from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from textual.pilot import Pilot

from qbit_ops.tui.canvas.app import CanvasApp
from tests.canvas_library import HOST, library_client, torrent
from tests.support import FakeQbitClient

pytestmark = pytest.mark.tui

SIZE = (120, 36)


def _app(client: FakeQbitClient, **fields: Any) -> CanvasApp:
    settings = {"refresh_interval": 60.0, "host": HOST, **fields}
    return CanvasApp(client_factory=lambda: client, **settings)


def _screen(app: CanvasApp) -> str:
    return "\n".join(
        app.canvas.render_line(row).text for row in range(app.size.height)
    )


async def _until(pilot: Pilot[None], reached: Callable[[], bool]) -> None:
    for _ in range(200):
        if reached():
            return
        await pilot.pause(0.02)
    raise AssertionError("never reached")


async def test_the_library_shows_and_the_keys_answer() -> None:
    kept: list[str] = []
    app = _app(
        library_client(), keep_theme=lambda name: kept.append(name) is None
    )
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        assert "1 download stalled" in _screen(app)

        await pilot.press("t", "down", "enter")
        assert len(kept) == 1

        await pilot.click(offset=(16, 0))
        await _until(pilot, lambda: app.shell.page.title == "Torrents")

        await pilot.press("q")
    assert app.return_code == 0


async def test_the_image_follows_the_size_of_the_terminal() -> None:
    app = _app(library_client())
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        await pilot.resize_terminal(80, 24)
        await _until(pilot, lambda: "80 x 24" in _screen(app))
        await pilot.resize_terminal(150, 44)
        await _until(pilot, lambda: "United States" in _screen(app))
        assert app.canvas.render_line(0).cell_length == 150


async def test_a_slow_instance_is_never_asked_twice_at_once() -> None:
    client = library_client()
    asked, answer = [], threading.Event()
    maindata = client.sync_maindata

    def slow(rid: str | int = 0) -> dict[str, Any]:
        asked.append(rid)
        answer.wait(5)
        return maindata(rid)

    client.sync_maindata = slow  # type: ignore[method-assign]
    app = _app(client, refresh_interval=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: bool(asked))
        await pilot.pause(0.3)
        during = len(asked)
        waiting = [worker.name for worker in app.workers]
        answer.set()
        await _until(pilot, lambda: "example-1.iso" in _screen(app))
    assert during == 1
    assert waiting == ["refresh"]


async def test_peers_are_read_only_while_they_show() -> None:
    client = library_client()
    app = _app(client, refresh_interval=0.05)

    def peers_read() -> int:
        return sum(name == "sync_torrent_peers" for name, *_ in client.calls)

    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: peers_read() > 1)
        await pilot.press("2")
        await pilot.pause(0.2)
        before, refreshes = peers_read(), client.sync_maindata_calls
        await _until(pilot, lambda: client.sync_maindata_calls > refreshes + 3)
        assert peers_read() == before


async def test_peers_are_read_on_the_way_back_to_the_globe() -> None:
    client = library_client()
    answer, maindata = threading.Event(), client.sync_maindata

    def slow(rid: str | int = 0) -> dict[str, Any]:
        answer.wait(5)
        return maindata(rid)

    client.sync_maindata = slow  # type: ignore[method-assign]
    app = _app(client)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        answer.set()
        await _until(
            pilot, lambda: app.controller.state.instance_stats is not None
        )
        await pilot.pause(0.1)
        await pilot.press("1")
        await _until(pilot, lambda: "United States" in _screen(app))
    assert client.sync_maindata_calls == 1


async def test_quitting_does_not_wait_for_the_peers_of_every_torrent() -> None:
    client = library_client(
        torrents=[torrent(k, upspeed=9, num_leechs=1) for k in range(20)]
    )
    asked, answer = [], threading.Event()

    def slow(*, torrent_hash: str) -> dict[str, Any]:
        asked.append(torrent_hash)
        answer.wait(5)
        return {"peers": {}}

    client.sync_torrent_peers = slow  # type: ignore[method-assign]
    app = _app(client)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: bool(asked))
        await pilot.press("q")
        answer.set()
    await asyncio.sleep(0.3)
    assert len(asked) == 1


async def test_peers_that_cannot_be_read_stop_nothing() -> None:
    client = library_client()
    app = _app(client, refresh_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        client.peers_error = ConnectionError("refused")
        await _until(pilot, lambda: "could not be read" in _screen(app))
        assert "United States" not in _screen(app)
        assert "example-1.iso" in _screen(app)
        assert "×" not in app.canvas.render_line(0).text

        client.peers_error = None
        await _until(pilot, lambda: "United States" in _screen(app))


async def test_turning_the_globe_leaves_the_clipboard_alone() -> None:
    app = _app(library_client())
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        await pilot.mouse_down(offset=(45, 12))
        await pilot.hover(offset=(70, 20))
        await pilot.mouse_up(offset=(70, 20))
        await pilot.press("ctrl+c")
        assert not app.screen.get_selected_text()
        assert app.clipboard == ""


async def test_an_instance_that_does_not_answer_is_said() -> None:
    def refuse() -> FakeQbitClient:
        raise ConnectionError("refused")

    app = CanvasApp(client_factory=refuse, host=HOST, refresh_interval=60)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "×" in app.canvas.render_line(0).text)
        await pilot.press("q")
    assert app.return_code == 0


async def test_a_defect_while_applying_a_reading_is_shown_not_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(library_client())

    def defect(result: object) -> None:
        raise RuntimeError("a defect")

    monkeypatch.setattr(app.controller, "apply_refresh_success", defect)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "a defect" in _screen(app))


async def test_only_reading_calls_reach_the_instance() -> None:
    client = library_client()
    app = _app(client, refresh_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        for key in ("2", "3", "4", "5", "1", "down", "i", "enter", "?"):
            await pilot.press(key)

    assert {name for name, *_ in client.calls} <= {
        "app_version",
        "app_web_api_version",
        "sync_maindata",
        "sync_torrent_peers",
        "torrents_info",
        "transfer_info",
    }


async def test_a_crash_trace_shows_no_local_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def defect(*args: object) -> None:
        held = "local-value"
        raise RuntimeError(f"provoked by {len(held)}")

    app = _app(library_client())
    printed = StringIO()
    render_trace = app._fatal_error

    def fatal_error() -> None:
        render_trace()
        console = Console(file=printed, width=300, color_system=None)
        for renderable in app._exit_renderables:
            console.print(renderable)

    monkeypatch.setattr(app, "_fatal_error", fatal_error)
    with pytest.raises(RuntimeError, match="provoked"):
        async with app.run_test(size=SIZE) as pilot:
            monkeypatch.setattr(app.shell, "press_key", defect)
            await pilot.press("i")

    assert "provoked by 11" in printed.getvalue()
    assert "local-value" not in printed.getvalue().replace(
        'held = "local-value"', ""
    )


def _seconds_to_leave(blocked: str, home: Path) -> float:
    """Quit a canvas whose `blocked` read never answers, in a process of
    its own, and time what it takes to be gone."""
    environment = {
        **os.environ,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_STATE_HOME": str(home / "state"),
    }
    probe = subprocess.Popen(
        [sys.executable, "-m", "tests.canvas_exit_probe", blocked],
        cwd=Path(__file__).parents[1],
        env=environment,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert probe.stdout is not None
        assert probe.stdout.readline() == "quit\n"
        asked = time.monotonic()
        probe.wait(timeout=10)
        return time.monotonic() - asked
    finally:
        probe.kill()


@pytest.mark.parametrize(
    "blocked", ["sync_maindata", "sync_torrent_peers", "transfer_info"]
)
def test_quitting_during_a_read_that_never_answers_takes_no_second(
    blocked: str, tmp_path: Path
) -> None:
    assert _seconds_to_leave(blocked, tmp_path) < 1.0

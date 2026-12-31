"""What typing leaves alone, what follows a change, and what a page says
it has not read or has left out."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from qbit_ops.connecting import Saved, Typed
from qbit_ops.tui.canvas.windows.torrent_menu import ConfirmWindow
from tests.canvas_app import SIZE, app_on, settled, until
from tests.canvas_library import (
    HOST,
    figures,
    library_client,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.test_tui_canvas_actions import _aim, _keys, _page, _sent
from tests.test_tui_canvas_add import Later

pytestmark = pytest.mark.tui

_GIB = 1024**3


@pytest.fixture(autouse=True)
def journal(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))


def test_ctrl_a_and_ctrl_d_typed_in_a_field_leave_the_selection() -> None:
    shell = shell_on(library_client())
    shell.press_key("2")
    _keys(shell, "space")
    chosen = set(_page(shell).selected)
    assert len(chosen) == 1

    for opening in ("/", "f"):
        _keys(shell, opening, "a", "l", "ctrl+a")
        assert _page(shell).selected == chosen
        _keys(shell, "ctrl+d")
        assert _page(shell).selected == chosen
        _keys(shell, "escape")


async def test_one_refresh_follows_a_change_that_was_sent() -> None:
    client = library_client(torrents=[torrent(1, state="downloading")])
    app = app_on(client)
    async with app.run_test(size=SIZE) as pilot:
        await settled(pilot, app)
        await pilot.press("2", "space", "a", "p")
        window = app.shell.stage.window
        assert isinstance(window, ConfirmWindow)
        await until(pilot, lambda: window.change.ready)
        await settled(pilot, app)
        reads = client.sync_maindata_calls

        await pilot.press("enter")
        await until(pilot, lambda: client.sync_maindata_calls > reads)
        await settled(pilot, app)

        assert _sent(client) == [("torrents_pause", [f"{1:040x}"])]
        assert client.sync_maindata_calls == reads + 1


async def test_a_new_pace_or_connection_leaves_one_refresh_timer() -> None:
    client = library_client()
    app = app_on(client, connect=lambda name: (lambda: client, HOST))
    running: set[int] = set()
    start = app.set_interval

    def counted(interval: float, callback: Any = None, **kwargs: Any) -> Any:
        timer = start(interval, callback, **kwargs)
        if callback == app._refresh_library:
            number, stop = len(running), timer.stop
            running.add(number)

            def stopped() -> None:
                running.discard(number)
                stop()

            timer.stop = stopped  # type: ignore[method-assign]
        return timer

    app.set_interval = counted  # type: ignore[method-assign]
    async with app.run_test(size=SIZE) as pilot:
        await settled(pilot, app)
        assert len(running) == 1
        for seconds in (30.0, 45.0):
            app.shell.stage.retime(seconds)
        app.shell.stage.connected(
            Typed(address=HOST), Saved(path=Path("env"), host=HOST), "5.2.0"
        )
        await settled(pilot, app)

        assert len(running) == 1


def test_a_change_confirmed_while_another_request_runs_is_not_sent() -> None:
    client = library_client(torrents=[torrent(1, state="downloading")])
    later = Later()
    shell = shell_on(client, run=later)
    shell.press_key("2")
    _aim(shell, 1)
    _keys(shell, "a", "p")
    later.end()
    wait(shell, 1)
    assert shell.stage.run(lambda: None, lambda *end: None)

    _keys(shell, "enter")

    assert "another request" in screen(shell)
    later.end()
    wait(shell, 1)
    assert _sent(client) == []


def test_a_list_cut_short_counts_exactly_what_it_leaves_out() -> None:
    codes = "FR DE US GB IT ES NL BE CH SE NO DK FI PL PT AT CA BR JP IN AU"
    client = library_client()
    client.peers_by_hash[f"{4:040x}"] = [
        {"country_code": code, "up_speed": 900_000 - number, "dl_speed": 0}
        for number, code in enumerate(codes.split())
    ]
    shell = shell_on(client)

    drawn = screen(shell, 130, 44)

    shown = re.findall(r"(?m)^  [A-Z][A-Za-z ]+?\s+\d+K", drawn)
    more = re.search(r"\+(\d+) more", drawn)
    assert more is not None
    assert len(shown) + int(more.group(1)) == len(codes.split())


def test_a_list_that_fits_says_nothing_is_left_out() -> None:
    client = library_client()
    client.peers_by_hash[f"{4:040x}"] = [
        {"country_code": code, "up_speed": 900_000, "dl_speed": 0}
        for code in ("FR", "DE", "US")
    ]
    shell = shell_on(client)

    assert " more" not in screen(shell, 130, 44)


def test_the_size_of_an_unfinished_torrent_is_not_said_to_be_on_disk() -> None:
    unfinished = torrent(
        1,
        state="downloading",
        size=4 * _GIB,
        progress=0.25,
        amount_left=3 * _GIB,
    )
    shell = shell_on(library_client(torrents=[unfinished]))

    shell.press_key("i")
    wait(shell, 1)

    drawn = screen(shell, 130, 44)
    assert figures(drawn)["Size"] == "4.0 GiB"
    assert "on disk" not in drawn.lower()


def test_statistics_before_the_first_read_do_not_say_empty() -> None:
    shell = shell_on(library_client(), read=False)

    shell.press_key("i")
    wait(shell, 1)

    drawn = screen(shell)
    assert "Nothing read yet" in drawn
    assert "No torrent" not in drawn

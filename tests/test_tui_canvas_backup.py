"""The canvas: alternative limits, backing up and restoring an instance."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest
from qbittorrentapi import APIConnectionError

from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import Instance, run_now
from qbit_ops.tui.canvas.windows.instances import InstancesWindow
from qbit_ops.tui.state import ConnectionState, TuiController
from tests.canvas_library import (
    HOST,
    library_client,
    read_again,
    screen,
    shell_on,
    wait,
)
from tests.support import FakeQbitClient
from tests.test_tui_canvas_instances import (
    SIZE,
    _app,
    _other_library,
    _ready,
    _screen,
    _until,
    listed,
    target,
)

pytestmark = pytest.mark.tui

__all__ = ["listed", "target"]

_LIMITS_CALLS = (
    "transfer_speed_limits_mode",
    "transfer_set_speed_limits_mode",
)


class _Work:
    """A `run` that keeps each work until the test runs it, one at a time
    as the application does."""

    def __init__(self) -> None:
        self.waiting: list[Callable[[], None]] = []

    def __call__(
        self, work: Callable[[], Any], done: Callable[..., None]
    ) -> bool:
        if self.waiting:
            return False

        def run() -> None:
            self.waiting.clear()
            run_now(work, done)

        self.waiting.append(run)
        return True

    def finish(self) -> None:
        self.waiting[0]()


class _Instances:
    """`home` on screen and `attic` beside it, each on its own client."""

    def __init__(self, **shell: Any) -> None:
        self.clients = {"home": library_client(), "attic": library_client()}
        self.controllers = {
            name: TuiController(
                client_factory=lambda client=client: client, host=HOST
            )
            for name, client in self.clients.items()
        }
        self.controllers["attic"].refresh()
        self.current = "home"
        self.shell = Shell(
            self.controllers["home"],
            instances=self.rows,
            member=self.controllers.__getitem__,
            **shell,
        )
        read_again(self.shell)
        wait(self.shell, 6)

    def rows(self) -> list[Instance]:
        return [
            Instance(name, "127.0.0.1:1", each.state, name == self.current)
            for name, each in self.controllers.items()
        ]

    def manage(self, *keys: str) -> None:
        for key in ("o", "o", *keys):
            self.shell.press_key(key)
        assert isinstance(self.shell.stage.window, InstancesWindow)

    def writes(self) -> dict[str, list[bool | None]]:
        return {
            name: client.speed_limits_mode_writes
            for name, client in self.clients.items()
        }


def _limit_calls(client: FakeQbitClient) -> list[str]:
    return [name for name, _, _ in client.calls if name in _LIMITS_CALLS]


def _last(shell: Shell) -> str:
    return screen(shell).split("\n")[-1]


# -- alternative limits -------------------------------------------------------


def test_space_on_a_row_changes_that_instance_and_names_it() -> None:
    both = _Instances()
    both.manage("down")

    both.shell.press_key("space")

    assert both.writes() == {"home": [], "attic": [True]}
    assert "Alternative limits are on for attic" in screen(both.shell)
    # Read before the write, and again after it.
    assert _limit_calls(both.clients["attic"]) == [
        "transfer_speed_limits_mode",
        "transfer_set_speed_limits_mode",
        "transfer_speed_limits_mode",
    ]


def test_what_is_said_is_what_was_read_back() -> None:
    both = _Instances()
    both.manage()
    # The server keeps answering "off", whatever it is asked.
    both.clients["home"].speed_limits_mode_raw = "0"

    both.shell.press_key("space")

    said = screen(both.shell)
    assert "limits are off for home" in said
    assert "limits are on for" not in said


@pytest.mark.parametrize("where", ["overview", "window"])
def test_two_quick_presses_send_one_change(where: str) -> None:
    held = _Work()
    both = _Instances(run=held)
    if where == "window":
        both.manage()

    both.shell.press_key("space")
    both.shell.press_key("space")
    held.finish()
    assert both.writes()["home"] == [True]

    # Before the next reading reaches the screen, still the same wish.
    both.shell.press_key("space")
    held.finish()

    assert both.writes()["home"] == [True]


@pytest.mark.parametrize(
    ("connection", "said"),
    [
        (ConnectionState.CONNECTING, "attic is not answering."),
        (ConnectionState.RECONNECTING, "attic is not answering."),
        (ConnectionState.AUTH_FAILED, "attic: login refused."),
        (ConnectionState.CONFIG_FAILED, "attic: not configured."),
        (ConnectionState.HALTED, "attic: internal error."),
    ],
)
def test_nothing_is_sent_to_an_instance_that_gives_nothing(
    connection: ConnectionState, said: str
) -> None:
    both = _Instances()
    both.controllers["attic"].state.connection = connection
    both.manage("down")
    calls = len(both.clients["attic"].calls)

    both.shell.press_key("space")

    assert len(both.clients["attic"].calls) == calls
    assert f"{said} Nothing was changed." in screen(both.shell)


@pytest.mark.parametrize("way", ["escape", "leaving", "another window"])
def test_nothing_is_sent_once_the_window_is_left(way: str) -> None:
    held, left = _Work(), [False]
    both = _Instances(run=held, leaving=lambda: left[0])
    both.manage("down")
    both.shell.press_key("space")

    if way == "escape":
        both.shell.press_key("escape")
    elif way == "leaving":
        left[0] = True
    else:
        both.shell.press_key("+")
    held.finish()

    assert both.writes() == {"home": [], "attic": []}
    assert _limit_calls(both.clients["attic"]) == []


@pytest.mark.parametrize("way", ["another instance", "leaving"])
def test_nothing_is_sent_from_the_overview_once_it_is_left(way: str) -> None:
    held, left = _Work(), [False]
    both = _Instances(run=held, leaving=lambda: left[0])
    both.shell.press_key("space")

    if way == "leaving":
        left[0] = True
    else:
        both.current = "attic"
    held.finish()

    assert both.writes() == {"home": [], "attic": []}


def test_the_overview_changes_the_instance_on_screen() -> None:
    both = _Instances()

    both.shell.press_key("space")
    said = screen(both.shell)
    read_again(both.shell)
    home = both.controllers["home"]
    rates = home.collect_transfer_rates()
    assert rates is not None
    home.settle_rate_sample(home.open_rate_slot(), rates)
    # Past the notice: what is left is what the page reads.
    wait(both.shell, 7)

    assert both.writes() == {"home": [True], "attic": []}
    assert "Alternative limits are on for home" in said
    after = screen(both.shell)
    assert "Alternative limits are on" in after and "for home" not in after


def test_a_change_that_fails_says_so_and_quotes_no_key() -> None:
    both = _Instances()
    client = both.clients["home"]

    def refused(intended_state: bool | None = None) -> None:
        url = "https://t.example/UNMISTAKABLE-key/announce"
        raise APIConnectionError(f"refused {url}")

    client.transfer_set_speed_limits_mode = refused  # type: ignore[method-assign]

    both.shell.press_key("space")

    said = screen(both.shell)
    assert "Alternative limits for home not confirmed" in said
    assert "UNMISTAKABLE" not in said


def test_space_is_announced_where_it_acts() -> None:
    both = _Instances()
    # The Overview leaves it to its help, as the mockup does.
    assert "space" not in _last(both.shell)
    both.shell.press_key("?")
    said = screen(both.shell)
    assert re.search(r"Alternative Limits +space", said)
    both.shell.press_key("escape")

    both.manage()
    assert "space Alternative Limits" in _last(both.shell)

    # The entry that adds an instance has no limits.
    both.shell.press_key("down")
    both.shell.press_key("down")
    assert "space" not in _last(both.shell)
    both.shell.press_key("space")
    assert both.writes() == {"home": [], "attic": []}


def test_a_lone_shell_has_one_instance_to_change() -> None:
    client = library_client()
    shell = shell_on(client)

    shell.press_key("space")

    assert client.speed_limits_mode_writes == [True]
    assert "Alternative limits are on" in screen(shell)


async def test_the_application_changes_the_instance_of_the_row(
    listed: None,
) -> None:
    home, nas = library_client(), _other_library()
    app = _app(home, nas)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await pilot.press("o", "o")
        await _until(pilot, lambda: "2 torrents" in _screen(app))

        await pilot.press("down", "space")

        await _until(pilot, lambda: "limits are on for nas" in _screen(app))
        assert nas.speed_limits_mode_writes == [True]
        assert home.speed_limits_mode_writes == []

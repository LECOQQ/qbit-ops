"""The category and tag lists offered after a reconnection."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.state import TuiController
from tests.canvas_library import (
    HOST,
    library_client,
    read_again,
    screen,
    wait,
)
from tests.support import FakeQbitClient

pytestmark = pytest.mark.tui

_LISTS = ("torrents_categories", "torrents_tags")


def _instance(age: str) -> FakeQbitClient:
    return library_client(
        categories={f"{age}-shelf": {}}, tags={f"{age}-label"}
    )


def _lose(*_args: Any, **_fields: Any) -> Any:
    raise OSError("connection lost")


def _lists_read(client: FakeQbitClient) -> list[str]:
    return sorted(name for name, _, _ in client.calls if name in _LISTS)


class _Aside:
    """A thread for the tests: the work ends between two images."""

    def __init__(self) -> None:
        self._waits: list[tuple[Callable[[], Any], Callable[..., None]]] = []

    def __call__(
        self, work: Callable[[], Any], done: Callable[..., None]
    ) -> bool:
        if self._waits:
            return False
        self._waits.append((work, done))
        return True

    def pass_time(self, shell: Shell, seconds: float) -> None:
        for _ in range(round(seconds / 0.05)):
            wait(shell, 0.05)
            while self._waits:
                work, done = self._waits.pop()
                try:
                    result = work()
                except Exception as error:
                    done(None, error)
                else:
                    done(result, None)


@pytest.mark.parametrize(
    ("keys", "offered"),
    [
        (("+", "down", "right"), "shelf"),
        (("2", "a", "c"), "shelf"),
        (("2", "a", "t"), "label"),
    ],
    ids=["add", "category", "tags"],
)
def test_a_reconnection_offers_the_lists_of_the_instance_it_reads(
    keys: tuple[str, ...], offered: str
) -> None:
    first, second = _instance("old"), _instance("new")
    in_use = [first]
    controller = TuiController(client_factory=lambda: in_use[0], host=HOST)
    aside = _Aside()
    shell = Shell(controller, run=aside)

    def opened() -> str:
        for key in keys:
            shell.press_key(key)
            aside.pass_time(shell, 0.1)
        aside.pass_time(shell, 3)
        return screen(shell)

    read_again(shell)
    aside.pass_time(shell, 6)
    assert f"old-{offered}" in opened()
    shell.press_key("escape")
    aside.pass_time(shell, 1)

    first.sync_maindata = _lose  # type: ignore[method-assign]
    in_use[0] = second
    controller.refresh()
    read_again(shell)
    aside.pass_time(shell, 6)
    # A cycle reads no list: a window asks for them.
    assert _lists_read(second) == []

    said = opened()
    assert f"new-{offered}" in said
    assert f"old-{offered}" not in said
    # Once for the window, however long it stays.
    assert _lists_read(second) == sorted(_LISTS)

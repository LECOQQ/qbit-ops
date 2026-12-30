"""After an internal error, nothing more is sent from the canvas."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from qbit_core.errors import AppError, ErrorCategory, QbitConnectionError
from qbit_core.features import torrent_import
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.state import TuiController
from tests.canvas_library import HOST, screen, shell_on, wait
from tests.integration._bencode import bencode
from tests.support import FakeQbitClient
from tests.test_tui_canvas_actions import (
    _aim,
    _client,
    _files_client,
    _keys,
    _labelled,
    _opened,
    _typed,
)
from tests.test_tui_canvas_trackers import client_of, shell_with

pytestmark = pytest.mark.tui

_REFUSED = "The TUI stopped after an internal error."
_WRITES = (
    "torrents_pause",
    "torrents_start",
    "torrents_reannounce",
    "torrents_delete",
    "torrents_add",
    "torrents_edit_tracker",
    "torrents_add_trackers",
    "torrents_remove_trackers",
)
_NEW = "https://delta.example/announce"


@pytest.fixture(autouse=True)
def own_journal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _halt(controller: TuiController) -> None:
    controller.mark_halted(
        AppError(
            category=ErrorCategory.INTERNAL,
            code="internal_error",
            message="Restart qbit-ops.",
        )
    )


def _written(client: FakeQbitClient) -> list[str]:
    return [name for name, *_ in client.calls if name in _WRITES]


def _said(shell: Shell) -> str:
    """What the screen says, a line wrapped in a window read as one."""
    lines = screen(shell, 160, 40).splitlines()
    return " ".join(" ".join(line.strip(" │╭╮╰╯") for line in lines).split())


def _paused() -> tuple[Shell, FakeQbitClient]:
    client = _client()
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, 2, 3)
    return shell, client


def _to_pause() -> tuple[Shell, FakeQbitClient, tuple[str, ...]]:
    shell, client = _paused()
    return shell, client, ("a", "p")


def _to_delete() -> tuple[Shell, FakeQbitClient, tuple[str, ...]]:
    client = _files_client()
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, 1)
    return shell, client, ("a", "d", "down")


def _to_change_a_tracker() -> tuple[Shell, FakeQbitClient, tuple[str, ...]]:
    client = client_of()
    shell = shell_with(client)
    screen(shell)
    return shell, client, ("r", _NEW)


def _to_add() -> tuple[Shell, FakeQbitClient, tuple[str, ...]]:
    client = _client()
    shell = shell_on(client)
    return shell, client, (f"magnet:?xt=urn:btih:{'ab' * 20}&dn=Demo",)


def _to_undo() -> tuple[Shell, FakeQbitClient, tuple[str, ...]]:
    shell, client = _paused()
    _keys(shell, "a", "p", "enter")
    for one in client.torrents[1:3]:
        one["state"] = "stoppedUP"
    client.calls.clear()
    return shell, client, ("u",)


def _open(shell: Shell, asked: tuple[str, ...]) -> None:
    """Ask for the preview: a key, or a text to paste."""
    screen(shell)
    for one in asked:
        if len(one) > len("down"):
            shell.paste(one)
            wait(shell, 1)
        else:
            _keys(shell, one)
            wait(shell, 1)


_FAMILIES = {
    "pause": _to_pause,
    "delete": _to_delete,
    "tracker": _to_change_a_tracker,
    "add": _to_add,
    "undo": _to_undo,
}


@pytest.mark.parametrize("family", _FAMILIES)
def test_the_preview_confirmed_is_sent(family: str) -> None:
    shell, client, asked = _FAMILIES[family]()
    _open(shell, asked)
    assert _written(client) == []

    _keys(shell, "enter")

    assert len(_written(client)) == 1


@pytest.mark.parametrize("opened", ["before", "after"])
@pytest.mark.parametrize("family", _FAMILIES)
def test_nothing_is_sent_after_an_internal_error(
    family: str, opened: str
) -> None:
    shell, client, asked = _FAMILIES[family]()
    if opened == "before":
        _open(shell, asked)
        _halt(shell.stage.controller)
    else:
        _halt(shell.stage.controller)
        _open(shell, asked)
    assert shell.stage.window is not None
    client.calls.clear()

    _keys(shell, "enter")

    assert client.calls == []
    assert _REFUSED in _said(shell)


@pytest.mark.parametrize("family", ["pause", "delete", "tracker", "undo"])
def test_an_internal_error_met_while_a_change_is_sent_stops_it(
    family: str,
) -> None:
    """The error comes while the send reads again what it would change."""
    shell, client, asked = _FAMILIES[family]()
    _open(shell, asked)
    client.calls.clear()
    listing = client.torrents_info

    def stopped(*args: Any, **kwargs: Any) -> Any:
        _halt(shell.stage.controller)
        return listing(*args, **kwargs)

    client.torrents_info = stopped  # type: ignore[method-assign]

    _keys(shell, "enter")

    assert _written(client) == []
    assert shell.stage.controller.state.connection.value == "halted"


@pytest.mark.parametrize("met", ["before enter", "while the send reads"])
@pytest.mark.parametrize("key", ["c", "t"])
def test_no_new_category_or_tag_is_sent_once_it_stopped(
    key: str, met: str
) -> None:
    client = _labelled()
    shell = _opened(client, key, 2)
    _typed(shell, "books")
    client.calls.clear()
    if met == "before enter":
        _halt(shell.stage.controller)
    else:
        listing = client.torrents_info

        def stopped(*args: Any, **kwargs: Any) -> Any:
            _halt(shell.stage.controller)
            return listing(*args, **kwargs)

        client.torrents_info = stopped  # type: ignore[method-assign]

    _keys(shell, "enter")

    assert shell.stage.controller.state.connection.value == "halted"
    assert client.created_categories == []
    assert not {name for name, *_ in client.calls} & {
        "torrents_create_category",
        "torrents_set_category",
        "torrents_add_tags",
    }
    assert _REFUSED in _said(shell)


def _controller(client: FakeQbitClient) -> TuiController:
    controller = TuiController(client_factory=lambda: client, host=HOST)
    controller.refresh()
    return controller


#: Every method of the controller that writes to the instance, on a preview
#: it has no time to read.
_SENDS: dict[str, Callable[[TuiController], object]] = {
    "limits": lambda one: one.switch_alternative_limits(True),
    "restore": lambda one: one.apply_restore(Mock()),
    "bulk": lambda one: one.apply_bulk_plan(Mock(action="pause")),
    "actions": lambda one: one.apply_action_plans(Mock(), ()),
    "delete": lambda one: one.apply_delete_plan(Mock(), "files"),
    "add": lambda one: one.apply_add_plan(
        Mock(), category=None, save_path=None, tags=(), stopped=False
    ),
    "import": lambda one: one.apply_import_plan(
        Mock(), category=None, save_path=None, tags=(), stopped=False
    ),
    "tracker": lambda one: one.apply_tracker_plan(Mock(), Mock()),
    "undo": lambda one: one.apply_undo_plan(Mock()),
}


@pytest.mark.parametrize("send", _SENDS)
def test_a_stopped_controller_refuses_before_any_request(send: str) -> None:
    client = _client()
    controller = _controller(client)
    _halt(controller)
    client.calls.clear()

    with pytest.raises(QbitConnectionError, match=_REFUSED):
        _SENDS[send](controller)

    assert client.calls == []


def test_no_further_batch_is_added_after_an_internal_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(torrent_import, "IMPORT_BATCH_SIZE", 1)
    for name in ("one", "two"):
        info = {"length": 3, "name": name, "piece length": 16384, "pieces": ""}
        (tmp_path / f"{name}.torrent").write_bytes(bencode({"info": info}))
    client = _client()
    controller = _controller(client)
    fresh = controller.collect_import_plan(str(tmp_path))
    assert fresh is not None and len(fresh.plan.ready) == 2
    add = client.torrents_add

    def stopped(**kwargs: Any) -> Any:
        _halt(controller)
        return add(**kwargs)

    client.torrents_add = stopped  # type: ignore[method-assign]

    controller.apply_import_plan(
        fresh, category=None, save_path=None, tags=(), stopped=False
    )

    assert _written(client) == ["torrents_add"]

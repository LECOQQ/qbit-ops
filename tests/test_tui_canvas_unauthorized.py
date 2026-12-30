"""What a window says of a request qBittorrent answers 401."""

from __future__ import annotations

import re
from typing import Any

import pytest
import qbittorrentapi

from qbit_core.config import HOST_VARIABLE
from qbit_ops.app_services import classify_recoverable_qbit_failure
from qbit_ops.tui.canvas.shell import Shell
from tests.canvas_library import screen, shell_on, wait
from tests.support import FakeQbitClient
from tests.test_tui_canvas_actions import _aim, _client, _keys

# What a server may quote in the body of its refusal.
_QUOTED = "UNMISTAKABLE-passkey"

# The call each confirmation sends, and the keys from its preview to it.
_SENDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "p": ("torrents_pause", ("enter",)),
    "d": ("torrents_delete", ("down", "down", "enter")),
    "t": ("torrents_add_tags", (*"books", "enter")),
}


def _refusing(
    client: FakeQbitClient, call: str, error: type[Exception]
) -> None:
    def refuse(*_: Any, **__: Any) -> Any:
        raise error(_QUOTED)

    setattr(client, call, refuse)


def _asked(entry: str, when: str, error: type[Exception]) -> Shell:
    """A change whose preview, or whose send, is answered `error`."""
    client = _client()
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, 2)
    if when == "preview":
        _refusing(client, "torrents_info", error)
    _keys(shell, "a", entry)
    if when == "send":
        call, keys = _SENDS[entry]
        _refusing(client, call, error)
        _keys(shell, *keys)
    wait(shell, 1)
    return shell


def _says_whole(drawn: str) -> bool:
    """Whether every word of the refusal is drawn, in its order."""
    failure = classify_recoverable_qbit_failure(
        qbittorrentapi.HTTP401Error(_QUOTED)
    )
    assert failure is not None and HOST_VARIABLE in failure.message
    found = iter(re.findall(r"[\w./]+", drawn))
    return all(
        word in found for word in re.findall(r"[\w./]+", failure.message)
    )


@pytest.mark.parametrize(
    ("entry", "when"),
    [("p", "preview"), ("p", "send"), ("d", "preview"), ("t", "send")],
)
def test_a_401_names_the_host_check_on_a_small_terminal(
    entry: str, when: str
) -> None:
    drawn = screen(_asked(entry, when, qbittorrentapi.HTTP401Error), 80, 24)

    assert _says_whole(drawn), drawn
    assert _QUOTED not in drawn


def test_a_401_to_a_delete_keeps_what_is_not_confirmed_ahead() -> None:
    shell = _asked("d", "send", qbittorrentapi.HTTP401Error)

    small = screen(shell, 80, 24)
    large = screen(shell, 130, 44)

    # The small window has no room for both: what was removed goes first.
    assert "not confirmed" in small
    assert _says_whole(large), large
    assert _QUOTED not in large


@pytest.mark.parametrize(
    ("entry", "when"), [("p", "preview"), ("p", "send"), ("d", "send")]
)
def test_a_403_is_said_by_its_status_without_the_host_check(
    entry: str, when: str
) -> None:
    drawn = screen(
        _asked(entry, when, qbittorrentapi.Forbidden403Error), 80, 24
    )

    assert "403" in drawn
    assert HOST_VARIABLE not in drawn
    assert _QUOTED not in drawn

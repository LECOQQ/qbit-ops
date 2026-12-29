"""Acting on torrents from the canvas."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi

from qbit_ops import changes_store
from qbit_ops.tui.canvas.menu import Menu
from qbit_ops.tui.canvas.pages.torrents import TorrentsPage
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.windows.torrent_menu import ConfirmWindow
from qbit_ops.tui.state import TorrentRequest, TuiController
from tests.canvas_library import (
    HOST,
    library_client,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.support import FakeQbitClient

pytestmark = pytest.mark.tui

_WRITES = ("torrents_pause", "torrents_start", "torrents_reannounce")


@pytest.fixture(autouse=True)
def journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))


def _hash(number: int) -> str:
    return f"{number:040x}"


def _client() -> FakeQbitClient:
    return library_client(
        torrents=[
            torrent(1, state="stoppedUP", added_on=100),
            torrent(2, state="stalledUP", added_on=200),
            torrent(3, state="uploading", added_on=300),
            torrent(4, state="stalledDL", progress=0.4, added_on=400),
        ]
    )


@pytest.fixture
def client() -> FakeQbitClient:
    return _client()


@pytest.fixture
def shell(client: FakeQbitClient) -> Shell:
    shell = shell_on(client)
    shell.press_key("2")
    return shell


class Later:
    """Work away from the image, done when asked."""

    def __init__(self) -> None:
        self.pending: list[tuple[Callable[[], Any], Callable[..., None]]] = []

    def __call__(
        self, work: Callable[[], Any], done: Callable[..., None]
    ) -> bool:
        if self.pending:
            return False
        self.pending.append((work, done))
        return True

    def go(self) -> None:
        work, done = self.pending.pop()
        try:
            result = work()
        except Exception as error:
            done(None, error)
        else:
            done(result, None)


def _sent(client: FakeQbitClient) -> list[tuple[str, list[str]]]:
    return [
        (name, sorted(args[0]))
        for name, args, _ in client.calls
        if name in _WRITES
    ]


def _page(shell: Shell) -> TorrentsPage:
    assert isinstance(shell.page, TorrentsPage)
    return shell.page


def _keys(shell: Shell, *keys: str) -> None:
    for key in keys:
        shell.press_key(key)
        wait(shell, 0.1)


def _aim(shell: Shell, *numbers: int) -> None:
    _page(shell).selected = {_hash(number) for number in numbers}


def _window(shell: Shell) -> ConfirmWindow:
    window = shell.stage.window
    assert isinstance(window, ConfirmWindow)
    return window


def _dim(shell: Shell) -> set[str]:
    menu = shell.stage.window
    assert isinstance(menu, Menu)
    return {e.label for group in menu.groups for e in group if e.off}


@pytest.mark.parametrize(
    ("key", "write", "changed"),
    [
        ("p", "torrents_pause", [2, 3]),
        ("r", "torrents_start", [1]),
        ("n", "torrents_reannounce", [1, 2, 3]),
    ],
)
def test_an_action_is_sent_once_confirmed_and_not_before(
    shell: Shell,
    client: FakeQbitClient,
    key: str,
    write: str,
    changed: list[int],
) -> None:
    _aim(shell, 1, 2, 3)

    _keys(shell, "a", key)
    assert _window(shell).change.ready
    assert _sent(client) == []
    _keys(shell, "enter")

    assert _sent(client) == [(write, [_hash(n) for n in changed])]
    assert shell.stage.window is None
    assert _page(shell).selected == {_hash(1), _hash(2), _hash(3)}
    notice = shell.stage.notice
    assert notice is not None
    assert notice.good


@pytest.mark.parametrize("leave", ["escape", "close"])
def test_leaving_the_question_sends_nothing(
    shell: Shell, client: FakeQbitClient, leave: str
) -> None:
    _keys(shell, "a", "p")

    if leave == "escape":
        _keys(shell, "escape")
    else:
        shell.stage.close()

    assert shell.stage.window is None
    assert _sent(client) == []


@pytest.mark.parametrize("keys", [("a",), ("a", "p"), ("a", "r")])
def test_no_key_but_the_last_confirmation_sends(
    shell: Shell, client: FakeQbitClient, keys: tuple[str, ...]
) -> None:
    _aim(shell, 1, 2)

    _keys(shell, *keys, "space", "y", "q", "a", "p", "down", "tab")

    assert _sent(client) == []


def test_leaving_between_the_confirmation_and_the_send_sends_nothing(
    shell: Shell, client: FakeQbitClient
) -> None:
    _keys(shell, "a", "p")
    shell.stage.run = later = Later()

    _keys(shell, "enter", "escape")
    later.go()

    assert _sent(client) == []
    notice = shell.stage.notice
    assert notice is not None
    assert not notice.good


def test_closing_the_tui_between_confirmation_and_send_sends_nothing(
    shell: Shell, client: FakeQbitClient
) -> None:
    _keys(shell, "a", "p")
    shell.stage.run = later = Later()
    _keys(shell, "enter")

    shell.stage.leaving = lambda: True
    later.go()

    assert _sent(client) == []


@pytest.mark.parametrize("change", ["gone", "stopped", "renamed"])
def test_a_library_changed_since_the_preview_is_shown_again_first(
    shell: Shell, client: FakeQbitClient, change: str
) -> None:
    _aim(shell, 2, 3)
    _keys(shell, "a", "p")
    if change == "gone":
        del client.torrents[2]
    elif change == "stopped":
        client.torrents[2]["state"] = "stoppedUP"
    else:
        client.torrents[2]["name"] = "another.iso"

    _keys(shell, "enter")

    assert _sent(client) == []
    assert _window(shell).change.failure
    _keys(shell, "enter")
    left = [_hash(2), _hash(3)] if change == "renamed" else [_hash(2)]
    assert _sent(client) == [("torrents_pause", left)]


def test_a_torrent_added_since_the_preview_is_not_part_of_it(
    shell: Shell, client: FakeQbitClient
) -> None:
    _aim(shell, 2)
    _keys(shell, "a", "p")
    client.torrents.append(torrent(9, state="uploading"))

    _keys(shell, "enter")

    assert _sent(client) == [("torrents_pause", [_hash(2)])]


def test_nothing_goes_to_a_connection_replaced_since_the_preview(
    shell: Shell, client: FakeQbitClient
) -> None:
    _keys(shell, "a", "p")

    shell.stage.controller.reset_connection(HOST)
    _keys(shell, "enter")

    assert _sent(client) == []
    assert not _window(shell).change.ready
    assert _window(shell).change.failure


def test_nothing_goes_when_the_connection_is_replaced_during_the_send(
    shell: Shell, client: FakeQbitClient
) -> None:
    _keys(shell, "a", "p")
    shell.stage.run = later = Later()
    _keys(shell, "enter")

    shell.stage.controller.reset_connection(HOST)
    later.go()

    assert _sent(client) == []


@pytest.mark.parametrize(
    ("error", "unconfirmed"),
    [
        (qbittorrentapi.APIConnectionError("cut"), True),
        (qbittorrentapi.Forbidden403Error("no"), False),
    ],
)
def test_a_failed_send_says_so_and_is_never_sent_again_by_itself(
    shell: Shell,
    client: FakeQbitClient,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    unconfirmed: bool,
) -> None:
    calls: list[object] = []

    def refuse(torrent_hashes: object) -> None:
        calls.append(torrent_hashes)
        raise error

    monkeypatch.setattr(client, "torrents_pause", refuse)
    _keys(shell, "a", "p", "enter")
    wait(shell, 30)

    window = _window(shell)
    assert len(calls) == 1
    assert ("Not confirmed" in window.change.failure) is unconfirmed
    assert window.change.failure


def test_a_preview_that_cannot_be_read_confirms_nothing(
    shell: Shell, client: FakeQbitClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(**_: object) -> None:
        raise qbittorrentapi.APIConnectionError("down")

    monkeypatch.setattr(client, "torrents_info", refuse)

    _keys(shell, "a", "p", "enter")

    assert _window(shell).change.unread
    assert not _window(shell).change.ready
    assert _sent(client) == []


def test_a_selection_the_view_hides_is_counted_and_acted_on(
    shell: Shell, client: FakeQbitClient
) -> None:
    _aim(shell, 2, 3)
    _keys(shell, "tab", "tab", "tab")  # Stopped: both are hidden

    _keys(shell, "a")
    assert "2 not shown" in screen(shell)
    _keys(shell, "p")
    assert "2 of them not shown" in screen(shell)
    _keys(shell, "enter")

    assert _sent(client) == [("torrents_pause", [_hash(2), _hash(3)])]


def test_without_a_selection_the_torrent_under_the_cursor_is_named(
    shell: Shell, client: FakeQbitClient
) -> None:
    under = _page(shell).aimed()

    _keys(shell, "a", "n")
    name = next(t["name"] for t in client.torrents if t["hash"] == under[0])
    assert name in screen(shell)
    _keys(shell, "enter")

    assert _sent(client) == [("torrents_reannounce", list(under))]


@pytest.mark.parametrize(
    ("numbers", "dim"),
    [
        ((1,), {"Pause", "Reannounce"}),
        ((2,), {"Resume"}),
        ((1, 2), set()),
    ],
)
def test_an_entry_that_would_change_nothing_is_dim(
    shell: Shell, numbers: tuple[int, ...], dim: set[str]
) -> None:
    _aim(shell, *numbers)

    _keys(shell, "a")

    assert _dim(shell) == dim


def test_the_menu_copies_the_hashes(shell: Shell) -> None:
    copied: list[str] = []

    def copy(text: str) -> bool:
        copied.append(text)
        return True

    shell.stage.copy = copy
    _aim(shell, 2, 3)

    _keys(shell, "a", "h")

    assert sorted(copied[0].split("\n")) == [_hash(2), _hash(3)]
    assert shell.stage.window is None


def test_an_empty_library_offers_no_action() -> None:
    shell = shell_on(library_client(torrents=[]))
    for tab in ("2", "3"):
        shell.press_key(tab)
        shell.press_key("a")

        assert not isinstance(shell.stage.window, Menu)
        assert "Actions" not in screen(shell).splitlines()[-1]


def test_space_acts_on_the_block_under_the_cursor_or_the_selection(
    client: FakeQbitClient,
) -> None:
    shell = shell_on(client)
    controller = shell.stage.controller
    controller.apply_space(controller.collect_space())
    shell.press_key("4")
    wait(shell, 1)
    assert "Actions" in screen(shell).splitlines()[-1]

    # The largest block, whose torrent is stopped, holds the cursor.
    _keys(shell, "space", "a", "r", "enter")
    selected = sorted(shell.stage.state.selected_hashes)
    assert selected == [_hash(1)]
    assert _sent(client) == [("torrents_start", selected)]

    shell.stage.controller.clear_selection()
    client.calls.clear()
    _keys(shell, "right", "a", "n", "enter")

    ((name, hashes),) = _sent(client)
    assert name == "torrents_reannounce"
    assert hashes == [_hash(2)]


@pytest.mark.parametrize("size", [(120, 36), (160, 45), (200, 60)])
def test_a_hostile_name_stays_text(size: tuple[int, int]) -> None:
    hostile = "[red]boom[/red]\x1b]52;c;AAAA\x07\u202eexe.iso"
    client = library_client(
        torrents=[torrent(1, state="uploading") | {"name": hostile}]
    )
    shell = shell_on(client)
    shell.press_key("2")

    for keys in (("a",), ("p",)):
        _keys(shell, *keys)
        drawn = screen(shell, *size)

        assert "\x1b" not in drawn
        assert "\u202e" not in drawn
        assert "boom" in drawn


def test_a_preview_of_another_connection_is_never_applied() -> None:
    client = library_client()
    controller = TuiController(client_factory=lambda: client, host=HOST)
    controller.refresh()
    requests = (TorrentRequest("pause", (_hash(1),)),)
    shown = controller.collect_action_plans(requests)
    assert shown is not None

    controller.reset_connection(HOST)
    controller.refresh()

    assert controller.apply_action_plans(shown, requests) is None
    assert _sent(client) == []


def test_the_journal_names_the_instance_the_change_was_sent_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The command selects one instance, the screen reaches another.
    monkeypatch.setattr(changes_store, "named_instance", lambda: "home")
    client = library_client()
    controller = TuiController(
        client_factory=lambda: client, host=HOST, name="seedbox"
    )
    controller.refresh()
    read = controller.collect_aim_read()
    assert read is not None
    plan = controller.build_bulk_plan("pause", (_hash(1),), read=read)

    assert controller.apply_bulk_plan(plan)

    (entry,) = changes_store.read_journal()
    assert entry.name == "seedbox"

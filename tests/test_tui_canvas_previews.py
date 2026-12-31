"""A window which sends, open while its instance goes away and comes back."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from qbit_ops.tui.canvas.windows.backup import RestoreWindow
from tests.canvas_library import screen, torrent, wait
from tests.support import FakeQbitClient
from tests.test_tui_canvas_add import MAGNET
from tests.test_tui_canvas_together import _Together
from tests.test_tui_canvas_trackers import NEW, client_of

pytestmark = pytest.mark.tui

_ALL = ("2", "ctrl+a", "a")
#: What each window is opened and filled in with, and the call it sends.
_WINDOWS: dict[str, tuple[tuple[str, ...], str, str]] = {
    "pause": ((*_ALL, "p"), "", "torrents_pause"),
    "resume": ((*_ALL, "r"), "", "torrents_start"),
    "reannounce": ((*_ALL, "n"), "", "torrents_reannounce"),
    "delete": ((*_ALL, "d", "down"), "", "torrents_delete"),
    "category": ((*_ALL, "c", "up"), "", "torrents_set_category"),
    "tags": ((*_ALL, "t", "space"), "", "torrents_add_tags"),
    "limits": ((*_ALL, "l", "right"), "", "torrents_set_upload_limit"),
    "add": (("+",), MAGNET, "torrents_add"),
    "replace": (("3", "r"), NEW, "torrents_edit_tracker"),
    "second tracker": (("3", "a", "s"), NEW, "torrents_add_trackers"),
    "remove": (("3", "a", "d", "down"), "", "torrents_remove_trackers"),
    "undo": (("u",), "", "torrents_start"),
    "restore": ((), "", "torrents_add_tags"),
}
#: Those which are of one instance, whatever is on screen.
_OF_ONE = ("add", "restore")


@pytest.fixture(autouse=True)
def own_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _client(name: str) -> FakeQbitClient:
    client = client_of(categories={"films": {}}, tags={"kept"})
    # The journal tells two instances apart by their address.
    client.host = f"https://{name}.example"  # type: ignore[attr-defined]
    client.torrents.append(torrent(9, state="stoppedUP"))
    return client


def _several(instances: str, window: str = "") -> _Together:
    """One instance, one of two or both on screen, with something `window`
    changes."""
    names = ("home",) if instances == "one" else ("home", "attic")
    both = _Together(**{name: _client(name) for name in names})
    if instances != "all":
        both.current = "home"
    for controller in both.controllers.values():
        controller.apply_trackers(controller.collect_trackers())
    if window == "undo":
        both.press(*_ALL, "p")
        _pass_time(both)
        both.press("enter")
        for client in both.clients.values():
            for one in client.torrents:
                one["state"] = "stoppedUP"
            client.calls.clear()
    return both


def _pass_time(both: _Together) -> str:
    """Leave what shows on screen long enough to be confirmed."""
    wait(both.shell, 1)
    screen(both.shell)
    wait(both.shell, 0.05)
    screen(both.shell)
    wait(both.shell, 1.2)
    return screen(both.shell)


def _open(both: _Together, window: str, folder: Path) -> str:
    """The window, filled in and its preview read."""
    shell = both.shell
    if window == "restore":
        held = {"torrents": [{"hash": f"{1:040x}", "tags": ["kept"]}]}
        path = folder / "held.json"
        path.write_text(json.dumps(held))
        home = both.controllers["home"]
        shell.stage.show(RestoreWindow(shell.stage, home, "home"))
        shell.paste(str(path))
    keys, typed, _ = _WINDOWS[window]
    both.press(*keys)
    if typed:
        shell.paste(typed)
    return _pass_time(both)


def _fail(*_args: Any, **_fields: Any) -> Any:
    raise OSError("connection lost")


def _come_back(
    both: _Together, server: str | None = None
) -> dict[str, FakeQbitClient]:
    """Every instance goes away for one refresh, and comes back with another
    client, on `server` when given. The clients left."""
    left = dict(both.clients)
    for name, client in left.items():
        client.sync_maindata = _fail  # type: ignore[method-assign]
        fresh = _client(name)
        fresh.torrents = [dict(one) for one in client.torrents]
        fresh.host = server or fresh.host  # type: ignore[attr-defined]
        both.clients[name] = fresh
    both.read()
    screen(both.shell)
    both.read()
    return left


def _calls(client: FakeQbitClient) -> list[str]:
    return [name for name, _, _ in client.calls]


def _confirm(both: _Together, window: str) -> None:
    if window in ("delete", "remove"):
        # A choice made on another preview is not kept.
        both.press("down")
        _pass_time(both)
    both.press("enter")


_every_window = pytest.mark.parametrize(
    ("window", "instances"),
    [
        *((window, "one") for window in _WINDOWS),
        *((window, "all") for window in _WINDOWS if window not in _OF_ONE),
    ],
)


@_every_window
def test_a_window_open_through_an_outage_reads_its_preview_again(
    window: str, instances: str, tmp_path: Path
) -> None:
    both, sent = _several(instances, window), _WINDOWS[window][2]
    _open(both, window, tmp_path)

    left = _come_back(both)
    _pass_time(both)
    _confirm(both, window)

    assert both.shell.stage.window is None, screen(both.shell)
    for name, client in both.clients.items():
        assert sent in _calls(client), name
        assert sent not in _calls(left[name])


@_every_window
def test_a_window_open_as_the_address_changes_sends_nothing_there(
    window: str, instances: str, tmp_path: Path
) -> None:
    both, sent = _several(instances, window), _WINDOWS[window][2]
    _open(both, window, tmp_path)

    left = _come_back(both, server="https://another.example")
    said = _pass_time(both)
    _confirm(both, window)

    assert "The address of qBittorrent changed" in said
    for client in (*left.values(), *both.clients.values()):
        assert sent not in _calls(client)


def test_a_delete_read_again_forgets_what_was_chosen() -> None:
    both = _several("one")
    both.press(*_ALL, "d", "down")
    _pass_time(both)

    _come_back(both)
    _pass_time(both)
    both.press("enter")

    assert both.shell.stage.window is not None
    assert "torrents_delete" not in _calls(both.clients["home"])


#: What the windows read before anything is sent.
_READS = ("torrents_info", "torrents_categories", "app_preferences")


@_every_window
def test_a_preview_not_read_says_why_and_is_tried_again(
    window: str,
    instances: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    both, sent = _several(instances, window), _WINDOWS[window][2]
    with monkeypatch.context() as patched:
        for client in both.clients.values():
            for read in _READS:
                patched.setattr(client, read, _fail)
        said = _open(both, window, tmp_path)
    if "Try Again" not in said.splitlines()[-1]:
        # Where nothing is chosen until the user chooses.
        said = both.press("down")

    assert "enter Try Again" in said.splitlines()[-1]
    assert re.search("onnection lost|could not be read", said), said
    both.press("enter")
    if window in ("category", "tags"):
        both.press(_WINDOWS[window][0][-1])
    assert "Try Again" not in _pass_time(both)
    _confirm(both, window)
    assert both.shell.stage.window is None, screen(both.shell)
    for client in both.clients.values():
        assert sent in _calls(client)


@pytest.mark.parametrize("size", [(80, 24), (120, 36)])
@pytest.mark.parametrize("window", _WINDOWS)
def test_a_window_which_sends_names_its_instance_when_there_are_two(
    window: str, size: tuple[int, int], tmp_path: Path
) -> None:
    both = _several("one of two", window)
    _open(both, window, tmp_path)

    said = screen(both.shell, *size).split("\n")

    # The name in the corner is pushed back with the page.
    assert any("home" in line for line in said[1:]), "\n".join(said)


@pytest.mark.parametrize("instances", ["one", "all"])
def test_a_window_names_no_instance_alone_on_its_edge(
    instances: str, tmp_path: Path
) -> None:
    assert "─ on " not in _open(_several(instances), "delete", tmp_path)


def test_a_delete_whose_client_left_as_it_was_read_says_so() -> None:
    both = _several("one")
    controller, client = both.controllers["home"], both.clients["home"]
    read = client.torrents_info

    def left(**fields: Any) -> Any:
        client.torrents_info = read  # type: ignore[method-assign]
        controller.apply_refresh_failure(OSError("connection lost"))
        return read(**fields)

    client.torrents_info = left  # type: ignore[method-assign]
    both.press(*_ALL, "d")

    said = _pass_time(both)
    assert "onnection changed" in said, said
    assert "Try Again" in said

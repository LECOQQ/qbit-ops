"""No secret and no body of an answer reaches the screen of the canvas."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import qbittorrentapi

from qbit_ops.config import (
    APP_ENV_FILE_VARIABLE,
    CONNECTION_VARIABLES,
    _forget_project_env_history,
    get_user_env_file,
)
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.state import ConnectionState
from tests.canvas_app import SIZE, app_on, screen_of, settled, until
from tests.canvas_library import (
    HOST,
    library_client,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.support import FakeQbitClient
from tests.test_qbit_client import _FakeQbit
from tests.test_tui_canvas_actions import _keys

_SECRET = "UNMISTAKABLE-secret"
_KEY = "0a1b2c3d" * 4
_KEYED = {
    "address": f"tracker.example/{_KEY}/announce",
    "named key": f"passkey={_KEY}",
}


@pytest.fixture(autouse=True)
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """No connection from outside; the file of the user is the one given."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,::1")
    monkeypatch.setenv("no_proxy", "127.0.0.1,::1")
    for variable in (APP_ENV_FILE_VARIABLE, *CONNECTION_VARIABLES):
        monkeypatch.delenv(variable, raising=False)
    (tmp_path / "cwd").mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    # A load or a save gives the process the settings of its file.
    with mock.patch.dict(os.environ):
        _forget_project_env_history()
        yield get_user_env_file()
        _forget_project_env_history()


@pytest.fixture
def server() -> Iterator[_FakeQbit]:
    fake = _FakeQbit()
    yield fake
    fake.close()


def _write(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    target.chmod(0o600)


def _elsewhere(name: str) -> tuple[Callable[[], Any], str]:
    """The connection made once one is saved."""
    return library_client, HOST


def _unwrapped(text: str) -> str:
    """A screen as one line, the sides of its windows gone."""
    return " ".join(text.replace("│", " ").split())


def _labelled(name: str) -> FakeQbitClient:
    """A torrent under the category and the tag `name`, one under none."""
    return library_client(
        torrents=[torrent(1, category=name, tags=name), torrent(2)],
        categories={name: {"name": name}},
        tags=[name, *(f"zz-{number}" for number in range(20))],
    )


@pytest.mark.parametrize("name", _KEYED.values(), ids=_KEYED)
@pytest.mark.parametrize(
    "keys",
    [
        ("2",),
        ("2", "enter"),
        ("2", "/", "c"),
        ("2", "/", *"category:"),
        ("2", "/", *"tag:"),
        ("2", "a", "c"),
        ("2", "a", "t"),
        ("2", "a", "t", "space"),
        ("2", "a", "t", "space", *["down"] * 19),
        ("i",),
        ("+", "down", "right"),
    ],
    ids=" ".join,
)
def test_a_category_and_a_tag_are_shown_as_a_name_is(
    keys: tuple[str, ...], name: str
) -> None:
    shell = shell_on(_labelled(name))

    _keys(shell, *keys)
    wait(shell, 1)

    drawn = "".join(screen(shell, *size) for size in ((80, 24), (240, 70)))
    assert "<redacted>" in drawn
    assert _KEY[:3] not in drawn


@pytest.mark.parametrize(
    ("size", "keys"),
    [
        ((120, 36), ("2",)),
        ((110, 30), ("2",)),
        ((80, 24), ("2", "s", "down", "down", "enter")),
    ],
)
def test_the_column_of_the_categories_shows_one_as_a_name_is(
    size: tuple[int, int], keys: tuple[str, ...]
) -> None:
    held = [torrent(1, category=_KEYED["named key"])]
    shell = shell_on(library_client(torrents=held))

    _keys(shell, *keys)

    assert "<reda" in screen(shell, *size)


@pytest.mark.parametrize("name", _KEYED.values(), ids=_KEYED)
def test_a_filter_and_a_change_keep_the_name_not_shown(name: str) -> None:
    client = _labelled(name)
    filtered, changed = shell_on(client), shell_on(client)

    _keys(filtered, "2", "/", *"category:", "tab", "enter")
    wait(filtered, 1)
    _keys(changed, "2", "down", "a", "c", "up", "enter")
    wait(changed, 1)

    kept = screen(filtered)
    assert "example-1.iso" in kept and "example-2.iso" not in kept
    assert client.set_categories == [([f"{2:040x}"], name)]


@pytest.mark.parametrize("asked", ["torrents_info", "torrents_pause"])
def test_a_failed_request_is_said_without_what_the_server_sent(
    monkeypatch: pytest.MonkeyPatch, asked: str
) -> None:
    """The read of a preview, and the send itself."""
    client = library_client()
    shell = shell_on(client)
    body = f"https://tracker.example/announce/{_SECRET} "

    def refuse(*args: object, **kwargs: object) -> None:
        raise qbittorrentapi.InternalServerError500Error(body + "x" * 3000)

    monkeypatch.setattr(client, asked, refuse)
    keys = ["2", "a", "p", "enter"]
    _keys(shell, *(keys[:-1] if asked == "torrents_info" else keys))
    wait(shell, 30)

    seen = screen(shell)
    assert "answered with HTTP 500." in _unwrapped(seen)
    assert "UNMISTAKABLE" not in seen and "xxxxxxxx" not in seen


@pytest.mark.parametrize("status", [404, 500, 502, 503])
@pytest.mark.parametrize(
    "api_key", ["", "qbt_" + "k" * 32], ids=["login", "key"]
)
async def test_an_http_error_while_connecting_is_said_by_its_code(
    monkeypatch: pytest.MonkeyPatch,
    server: _FakeQbit,
    status: int,
    api_key: str,
) -> None:
    """The login, or the version read that stands for it with a key."""
    asked = (
        ("GET", "/api/v2/app/webapiVersion")
        if api_key
        else ("POST", "/api/v2/auth/login")
    )
    server.answers[asked] = (status, f"{_SECRET} body".encode())
    address = f"http://127.0.0.1:{server.port}"
    monkeypatch.setenv("QBIT_HOST", address)
    if api_key:
        monkeypatch.setenv("QBIT_API_KEY", api_key)
    else:
        monkeypatch.setenv("QBIT_USER", "someone")
        monkeypatch.setenv("QBIT_PASSWORD", "other")

    app = CanvasApp(host=address, refresh_interval=3600)
    async with app.run_test(size=(200, 40)) as pilot:
        await until(pilot, lambda: f"HTTP {status}" in screen_of(app))
        seen = screen_of(app)

    assert f"qBittorrent at 127.0.0.1:{server.port} answered with" in seen
    assert "UNMISTAKABLE" not in seen


async def test_a_programming_error_at_login_is_said_as_internal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def defect(*args: Any, **kwargs: Any) -> None:
        raise TypeError(_SECRET)

    monkeypatch.setattr("requests.Session.request", defect)
    monkeypatch.setenv("QBIT_HOST", "http://127.0.0.1:1")
    monkeypatch.setenv("QBIT_USER", "someone")
    monkeypatch.setenv("QBIT_PASSWORD", "other")

    app = CanvasApp(host="http://127.0.0.1:1", refresh_interval=3600)
    async with app.run_test(size=SIZE) as pilot:
        await until(pilot, lambda: "Restart qbit-ops." in screen_of(app))
        seen = screen_of(app)
        assert app.controller.state.connection is ConnectionState.HALTED

    assert "Internal error" in seen
    assert "TypeError. Restart qbit-ops." in seen
    assert "UNMISTAKABLE" not in seen


@pytest.mark.parametrize("address", ["127.0.0.1:1", "[::1]:1"])
async def test_the_host_tried_is_named_without_its_secrets(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    host = f"http://someone:{_SECRET}@{address}/{_SECRET}?passkey={_SECRET}"
    monkeypatch.setenv("QBIT_HOST", host)
    monkeypatch.setenv("QBIT_USER", "someone")
    monkeypatch.setenv("QBIT_PASSWORD", "other")

    app = CanvasApp(host=host, refresh_interval=3600)
    async with app.run_test(size=SIZE) as pilot:
        await until(pilot, lambda: "×" in screen_of(app))
        seen = screen_of(app)

    assert address in seen
    assert "UNMISTAKABLE" not in seen


@pytest.mark.parametrize(
    ("configured", "saved"),
    [
        ("http://user:UNMISTAKABLE-pw@127.0.0.1:{port}", True),
        ("http://127.0.0.1:{port}/a@b", True),
        ("http://user:UNMISTAKABLE-pw@127.0.0.1:{port}/a@b", True),
        ("//user:UNMISTAKABLE-pw@127.0.0.1:{port}", False),
        ("user:UNMISTAKABLE-pw@127.0.0.1:{port}", False),
    ],
    ids=["userinfo", "at-in-path", "both", "double-slash", "no-scheme"],
)
async def test_an_untouched_address_is_saved_as_written_and_never_shown(
    tree: Path, server: _FakeQbit, configured: str, saved: bool
) -> None:
    """A new password, the address left as it is: what the screen hides of
    it stays in the file, and the marks that hide it never get there."""
    line = f"QBIT_HOME_HOST={configured.format(port=server.port)}\n"
    before = (
        f"QBIT_INSTANCES=home\n{line}"
        "QBIT_HOME_USER=admin\nQBIT_HOME_PASSWORD=UNMISTAKABLE-old\n"
    )
    _write(tree, before)
    shown: list[str] = []

    app = app_on(library_client(), connect=_elsewhere)
    async with app.run_test(size=SIZE) as pilot:
        await until(pilot, lambda: app.instances.value is not None)
        await pilot.press("o", "e")
        await until(pilot, lambda: "Edit Connection" in screen_of(app))
        shown.append(screen_of(app))
        await pilot.press("down", "down", "down", "down", "n", "e", "w")
        await pilot.press("enter")
        if saved:
            await until(pilot, lambda: app.shell.stage.window is None)
        await settled(pilot, app)
        shown.append(screen_of(app))

    written = tree.read_text(encoding="utf-8")
    if saved:
        kept = configured.format(port=server.port)
        assert f'QBIT_HOME_HOST="{kept}"\n' in written
        assert 'QBIT_HOME_PASSWORD="new"\n' in written
    else:
        assert written == before and not server.requests
    assert "•" not in written
    assert "UNMISTAKABLE" not in "".join(shown)


@pytest.mark.parametrize("named", [True, False], ids=["named", "unnamed"])
async def test_a_saved_api_key_is_neither_shown_nor_prefilled(
    tree: Path, named: bool
) -> None:
    prefix = "QBIT_HOME_" if named else "QBIT_"
    listed = "QBIT_INSTANCES=home\n" if named else ""
    _write(
        tree,
        f"{listed}{prefix}HOST={HOST}\n{prefix}API_KEY=qbt_{_SECRET:x<32}\n",
    )

    app = app_on(library_client())
    async with app.run_test(size=SIZE) as pilot:
        await until(pilot, lambda: app.instances.value is not None)
        await pilot.press("o")
        await pilot.press("e")
        await until(pilot, lambda: "Edit Connection" in screen_of(app))
        seen = screen_of(app)

    assert "unchanged" in seen
    assert "UNMISTAKABLE" not in seen and "•" not in seen

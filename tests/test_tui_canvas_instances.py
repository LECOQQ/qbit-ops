"""The instances of the canvas: connecting, the corner and the window."""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from qbit_ops.config import (
    APP_ENV_FILE_VARIABLE,
    CONNECTION_VARIABLES,
    get_user_env_file,
)
from qbit_ops.connecting import Current, Saved, Typed
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.windows.connection import ConnectWindow
from tests.canvas_library import library_client, screen, shell_on
from tests.test_qbit_client import _FakeQbit

pytestmark = pytest.mark.tui

PASSWORD = "UNMISTAKABLE-pass"
KEY = "UNMISTAKABLE-key"
_LOGIN = ("POST", "/api/v2/auth/login")
_WEB_API = ("GET", "/api/v2/app/webapiVersion")


@pytest.fixture
def target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """The file an install saves its connection to, in an empty tree."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for variable in (APP_ENV_FILE_VARIABLE, *CONNECTION_VARIABLES):
        monkeypatch.delenv(variable, raising=False)
    (tmp_path / "cwd").mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    yield get_user_env_file()


@pytest.fixture
def server() -> Iterator[_FakeQbit]:
    fake = _FakeQbit()
    yield fake
    fake.close()


def _address(fake: _FakeQbit) -> str:
    return f"http://127.0.0.1:{fake.port}"


def _closed_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _type(shell: Shell, text: str) -> None:
    for character in text:
        shell.press_key("space" if character == " " else character)


def _welcome(**fields: Any) -> tuple[Shell, list[tuple[Typed, Saved, str]]]:
    said: list[tuple[Typed, Saved, str]] = []
    shell = shell_on(
        library_client(),
        read=False,
        first_run=lambda *told: said.append(told),
        **fields,
    )
    return shell, said


def _fill(
    shell: Shell, address: str, secret: str, *, key: bool = False
) -> None:
    """The sheet of a first run, from the address to the secret."""
    _type(shell, address)
    shell.press_key("down")
    if key:
        shell.press_key("right")
    shell.press_key("down")
    if not key:
        shell.press_key("down")
    _type(shell, secret)


def _window(shell: Shell) -> ConnectWindow:
    window = shell.stage.window
    assert isinstance(window, ConnectWindow)
    return window


# -- the welcome --------------------------------------------------------------


@pytest.mark.parametrize("size", [(120, 36), (160, 45), (260, 80)])
def test_a_new_install_is_asked_for_its_connection_and_nothing_else(
    target: Path, size: tuple[int, int]
) -> None:
    shell, _said = _welcome()
    said = screen(shell, *size)

    for expected in ("Connect to qBittorrent", "https://host:8080", "admin"):
        assert expected in said
    top = said.split("\n")[0]
    assert "Torrents" not in top and "qBittorrent" not in top
    assert "Quit" in said.split("\n")[-1]


def test_leaving_the_welcome_quits_and_writes_nothing(target: Path) -> None:
    shell, said = _welcome()
    _type(shell, "http://127.0.0.1:1")

    shell.press_key("escape")

    assert shell.finished
    assert not said
    assert not target.exists()


def test_a_connection_is_saved_once_it_answered(
    target: Path, server: _FakeQbit
) -> None:
    shell, said = _welcome()
    _fill(shell, _address(server), PASSWORD)
    seen = screen(shell)

    shell.press_key("enter")

    ((typed, saved, version),) = said
    assert (saved.path, saved.host) == (target, _address(server))
    assert version == "5.2.0"
    written = target.read_text().replace('"', "")
    assert f"QBIT_HOST={_address(server)}" in written
    assert PASSWORD in written
    assert shell.stage.window is None
    for shown in (seen, screen(shell), repr(typed), repr(saved)):
        assert "UNMISTAKABLE" not in shown


def test_an_api_key_signs_in_without_a_user(
    target: Path, server: _FakeQbit
) -> None:
    server.answers[_WEB_API] = (200, b"2.15.1")
    shell, said = _welcome()
    _fill(shell, _address(server), KEY, key=True)

    shell.press_key("enter")

    assert said, screen(shell)
    written = target.read_text()
    assert KEY in written and "QBIT_USER" not in written


@pytest.mark.parametrize(
    ("answer", "key", "note"),
    [
        ((200, b"Fails."), False, "Wrong user or password"),
        ((403, b"banned"), False, "has banned this address"),
        ((401, b""), True, "Wrong API key"),
    ],
)
def test_a_refused_sign_in_writes_nothing_and_says_so(
    target: Path,
    server: _FakeQbit,
    answer: tuple[int, bytes],
    key: bool,
    note: str,
) -> None:
    server.answers[_WEB_API if key else _LOGIN] = answer
    shell, said = _welcome()
    _fill(shell, _address(server), PASSWORD, key=key)

    shell.press_key("enter")

    seen = screen(shell)
    assert note in seen
    assert "UNMISTAKABLE" not in seen
    assert not said and not target.exists()


def test_what_does_not_answer_like_qbittorrent_is_not_saved(
    target: Path, server: _FakeQbit
) -> None:
    server.answers[_LOGIN] = (502, b"\x1b]52;c;ZXZpbA==\x07 gateway")
    shell, said = _welcome()
    _fill(shell, _address(server), PASSWORD)

    shell.press_key("enter")

    seen = screen(shell)
    assert "Nothing was saved." in seen.replace("\n", " ") or "502" in seen
    assert "Save Anyway" not in seen
    assert "\x1b" not in seen and "\x07" not in seen
    assert not said and not target.exists()


def test_no_answer_is_saved_only_when_asked_again(target: Path) -> None:
    shell, said = _welcome()
    _fill(shell, f"http://127.0.0.1:{_closed_port()}", PASSWORD)

    shell.press_key("enter")

    assert "Save Anyway" in screen(shell)
    assert not target.exists()

    shell.press_key("enter")

    ((_typed, _saved, version),) = said
    assert version == ""
    assert PASSWORD in target.read_text()


def test_a_field_changed_after_the_try_is_tried_again(target: Path) -> None:
    shell, _said = _welcome()
    _fill(shell, f"http://127.0.0.1:{_closed_port()}", PASSWORD)
    shell.press_key("enter")

    shell.press_key("x")

    assert _window(shell).action == "Connect"
    assert not target.exists()


def test_escaping_a_try_under_way_writes_nothing(
    target: Path, server: _FakeQbit
) -> None:
    under_way: list[Callable[[], None]] = []

    def later(work: Callable[[], Any], done: Callable[..., None]) -> bool:
        under_way.append(lambda: done(work(), None))
        return True

    opened: list[object] = []
    shell = shell_on(library_client(), read=False, run=later)
    window = ConnectWindow(
        shell.stage, connected=lambda *told: opened.append(told), names=()
    )
    shell.stage.show(window)
    _type(shell, _address(server))
    shell.press_key("down")
    _type(shell, "attic")
    for _ in range(3):
        shell.press_key("down")
    _type(shell, PASSWORD)
    shell.press_key("enter")
    assert window.frozen

    shell.press_key("escape")
    under_way.pop()()

    assert shell.stage.window is None
    assert not opened and not target.exists()


def test_an_existing_file_is_replaced_only_on_a_second_word(
    target: Path, server: _FakeQbit
) -> None:
    target.parent.mkdir(parents=True)
    target.write_text("# mine\n")
    shell, said = _welcome()
    _fill(shell, _address(server), PASSWORD)

    shell.press_key("enter")

    assert "already exists" in screen(shell)
    assert target.read_text() == "# mine\n"

    shell.press_key("enter")

    assert said
    assert PASSWORD in target.read_text()


@pytest.mark.parametrize("address", ["seedbox:8080", "127.0.0.1", "ftp://host"])
def test_an_address_without_its_scheme_is_not_tried(
    target: Path, address: str
) -> None:
    shell, said = _welcome()
    _type(shell, address)

    shell.press_key("enter")

    assert "Use a full address" in screen(shell)
    assert not _window(shell).ready()
    assert not said and not target.exists()


@pytest.mark.parametrize(
    "address",
    [
        "https://admin:UNMISTAKABLE-pass@seedbox:8080",
        "https://admin:UNMISTAKABLE-pass",
        "admin:UNMISTAKABLE-pass@seedbox",
    ],
)
def test_a_password_in_the_address_is_not_shown(
    target: Path, address: str
) -> None:
    shell, _said = _welcome()
    _type(shell, address)

    assert "UNMISTAKABLE" not in screen(shell)


# -- adding and editing -------------------------------------------------------


def _sheet(**fields: Any) -> tuple[Shell, list[tuple[Typed, Saved, str]]]:
    said: list[tuple[Typed, Saved, str]] = []
    shell = shell_on(library_client(), read=False)
    window = ConnectWindow(
        shell.stage, connected=lambda *told: said.append(told), **fields
    )
    shell.stage.show(window)
    return shell, said


def _saved_home(target: Path, address: str) -> None:
    target.parent.mkdir(parents=True)
    target.write_text(
        "QBIT_INSTANCES=home\n"
        f"QBIT_HOME_HOST={address}\n"
        "QBIT_HOME_USER=admin\n"
        f"QBIT_HOME_PASSWORD={PASSWORD}\n"
    )
    target.chmod(0o600)


def test_a_name_already_taken_is_said_before_anything_is_sent(
    target: Path, server: _FakeQbit
) -> None:
    shell, said = _sheet(names=("home",))
    _type(shell, _address(server))
    shell.press_key("down")
    _type(shell, "home")

    shell.press_key("enter")

    assert "There is already an instance named home." in screen(shell)
    assert not server.requests and not said


def test_an_added_instance_leaves_the_other_one_as_it_was(
    target: Path, server: _FakeQbit
) -> None:
    _saved_home(target, "http://home.example:8080")
    shell, said = _sheet(names=("home",))
    _type(shell, _address(server))
    shell.press_key("down")
    _type(shell, "attic")
    for _ in range(3):
        shell.press_key("down")
    _type(shell, KEY)

    shell.press_key("enter")

    ((typed, _saved, _version),) = said
    assert typed.name == "attic"
    written = target.read_text()
    assert "QBIT_HOME_HOST=http://home.example:8080" in written
    assert "attic" in written and "QBIT_ATTIC_PASSWORD" in written


def _edit(address: str) -> tuple[Shell, list[tuple[Typed, Saved, str]]]:
    saved = Current(address=address, user="admin")
    return _sheet(editing="home", saved=saved, names=("home",))


def test_a_saved_password_left_alone_still_signs_in(
    target: Path, server: _FakeQbit
) -> None:
    _saved_home(target, _address(server))
    shell, said = _edit(_address(server))
    assert "unchanged" in screen(shell)

    shell.press_key("enter")

    assert said, screen(shell)
    assert PASSWORD.encode() in b"".join(body for _, body, _ in server.seen)
    assert PASSWORD in target.read_text()


def test_a_saved_password_never_goes_to_another_address(
    target: Path, server: _FakeQbit
) -> None:
    _saved_home(target, "http://home.example:8080")
    shell, said = _edit(_address(server))

    shell.press_key("enter")

    assert "again" in screen(shell)
    assert not server.requests and not said
    assert "home.example" in target.read_text()

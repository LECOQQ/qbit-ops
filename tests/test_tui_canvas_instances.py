"""The instances of the canvas: connecting, the corner and the window."""

from __future__ import annotations

import socket
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi
from textual import events
from textual.pilot import Pilot

from qbit_ops import config
from qbit_ops.config import (
    APP_ENV_FILE_VARIABLE,
    CONNECTION_VARIABLES,
    get_user_env_file,
)
from qbit_ops.connecting import Current, Saved, Typed
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import Instance
from qbit_ops.tui.canvas.windows.connection import ConnectWindow
from qbit_ops.tui.state import ConnectionState, TuiController
from tests.canvas_library import (
    HOST,
    library_client,
    screen,
    shell_on,
    torrent,
)
from tests.support import FakeQbitClient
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


def test_no_other_reader_sees_the_instance_that_is_being_compared(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waited: list[bool] = []
    readers: list[threading.Thread] = []

    def compare(host: str) -> bool:
        reader = threading.Thread(target=config.listed_instances)
        reader.start()
        reader.join(0.2)
        waited.append(reader.is_alive())
        readers.append(reader)
        return False

    monkeypatch.setattr(config, "shell_host_contradicts", compare)

    config.contradicting_host_variable("default", "http://127.0.0.1:1")

    readers[0].join(5)
    assert waited == [True] and not readers[0].is_alive()


# -- the corner and its menu ---------------------------------------------------


def _row(
    name: str,
    connection: ConnectionState | None = ConnectionState.CONNECTED,
    *,
    current: bool = False,
) -> Instance:
    """A configured instance, never asked when `connection` is None."""
    if connection is None:
        return Instance(name, "127.0.0.1:1", None, current)
    state = TuiController(client_factory=library_client, host=HOST).state
    state.connection = connection
    return Instance(name, "127.0.0.1:1", state, current)


def _listed_shell(*rows: Instance) -> tuple[Shell, list[str], list[None]]:
    shown: list[str] = []
    looked: list[None] = []
    shell = shell_on(
        library_client(),
        instances=lambda: rows,
        show_instance=shown.append,
        look=lambda: looked.append(None),
    )
    return shell, shown, looked


def _three() -> tuple[Instance, ...]:
    return (
        _row("home", current=True),
        _row("attic", ConnectionState.RECONNECTING),
        _row("cellar", None),
    )


def test_the_corner_of_a_lone_unnamed_instance_keeps_its_address() -> None:
    shell, _shown, _looked = _listed_shell(_row("default", current=True))

    top = screen(shell).split("\n")[0]

    assert "default" not in top and "▾" in top


def test_the_corner_names_the_instance_once_there_are_several() -> None:
    shell, _shown, _looked = _listed_shell(*_three())

    assert "home ▾" in screen(shell).split("\n")[0]


@pytest.mark.parametrize("size", [(120, 36), (160, 45), (260, 80)])
def test_the_menu_lists_every_instance_and_names_the_muted_one(
    size: tuple[int, int],
) -> None:
    shell, _shown, looked = _listed_shell(*_three())

    shell.press_key("o")
    lines = screen(shell, *size).split("\n")

    said = {
        name: next(line for line in lines[1:] if f" {name}" in line)
        for name in ("home", "attic", "cellar")
    }
    assert "✓" in said["home"] and "●" in said["home"]
    assert "×" in said["attic"] and "no answer" in said["attic"]
    assert "○" in said["cellar"] and "✓" not in said["cellar"]
    for hint in ("Move", "Show", "Close"):
        assert hint in lines[-1]
    assert len(looked) == 1
    assert all(len(line) <= size[0] for line in lines)


@pytest.mark.parametrize(
    ("keys", "chosen"),
    [
        (("down", "enter"), ["attic"]),
        (("up", "enter"), ["cellar"]),
        (("tab", "tab", "shift+tab", "enter"), ["attic"]),
        (("down", "escape"), []),
    ],
)
def test_the_menu_shows_the_instance_under_its_cursor_and_no_other(
    keys: tuple[str, ...], chosen: list[str]
) -> None:
    shell, shown, _looked = _listed_shell(*_three())
    shell.press_key("o")

    for key in keys:
        shell.press_key(key)

    assert shown == chosen
    assert shell.stage.window is None and not shell.finished


def test_q_still_quits_from_the_menu() -> None:
    shell, shown, _looked = _listed_shell(*_three())
    shell.press_key("o")

    shell.press_key("q")

    assert shell.finished and not shown


def test_the_corner_opens_the_menu_and_a_row_shows_its_instance() -> None:
    shell, shown, _looked = _listed_shell(*_three())
    top = screen(shell).split("\n")[0]

    shell.press(top.index("home ▾"), 0)
    lines = screen(shell).split("\n")
    row = next(number for number, line in enumerate(lines) if "attic" in line)
    shell.press(lines[row].index("attic"), row)

    assert shown == ["attic"]


def test_the_help_says_how_to_reach_the_instances() -> None:
    shell, _shown, _looked = _listed_shell(*_three())
    shell.press_key("?")

    said = screen(shell)

    assert any(
        "Instances" in line and " o " in line for line in said.split("\n")
    )


# -- in the application --------------------------------------------------------

SIZE = (120, 36)


@pytest.fixture
def listed(target: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Three instances listed, and nothing written outside the test."""
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    monkeypatch.setenv("QBIT_INSTANCES", "home,nas,attic")
    for name in ("HOME", "NAS", "ATTIC"):
        monkeypatch.setenv(f"QBIT_{name}_HOST", HOST)


def _other_library() -> FakeQbitClient:
    return library_client(
        torrents=[
            torrent(8, state="uploading", upspeed=10),
            torrent(9, state="stalledUP"),
        ]
    )


def _muted_library() -> FakeQbitClient:
    client = library_client()

    def silent(rid: str | int = 0) -> dict[str, Any]:
        raise qbittorrentapi.APIConnectionError("refused")

    client.sync_maindata = silent  # type: ignore[method-assign]
    return client


def _app(home: FakeQbitClient, nas: FakeQbitClient, **fields: Any) -> CanvasApp:
    others = {"nas": nas, "attic": _muted_library()}
    settings = {"refresh_interval": 60.0, "host": HOST, **fields}
    return CanvasApp(
        client_factory=lambda: home,
        connect=lambda name: (lambda: others[name], HOST),
        **settings,
    )


def _screen(app: CanvasApp) -> str:
    return "\n".join(
        app.canvas.render_line(row).text for row in range(app.size.height)
    )


async def _until(pilot: Pilot[None], reached: Callable[[], bool]) -> None:
    for _ in range(300):
        if reached():
            return
        await pilot.pause(0.02)
    raise AssertionError("never reached")


async def _ready(app: CanvasApp, pilot: Pilot[None]) -> None:
    await _until(pilot, lambda: app.instances.value is not None)
    await _until(pilot, lambda: "home ▾" in _screen(app))


async def _switch_to_nas(app: CanvasApp, pilot: Pilot[None]) -> None:
    await pilot.press("o", "down", "enter")
    assert app.instance == "nas"


async def test_the_other_instances_are_read_only_while_the_menu_shows_them(
    listed: None,
) -> None:
    home, nas = library_client(), _other_library()
    app = _app(home, nas, refresh_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await pilot.pause(0.2)
        assert nas.sync_maindata_calls == 0

        await pilot.press("o")
        await _until(pilot, lambda: "● nas" in _screen(app))
        await _until(pilot, lambda: "no answer" in _screen(app))
        assert "● home" in _screen(app)

        await pilot.press("escape")
        await pilot.pause(0.2)
        read, at = nas.sync_maindata_calls, home.sync_maindata_calls
        await _until(pilot, lambda: home.sync_maindata_calls > at + 3)
        assert nas.sync_maindata_calls == read


async def test_another_instance_keeps_the_view_and_the_search(
    listed: None,
) -> None:
    nas = _other_library()
    app = _app(library_client(), nas)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await pilot.press("2", "/", "8", "enter")
        await _until(pilot, lambda: "example-1.iso" not in _screen(app))

        await _switch_to_nas(app, pilot)

        await _until(pilot, lambda: "example-8.iso" in _screen(app))
        assert app.shell.page.title == "Torrents"
        await pilot.pause(0.4)
        assert "example-9.iso" not in _screen(app)
        assert "nas ▾" in _screen(app)


async def test_an_addition_goes_to_the_instance_on_screen(
    listed: None,
) -> None:
    home, nas = library_client(), _other_library()
    app = _app(home, nas)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await _switch_to_nas(app, pilot)
        await _until(pilot, lambda: nas.sync_maindata_calls > 0)
        magnet = f"magnet:?xt=urn:btih:{'ab' * 20}&dn=Demo"
        app.canvas.post_message(events.Paste(magnet))
        await _until(pilot, lambda: "Demo" in _screen(app))

        await pilot.press("enter", "enter")
        await _until(pilot, lambda: "Added Demo" in _screen(app))

    assert [name for name, *_ in nas.calls].count("torrents_add") == 1
    assert "torrents_add" not in [name for name, *_ in home.calls]


async def test_what_was_sent_before_leaving_is_said_with_its_instance(
    listed: None,
) -> None:
    home, nas = library_client(), _other_library()
    answer, sent, add = threading.Event(), threading.Event(), home.torrents_add

    def slow(**kwargs: Any) -> Any:
        sent.set()
        answer.wait(30)
        return add(**kwargs)

    home.torrents_add = slow  # type: ignore[method-assign]
    app = _app(home, nas)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        magnet = f"magnet:?xt=urn:btih:{'ab' * 20}&dn=Demo"
        app.canvas.post_message(events.Paste(magnet))
        await _until(pilot, lambda: "Demo" in _screen(app))
        await pilot.press("enter", "enter")
        await _until(pilot, sent.is_set)

        await pilot.press("escape")
        await _switch_to_nas(app, pilot)
        answer.set()

        await _until(pilot, lambda: "home: Added Demo" in _screen(app))
    assert "torrents_add" not in [name for name, *_ in nas.calls]

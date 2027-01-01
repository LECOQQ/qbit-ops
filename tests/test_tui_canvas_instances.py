"""The instances of the canvas: connecting, the corner and the window."""

from __future__ import annotations

import asyncio
import os
import re
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import nullcontext, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import qbittorrentapi
from textual import events
from textual.pilot import Pilot
from typer.testing import CliRunner

from qbit_core.config import QbitConfig
from qbit_core.errors import (
    AppError,
    ErrorCategory,
    QbitAuthenticationError,
    QbitConnectionError,
)
from qbit_ops import app_services, config, connecting
from qbit_ops.changes_store import read_journal
from qbit_ops.cli.app import app as cli_app
from qbit_ops.config import (
    APP_ENV_FILE_VARIABLE,
    CONNECTION_VARIABLES,
    ConfigError,
    _forget_project_env_history,
    get_user_env_file,
)
from qbit_ops.connecting import Current, Saved, Typed
from qbit_ops.history_store import (
    Visit,
    history_path,
    load_history,
    note_visit,
    read_visit,
)
from qbit_ops.tui.canvas import app as canvas_app
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.canvas.colours import mix
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.pages.torrents import TorrentsPage
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import Instance, run_now
from qbit_ops.tui.canvas.together import TOGETHER
from qbit_ops.tui.canvas.windows import connection, instances
from qbit_ops.tui.canvas.windows.connection import ConnectWindow
from qbit_ops.tui.canvas.windows.instances import InstancesWindow
from qbit_ops.tui.canvas.windows.tracker_change import (
    AddressSheet,
    RemoveWindow,
)
from qbit_ops.tui.canvas.windows.undo import UndoWindow
from qbit_ops.tui.state import ConnectionState, TuiController
from qbit_ops.tui_preferences import TuiPreferences, save_tui_preferences
from tests import test_status
from tests.canvas_library import (
    HOST,
    library_client,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.support import FakeQbitClient
from tests.test_password_command import SECRET, FakeCommand
from tests.test_qbit_client import _FakeQbit, _issue_test_certificates
from tests.test_tui_canvas_actions import _CONFIRMED, _mixed, _mutations
from tests.test_tui_canvas_add import _folder
from tests.test_tui_canvas_history import _changed, _live
from tests.test_tui_canvas_trackers import _TWO_PATHS, NEW, client_of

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
    # A save gives the process the settings of the file it wrote.
    with mock.patch.dict(os.environ):
        _forget_project_env_history()
        yield get_user_env_file()
        _forget_project_env_history()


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


def _held_work() -> tuple[Callable[..., bool], list[Callable[[], None]]]:
    """A `run` that keeps each work until the test runs it."""
    under_way: list[Callable[[], None]] = []

    def later(work: Callable[[], Any], done: Callable[..., None]) -> bool:
        def run() -> None:
            try:
                done(work(), None)
            except Exception as error:
                done(None, error)

        under_way.append(run)
        return True

    return later, under_way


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


def test_the_first_sheet_leaves_the_welcome_lit_behind_it(
    target: Path,
) -> None:
    shell, _said = _welcome()
    shell.advance(5)
    behind = shell.draw(120, 36).rows[:12]

    shell.stage.close()
    alone = shell.draw(120, 36).rows[:12]

    assert [row[:30] for row in behind] == [row[:30] for row in alone]


def test_nothing_fades_around_the_first_connection(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    boxes: list[int] = []
    monkeypatch.setattr(Frame, "shade", lambda *box: boxes.append(1))
    shell, _said = _welcome()

    said = shell.draw(120, 36).text()

    assert "╭" in said
    assert boxes == []


def test_the_welcome_lights_its_countries_without_a_colour(
    target: Path,
) -> None:
    shell, _said = _welcome()
    wait(shell, 8)

    frame = shell.draw(120, 36)

    palette, page = frame.palette, shell.welcome
    assert page is not None and page._sphere is not None
    white = {
        mix(palette.background, palette.peer, 0.55 + 0.45 * step / 20)
        for step in range(21)
    }
    listed = set("FR NL DE US CA SE GB ES BE CH PL BR JP AU MA".split())
    seen: set[str] = set()
    for row, cells in enumerate(frame.rows):
        for column, cell in enumerate(cells):
            if cell.ink not in white:
                continue
            here = page._sphere.countries_at(
                column, row, page._camera.latitude, page._camera.longitude
            )
            if "\u2800" <= cell.glyph <= "\u28ff" and here:
                assert listed & set(here), (column, row, here)
                seen.update(listed & set(here))
    assert {"FR", "US"} <= seen


def test_leaving_the_welcome_quits_and_writes_nothing(target: Path) -> None:
    shell, said = _welcome()
    _type(shell, "http://127.0.0.1:1")

    shell.press_key("escape")

    assert shell.finished
    assert not said
    assert not target.exists()


@pytest.mark.parametrize("key", ["q", "escape"])
def test_a_welcome_too_small_to_show_is_left(target: Path, key: str) -> None:
    shell, said = _welcome()
    shell.draw(79, 30)

    shell.press_key(key)

    assert shell.finished
    assert not said and not target.exists()


@pytest.mark.parametrize("keys", ["", "a p", "/", "2 a c"])
@pytest.mark.parametrize("size", [(79, 30), (120, 23), (12, 3)])
def test_a_screen_too_small_is_left_whatever_was_open(
    keys: str, size: tuple[int, int]
) -> None:
    shell = shell_on(library_client())
    for key in ("2", *keys.split()):
        shell.press_key(key)
        wait(shell, 1)
    opened = shell.stage.window is not None
    said = shell.draw(*size).text()
    assert "q Quit" in said
    assert ("esc Close" in said) is (opened and size[0] > 20)

    shell.press_key("escape")
    assert shell.stage.window is None and not shell.finished
    assert "esc Close" not in shell.draw(*size).text()

    shell.press_key("q")
    assert shell.finished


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


def test_a_server_cannot_make_its_version_long(
    target: Path, server: _FakeQbit
) -> None:
    for method in ("GET", "POST"):
        server.answers[(method, "/api/v2/app/version")] = (
            200,
            b"v5." + b"9" * 4000,
        )
    shell, said = _welcome()
    _fill(shell, _address(server), PASSWORD)

    shell.press_key("enter")

    ((_typed, _saved, version),) = said
    assert 0 < len(version) <= 32


def test_a_connection_is_saved_in_the_file_the_commands_read(
    target: Path,
    server: _FakeQbit,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    named = tmp_path / "named.env"
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(named))
    shell, said = _welcome()
    _fill(shell, _address(server), PASSWORD)

    shell.press_key("enter")

    ((_typed, saved, _version),) = said
    assert saved.path == named and PASSWORD in named.read_text()
    assert not target.exists()


async def test_the_command_sends_nothing_of_a_file_for_another_instance(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    monkeypatch.setenv("QBIT_HOST", _address(server))
    attic = _FakeQbit()
    _answers_a_refresh(server)
    target.parent.mkdir(parents=True)
    target.write_text(
        f"QBIT_HOST={_address(attic)}\n"
        "QBIT_USER=admin\n"
        "QBIT_PASSWORD=UNMISTAKABLE-OF-THE-FILE\n"
    )
    target.chmod(0o600)
    opened: list[dict[str, Any]] = []
    monkeypatch.setattr(
        canvas_app, "run_canvas", lambda **given: opened.append(given)
    )
    # In a thread: the command is not run inside a loop.
    result = await asyncio.to_thread(CliRunner().invoke, cli_app, ["tui"])
    assert result.exit_code == 0, result.output
    try:
        app = CanvasApp(**opened[0])
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            assert isinstance(app.shell.stage.window, ConnectWindow)
            assert server.requests == []
            app.canvas.post_message(events.Paste(_address(server)))
            await pilot.press("down", "down", "down")
            app.canvas.post_message(events.Paste(PASSWORD))
            # Tried, then the file is replaced on a second word.
            await pilot.press("enter")
            await pilot.press("enter")
            read = "/api/v2/sync/maindata"
            await _until(
                pilot, lambda: any(path == read for _, path in server.requests)
            )
        assert attic.requests == []
        assert not any(b"OF-THE-FILE" in body for _, body, _ in server.seen)
    finally:
        attic.close()


def test_a_file_that_cannot_be_written_keeps_the_sheet_open(
    target: Path, server: _FakeQbit
) -> None:
    target.mkdir(parents=True)
    shell, said = _welcome()
    _fill(shell, _address(server), PASSWORD)

    # Something is there, so it is replaced only when asked again.
    shell.press_key("enter")
    shell.press_key("enter")

    seen = screen(shell)
    assert "Nothing was saved." in seen and "UNMISTAKABLE" not in seen
    assert _window(shell) is shell.stage.window
    assert not said and target.is_dir() and not any(target.iterdir())


@pytest.mark.parametrize("step", ["try_typed", "save_tried"])
def test_a_defect_of_a_connection_names_no_class(
    target: Path,
    server: _FakeQbit,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    def defect(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(connection, step, defect)
    shell, said = _welcome()
    _fill(shell, _address(server), PASSWORD)

    shell.press_key("enter")

    seen = screen(shell)
    assert "Unexpected error." in seen and "RuntimeError" not in seen
    assert not said and not target.exists()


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


class _Dripping:
    """A loopback server that answers every request one byte at a time. While
    `complete` is cleared, the last byte of an answer is kept back."""

    _ANSWER = b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nOk."

    def __init__(self) -> None:
        self.asked = threading.Event()
        self.complete = threading.Event()
        self.complete.set()
        self.received = bytearray()
        self._over = threading.Event()
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.address = f"http://127.0.0.1:{self._listener.getsockname()[1]}"
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        with suppress(OSError):
            while True:
                taken, _ = self._listener.accept()
                threading.Thread(
                    target=self._answer, args=(taken,), daemon=True
                ).start()

    def _answer(self, taken: socket.socket) -> None:
        with suppress(OSError), taken:
            while asked := taken.recv(65536):
                self.received += asked
                self.asked.set()
                for at, byte in enumerate(self._ANSWER, 1):
                    if at == len(self._ANSWER):
                        self.complete.wait(30)
                    if self._over.wait(0.04):
                        return
                    taken.sendall(bytes([byte]))

    def close(self) -> None:
        self._over.set()
        self._listener.close()


@pytest.fixture
def dripping() -> Iterator[_Dripping]:
    server = _Dripping()
    yield server
    server.close()


def test_a_server_that_answers_drop_by_drop_is_given_up_on(
    target: Path, dripping: _Dripping, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(connecting, "TRY_SECONDS", 0.4)
    shell, _said = _welcome()
    _fill(shell, dripping.address, PASSWORD)
    started = time.monotonic()

    shell.press_key("enter")

    assert time.monotonic() - started < 2
    assert _window(shell).action == "Save Anyway"
    assert not target.exists()


def test_nothing_more_is_sent_once_the_try_is_escaped(
    target: Path, dripping: _Dripping, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The escape ends the try, not its delay.
    monkeypatch.setattr(connecting, "TRY_SECONDS", 60.0)
    dripping.complete.clear()
    later, under_way = _held_work()
    shell, said = _welcome(run=later)
    _fill(shell, dripping.address, PASSWORD)
    shell.press_key("enter")
    worker = threading.Thread(target=under_way.pop(), daemon=True)
    worker.start()
    assert dripping.asked.wait(5)

    shell.press_key("escape")

    worker.join(5)
    assert not worker.is_alive()
    dripping.complete.set()
    # Long enough for the first answer to end, and a login to follow it.
    time.sleep(2.5)
    assert PASSWORD.encode() not in dripping.received
    assert not said and not target.exists()


class _Slow:
    """A loopback server over TLS that is slow to shake hands, or a proxy
    that opens the tunnel to it drop by drop. While `complete` is cleared,
    the handshake of a connection that has `reached` it does not start."""

    DELAY = 1.0
    _OPENED = b"HTTP/1.1 200 Connection established\r\n\r\n"

    def __init__(self, context: ssl.SSLContext, *, proxy: bool) -> None:
        self.received = bytearray()
        self.reached = threading.Event()
        self.complete = threading.Event()
        self.complete.set()
        self.shaken = threading.Event()
        self._context = context
        self._proxy = proxy
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port = self._listener.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        with suppress(OSError):
            while True:
                taken = self._listener.accept()[0]
                threading.Thread(
                    target=self._answer, args=(taken,), daemon=True
                ).start()

    def _answer(self, taken: socket.socket) -> None:
        with suppress(OSError), taken:
            if self._proxy:
                while b"\r\n\r\n" not in taken.recv(65536):
                    pass
                self.reached.set()
                for byte in self._OPENED:
                    time.sleep(self.DELAY / len(self._OPENED))
                    taken.sendall(bytes([byte]))
            else:
                self.reached.set()
                time.sleep(self.DELAY)
            self.complete.wait(30)
            with self._context.wrap_socket(taken, server_side=True) as under:
                self.shaken.set()
                while asked := under.recv(65536):
                    self.received += asked
                    under.sendall(
                        b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nOk."
                    )

    def close(self) -> None:
        self._listener.close()


@pytest.fixture
def slow(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[_Slow, str]]:
    """A server slow to be reached over TLS, and its address."""
    ca, certificate, key = _issue_test_certificates(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, key)
    for variable in ("HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(ca))
    proxy = request.param == "tunnel"
    fake = _Slow(context, proxy=proxy)
    if proxy:
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{fake.port}")
    yield fake, f"https://127.0.0.1:{8443 if proxy else fake.port}"
    fake.close()


@pytest.mark.parametrize(
    "slow, ended",
    [
        ("handshake", "escaped"),
        ("tunnel", "escaped"),
        # A tunnel that opens drop by drop is under no single time limit.
        ("tunnel", "out of time"),
    ],
    indirect=["slow"],
)
def test_nothing_is_sent_once_the_connection_comes_too_late(
    target: Path,
    slow: tuple[_Slow, str],
    monkeypatch: pytest.MonkeyPatch,
    ended: str,
) -> None:
    fake, address = slow
    if ended == "out of time":
        monkeypatch.setattr(connecting, "TRY_SECONDS", 0.6)
    later, under_way = _held_work()
    shell, said = _welcome(run=later)
    _fill(shell, address, PASSWORD)
    if ended == "escaped":
        fake.complete.clear()
    shell.press_key("enter")
    worker = threading.Thread(target=under_way.pop(), daemon=True)
    worker.start()

    if ended == "escaped":
        assert fake.reached.wait(5)
        shell.press_key("escape")
        fake.complete.set()

    worker.join(3)
    assert not worker.is_alive()
    assert fake.shaken.wait(3)
    time.sleep(0.5)
    assert PASSWORD.encode() not in fake.received
    assert not said and not target.exists()


def test_no_new_connection_is_opened_once_the_try_is_escaped(
    target: Path, mute: _Mute
) -> None:
    # The first question is cut at once; its one retry below the client is
    # held, then cut, after which the other scheme would be tried.
    at_once, retry = threading.Event(), threading.Event()
    at_once.set()
    mute.holds = [at_once, retry]
    later, under_way = _held_work()
    shell, said = _welcome(run=later)
    _fill(shell, mute.address, PASSWORD)
    shell.press_key("enter")
    worker = threading.Thread(target=under_way.pop(), daemon=True)
    worker.start()
    until = time.monotonic() + 5
    while mute.asked < 2 and time.monotonic() < until:
        time.sleep(0.01)

    shell.press_key("escape")

    worker.join(3)
    retry.set()
    time.sleep(2)
    assert len(mute.taken) == 2
    assert not said and not target.exists()


@pytest.mark.parametrize("folder", [1, 60, 200])
def test_an_existing_file_is_replaced_only_on_a_second_word(
    target: Path,
    server: _FakeQbit,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    folder: int,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ("c" * folder)))
    target = get_user_env_file()
    target.parent.mkdir(parents=True)
    target.write_text("# mine\n")
    shell, said = _welcome()
    _fill(shell, _address(server), PASSWORD)

    shell.press_key("enter")

    assert "already exists" in screen(shell)
    assert "qbit-ops/.env" in screen(shell)
    assert target.read_text() == "# mine\n"

    shell.press_key("enter")

    assert said
    assert PASSWORD in target.read_text()


def _stopped_by_a_defect(shell: Shell) -> None:
    shell.stage.controller.mark_halted(
        AppError(
            category=ErrorCategory.INTERNAL,
            code="internal_error",
            message="Restart qbit-ops.",
        )
    )


def _said_on(shell: Shell) -> str:
    """What the screen says, a wrapped line read as one."""
    lines = screen(shell, 160, 40).splitlines()
    return " ".join(" ".join(line.strip(" │╭╮╰╯") for line in lines).split())


_STOPPED = "The TUI stopped after an internal error."


@pytest.mark.parametrize("offered", ["Save Anyway", "Replace"])
def test_an_offer_made_before_an_internal_error_saves_nothing(
    target: Path, server: _FakeQbit, offered: str
) -> None:
    address = _address(server)
    if offered == "Replace":
        target.parent.mkdir(parents=True)
        target.write_text("# mine\n")
    else:
        address = f"http://127.0.0.1:{_closed_port()}"
    shell, said = _welcome()
    _fill(shell, address, PASSWORD)
    shell.press_key("enter")
    assert _window(shell).action == offered
    _stopped_by_a_defect(shell)

    shell.press_key("enter")

    assert not said
    assert not target.exists() or target.read_text() == "# mine\n"
    assert _STOPPED in _said_on(shell)


@pytest.mark.parametrize(
    "met", ["before enter", "at the first request", "once signed in"]
)
def test_no_connection_is_tried_nor_saved_after_an_internal_error(
    target: Path,
    server: _FakeQbit,
    monkeypatch: pytest.MonkeyPatch,
    met: str,
) -> None:
    shell, said = _welcome()
    _fill(shell, _address(server), PASSWORD)
    answered = server._answer_to

    def stopped(request: Any, body: bytes, cookie: str | None) -> Any:
        if met == "at the first request" or request[1].endswith("/version"):
            _stopped_by_a_defect(shell)
        return answered(request, body, cookie)

    monkeypatch.setattr(server, "_answer_to", stopped)
    if met == "before enter":
        _stopped_by_a_defect(shell)

    shell.press_key("enter")

    assert not said and not target.exists()
    assert _STOPPED in _said_on(shell)
    if met == "before enter":
        assert not server.requests
    if met == "at the first request":
        assert not [one for one in server.requests if one[0] == "POST"]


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


_SHOWN_HOST_GRID = [
    value[0] if isinstance(value, tuple) else value
    for case in (
        test_status.test_the_shown_host_keeps_only_the_address,
        test_status.test_neither_a_query_nor_a_fragment_is_shown,
        test_status.test_a_host_that_cannot_be_split_safely_is_not_quoted,
    )
    for mark in case.pytestmark  # type: ignore[attr-defined]
    if mark.name == "parametrize" and mark.args[0] != "command"
    for value in mark.args[1]
]


@pytest.mark.parametrize(
    "address",
    [
        *_SHOWN_HOST_GRID,
        "http://admin:x/UNMISTAKABLE@h:1",
        "http://admin:12/UNMISTAKABLE@h",
        "http://h:1/?apikey=UNMISTAKABLE",
        "http://admin:x://UNMISTAKABLE@h:1",
        "http://admin:UNMISTAKABLE",
        "http://[::1]:UNMISTAKABLE",
    ],
)
def test_no_form_of_an_address_shows_what_it_holds(
    target: Path, address: str
) -> None:
    shell, _said = _welcome(run=lambda work, done: True)
    _type(shell, address)
    assert "UNMISTAKABLE" not in screen(shell)

    shell.press_key("enter")

    assert "UNMISTAKABLE" not in screen(shell)


@pytest.mark.parametrize("entered", ["typed", "pasted"])
@pytest.mark.parametrize(
    "head", ["", "//", "http:", "http:/", "http//", "https:", "https:/"]
)
def test_only_http_and_https_open_an_address(
    target: Path, head: str, entered: str
) -> None:
    address = f"{head}admin:UNMISTAKABLE://x@h:1"
    shell, _said = _welcome(run=lambda work, done: True)

    if entered == "typed":
        _type(shell, address)
    else:
        shell.paste(address)

    assert "UNMISTAKABLE" not in screen(shell)
    shell.press_key("enter")
    assert "UNMISTAKABLE" not in screen(shell)


def test_a_plain_address_is_shown_as_typed(target: Path) -> None:
    shell, _said = _welcome(run=lambda work, done: True)
    _type(shell, "http://[::1]:8080/base")
    assert "http://[::1]:8080/base" in screen(shell)

    shell.press_key("enter")

    assert "Reaching [::1]:8080/base" in screen(shell)


def test_no_record_of_a_connection_quotes_its_address(tmp_path: Path) -> None:
    address = "http://admin:UNMISTAKABLE@h:1"
    for record in (
        Typed(address=address),
        Current(address=address),
        Saved(path=tmp_path, host=address),
    ):
        assert "UNMISTAKABLE" not in repr(record)


# -- adding and editing -------------------------------------------------------


def _sheet(
    run: Any = run_now, **fields: Any
) -> tuple[Shell, list[tuple[Typed, Saved, str]]]:
    said: list[tuple[Typed, Saved, str]] = []
    shell = shell_on(library_client(), read=False, run=run)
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


@pytest.mark.parametrize(
    ("gesture", "line", "exported"),
    [
        ("add", 'EXTRA="open\n', False),
        ("add", "", True),
        ("edit", 'EXTRA="open\n', False),
        ("edit", "", True),
        ("rename", 'EXTRA="open\n', False),
        ("rename", "", True),
        # A line that reads a setting of the instance being renamed.
        ("rename", "EXTRA=${QBIT_HOME_HOST}\n", False),
    ],
)
def test_a_save_that_would_be_refused_sends_nothing(
    target: Path,
    server: _FakeQbit,
    monkeypatch: pytest.MonkeyPatch,
    gesture: str,
    line: str,
    exported: bool,
) -> None:
    _saved_home(target, _address(server))
    target.write_text(target.read_text() + line)
    before = target.read_text()
    if exported:
        monkeypatch.setenv("QBIT_INSTANCES", "home")
    if gesture == "add":
        shell, said = _add(_address(server), "attic", PASSWORD)
    else:
        shell, said = _edit(_address(server))
        shell.press_key("down")
        _type(shell, "2" if gesture == "rename" else "")
        if gesture == "edit":
            for _ in range(3):
                shell.press_key("down")
            _type(shell, PASSWORD)

    shell.press_key("enter")

    assert not server.requests and not said, screen(shell)
    assert target.read_text() == before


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


def _add(
    address: str, name: str, secret: str
) -> tuple[Shell, list[tuple[Typed, Saved, str]]]:
    """The sheet of a second instance, filled and not yet confirmed."""
    shell, said = _sheet(names=("home",))
    _type(shell, address)
    shell.press_key("down")
    _type(shell, name)
    for _ in range(3):
        shell.press_key("down")
    _type(shell, secret)
    return shell, said


def test_a_new_instance_is_tried_through_the_proxy_it_will_use(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    for variable in ("HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(variable, raising=False)
    _saved_home(target, "http://home.invalid:8080")
    target.write_text(f"{target.read_text()}HTTP_PROXY={_address(server)}\n")
    shell, said = _add("http://seedbox.invalid:8080", "seedbox", PASSWORD)

    shell.press_key("enter")

    assert said, screen(shell)
    assert any(PASSWORD.encode() in body for _, body, _ in server.seen)
    assert all("//seedbox.invalid:8080/" in path for _, path in server.requests)


_SINGLE = (
    "QBIT_HOST=http://main.invalid:1\n"
    "QBIT_USER=admin\n"
    f"QBIT_PASSWORD={PASSWORD}\n"
)
_ONE = (
    "QBIT_INSTANCES=main\n"
    "QBIT_MAIN_HOST=http://main.invalid:1\n"
    "QBIT_MAIN_USER=admin\n"
    f"QBIT_MAIN_PASSWORD={PASSWORD}\n"
)
_THREE = (
    f"{_ONE.replace('=main', '=main,box,attic')}"
    "QBIT_BOX_HOST=http://box.invalid:2\n"
    "QBIT_ATTIC_HOST=http://attic.invalid:3\n"
)
_COMMON = (
    "HTTP_PROXY=http://proxy.invalid:3128\n"
    "REQUESTS_CA_BUNDLE=/somewhere/bundle.pem\n"
)


@pytest.mark.parametrize(
    ("shape", "name", "previous", "address"),
    [
        pytest.param("", None, None, "http://new.invalid:9", id="first"),
        *(
            pytest.param(shape, *change, id=f"{held}-{told}")
            for held, shape, current, unnamed in [
                ("single", _SINGLE, "default", True),
                ("list-of-one", _ONE, "main", False),
                ("list-of-three", _THREE, "main", False),
            ]
            for told, change in [
                ("added", ("seedbox", None, "http://seedbox.invalid:9")),
                (
                    "edited",
                    (
                        None if unnamed else current,
                        current,
                        "http://main.invalid:1",
                    ),
                ),
                (
                    "moved",
                    (
                        None if unnamed else current,
                        current,
                        "http://main.invalid:9",
                    ),
                ),
                ("renamed", ("cellar", current, "http://main.invalid:1")),
                (
                    "renamed-moved",
                    ("cellar", current, "http://main.invalid:9"),
                ),
            ]
        ),
    ],
)
def test_a_try_has_the_common_settings_the_saved_connection_will_have(
    target: Path,
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    name: str | None,
    previous: str | None,
    address: str,
) -> None:
    common = ("HTTP_PROXY", "REQUESTS_CA_BUNDLE")
    for variable in (*common, "http_proxy"):
        monkeypatch.delenv(variable, raising=False)
    target.parent.mkdir(parents=True)
    target.write_text(shape + _COMMON)
    target.chmod(0o600)
    tried_with: list[list[str | None]] = []

    def taken() -> list[str | None]:
        return [os.environ.get(variable) for variable in common]

    def sign_in(*_: object, **__: object) -> object:
        tried_with.append(taken())
        return object()

    monkeypatch.setattr(connecting, "create_qbit_client", sign_in)
    typed = Typed(address, "admin", PASSWORD, name=name, previous=previous)
    _forget_project_env_history()
    try:
        if shape:
            config.load_qbit_config()
        tried = connecting.try_typed(
            typed, lambda _: nullcontext(), lambda: True
        )
        connecting.save_tried(typed, tried, replacing=True)

        for variable in common:
            os.environ.pop(variable, None)
        _forget_project_env_history()
        saved_as = name or previous
        if saved_as and "QBIT_INSTANCES" in target.read_text():
            config.select_instance(saved_as)
        config.load_qbit_config()

        assert tried_with == [taken()]
        # A single connection given another address takes nothing along.
        alone = shape == _SINGLE and name is None
        assert (taken()[0] is None) == (alone and address.endswith(":9"))
    finally:
        for variable in common:
            os.environ.pop(variable, None)
        _forget_project_env_history()


def test_a_host_exported_for_the_new_instance_is_heeded(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    _saved_home(target, "http://home.invalid:8080")
    monkeypatch.setenv("QBIT_SEEDBOX_HOST", "http://other.invalid:8080")
    shell, said = _add(_address(server), "seedbox", PASSWORD)

    shell.press_key("enter")

    assert "QBIT_SEEDBOX_HOST" in screen(shell)
    assert not server.requests and not said


def test_an_added_instance_is_warned_of_what_outranks_it(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    _saved_home(target, "http://home.invalid:8080")
    monkeypatch.setenv("QBIT_ATTIC_USER", "other")
    shell, said = _add(_address(server), "attic", PASSWORD)

    shell.press_key("enter")

    ((_typed, saved, _version),) = said
    assert "QBIT_ATTIC_USER" in " ".join(saved.warnings)


def _edit(
    address: str, **fields: Any
) -> tuple[Shell, list[tuple[Typed, Saved, str]]]:
    saved = Current(address=address, user="admin")
    return _sheet(editing="home", saved=saved, names=("home",), **fields)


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


@pytest.mark.parametrize("name", ["home", "home2"])
def test_a_password_command_still_gives_the_password_of_an_edit(
    target: Path, server: _FakeQbit, tmp_path: Path, name: str
) -> None:
    command = FakeCommand(tmp_path / "bin")
    _saved_home(target, _address(server))
    written = target.read_text().replace(
        f"QBIT_HOME_PASSWORD={PASSWORD}",
        f"QBIT_HOME_PASSWORD_COMMAND='{command.line()}'",
    )
    target.write_text(written)
    later, under_way = _held_work()
    shell, said = _edit(_address(server), run=later)
    shell.press_key("down")
    _type(shell, name.removeprefix("home"))

    shell.press_key("enter")
    # Not on the thread of the image.
    assert command.runs == []
    under_way.pop()()

    assert said, screen(shell)
    assert any(SECRET.encode() in body for _, body, _ in server.seen)
    kept = target.read_text()
    assert f"QBIT_{name.upper()}_PASSWORD_COMMAND=" in kept
    assert SECRET not in kept
    # No password was saved: nothing to say of one.
    assert said[0][1].warnings == ()


@pytest.mark.parametrize("name", ["home", "home2"])
@pytest.mark.parametrize("before", ["a login", "a key"])
def test_a_password_command_gives_the_password_of_another_user(
    target: Path, server: _FakeQbit, tmp_path: Path, before: str, name: str
) -> None:
    command = FakeCommand(tmp_path / "bin")
    _saved_home(target, _address(server))
    commanded = f"QBIT_HOME_PASSWORD_COMMAND='{command.line()}'"
    if before == "a key":
        commanded += f"\nQBIT_HOME_API_KEY={KEY}"
    target.write_text(
        target.read_text().replace(f"QBIT_HOME_PASSWORD={PASSWORD}", commanded)
    )
    shell, said = _edit(_address(server))
    shell.press_key("down")
    _type(shell, name.removeprefix("home"))
    shell.press_key("down")
    shell.press_key("down")
    _type(shell, "2")

    shell.press_key("enter")

    assert said, screen(shell)
    sent = [body for path, body, _ in server.seen if path == _LOGIN[1]]
    assert sent == [f"username=admin2&password={SECRET}".encode()]
    kept = target.read_text()
    prefix = f"QBIT_{name.upper()}_"
    assert f'{prefix}USER="admin2"' in kept
    assert f"{prefix}PASSWORD_COMMAND=" in kept
    assert f"{prefix}PASSWORD=" not in kept and "API_KEY" not in kept
    assert SECRET not in kept
    assert said[0][1].warnings == ()


def test_the_command_of_an_edited_user_is_run_for_that_user(
    target: Path, server: _FakeQbit, tmp_path: Path
) -> None:
    command = FakeCommand(tmp_path / "bin")
    _saved_home(target, _address(server))
    commanded = f'"{command.line()} ${{QBIT_HOME_USER}}"'
    target.write_text(
        target.read_text().replace(
            f"QBIT_HOME_PASSWORD={PASSWORD}",
            f"QBIT_HOME_PASSWORD={PASSWORD}\n"
            f"QBIT_HOME_PASSWORD_COMMAND={commanded}",
        )
    )
    shell, said = _edit(_address(server))
    for _ in range(3):
        shell.press_key("down")
    _type(shell, "2")

    shell.press_key("enter")

    assert said, screen(shell)
    assert ["'admin2'" in run for run in command.runs] == [True]
    (warning,) = said[0][1].warnings
    assert "QBIT_HOME_PASSWORD line was removed" in warning


@pytest.mark.parametrize("source", ["file", "shell"])
def test_the_first_run_takes_the_password_a_command_gives(
    target: Path,
    server: _FakeQbit,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    line = FakeCommand(tmp_path / "bin").line()
    target.parent.mkdir(parents=True)
    # No user: the settings are asked for.
    commanded = f"QBIT_PASSWORD_COMMAND='{line}'\n"
    if source == "shell":
        monkeypatch.setenv("QBIT_PASSWORD_COMMAND", line)
        commanded = ""
    target.write_text(f"QBIT_HOST={_address(server)}\n{commanded}")
    target.chmod(0o600)
    shell, said = _welcome()
    _fill(shell, _address(server), "")

    shell.press_key("enter")
    # The file exists: writing over it is confirmed.
    assert "Replace" in screen(shell)
    shell.press_key("enter")

    assert said, screen(shell)
    kept = target.read_text()
    assert 'QBIT_USER="admin"' in kept
    assert ("QBIT_PASSWORD_COMMAND=" in kept) is (source == "file")
    assert "QBIT_PASSWORD=" not in kept and SECRET not in kept
    assert any(SECRET.encode() in body for _, body, _ in server.seen)


@pytest.mark.parametrize("name", ["home", "home2"])
def test_a_password_a_command_would_outrank_is_not_tried_or_written(
    target: Path, server: _FakeQbit, tmp_path: Path, name: str
) -> None:
    command = FakeCommand(tmp_path / "bin")
    _saved_home(target, _address(server))
    written = target.read_text().replace(
        f"QBIT_HOME_PASSWORD={PASSWORD}",
        f"QBIT_HOME_PASSWORD_COMMAND='{command.line()}'",
    )
    target.write_text(written)
    shell, said = _edit(_address(server))
    shell.press_key("down")
    _type(shell, name.removeprefix("home"))
    for _ in range(3):
        shell.press_key("down")
    _type(shell, "UNMISTAKABLE-new")

    shell.press_key("enter")

    assert "QBIT_HOME_PASSWORD_COMMAND" in screen(shell)
    assert not server.requests and not said and command.runs == []
    assert target.read_text() == written


def test_a_password_is_taken_where_saving_drops_the_command(
    target: Path, server: _FakeQbit, tmp_path: Path
) -> None:
    command = FakeCommand(tmp_path / "bin")
    _saved_home(target, "http://elsewhere.invalid:8080")
    target.write_text(
        target.read_text().replace(
            f"QBIT_HOME_PASSWORD={PASSWORD}",
            f"QBIT_HOME_PASSWORD_COMMAND='{command.line()}'",
        )
    )
    shell, said = _edit("")
    _type(shell, _address(server))
    for _ in range(4):
        shell.press_key("down")
    _type(shell, "UNMISTAKABLE-new")

    shell.press_key("enter")

    assert said, screen(shell)
    kept = target.read_text()
    assert "UNMISTAKABLE-new" in kept and "PASSWORD_COMMAND" not in kept


@pytest.mark.parametrize(
    ("variable", "key"),
    [
        ("QBIT_ATTIC_PASSWORD", False),
        ("QBIT_ATTIC_PASSWORD_COMMAND", False),
        ("QBIT_ATTIC_API_KEY", False),
        ("QBIT_ATTIC_API_KEY", True),
        ("QBIT_ATTIC_USER", True),
    ],
)
def test_a_secret_the_shell_would_outrank_is_not_tried_or_written(
    target: Path,
    server: _FakeQbit,
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    key: bool,
) -> None:
    _saved_home(target, "http://home.invalid:8080")
    written = target.read_text()
    monkeypatch.setenv(variable, "UNMISTAKABLE-exported")
    shell, said = _sheet(names=("home",))
    _type(shell, _address(server))
    shell.press_key("down")
    _type(shell, "attic")
    shell.press_key("down")
    if key:
        shell.press_key("right")
    else:
        shell.press_key("down")
    shell.press_key("down")
    _type(shell, KEY if key else "UNMISTAKABLE-typed")

    shell.press_key("enter")

    assert variable in screen(shell)
    assert not server.requests and not said
    assert target.read_text() == written


@pytest.mark.parametrize(
    ("written", "exported", "named"),
    [
        (
            "QBIT_HOST={address}\nQBIT_PASSWORD_COMMAND=cat {secret}\n",
            (),
            "QBIT_PASSWORD_COMMAND",
        ),
        (
            "QBIT_INSTANCES=home\nQBIT_HOME_HOST={address}\n"
            "QBIT_HOME_PASSWORD_COMMAND=cat {secret}\n",
            (),
            "QBIT_HOME_PASSWORD_COMMAND",
        ),
        (
            "QBIT_INSTANCES=home\n",
            ("QBIT_HOME_PASSWORD",),
            "QBIT_HOME_PASSWORD",
        ),
        (
            "QBIT_INSTANCES=home,nas\nQBIT_HOME_HOST={address}\n"
            "QBIT_NAS_HOST={address}\n",
            ("QBIT_HOME_PASSWORD_COMMAND",),
            "QBIT_HOME_PASSWORD_COMMAND",
        ),
        ("QBIT_HOST {address}\n", ("QBIT_PASSWORD",), "QBIT_PASSWORD"),
        ("", ("QBIT_PASSWORD", "QBIT_DEFAULT_INSTANCE"), "QBIT_PASSWORD"),
        (
            "QBIT_HOST={address}\nQBIT_PASSWORD_COMMAND=cat {secret}\n",
            ("QBIT_DEFAULT_INSTANCE",),
            "QBIT_PASSWORD_COMMAND",
        ),
    ],
)
def test_the_first_run_refuses_a_password_that_would_not_be_used(
    target: Path,
    server: _FakeQbit,
    monkeypatch: pytest.MonkeyPatch,
    written: str,
    exported: tuple[str, ...],
    named: str,
) -> None:
    target.parent.mkdir(parents=True)
    written = written.format(
        address=_address(server), secret=target.parent / "secret"
    )
    target.write_text(written)
    target.chmod(0o600)
    for variable in exported:
        # A list of the file only takes the name `default` when it holds it.
        value = "default" if variable.endswith("INSTANCE") else KEY
        monkeypatch.setenv(variable, value)
    shell, said = _welcome()
    _fill(shell, _address(server), PASSWORD)

    shell.press_key("enter")
    shell.press_key("enter")

    assert not server.requests and not said
    assert target.read_text() == written
    assert named in screen(shell)


@pytest.mark.parametrize("name", ["home", "home2"])
def test_a_password_of_the_shell_is_never_written_by_an_edit(
    target: Path,
    server: _FakeQbit,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    _saved_home(target, _address(server))
    target.write_text(
        target.read_text().replace(f"QBIT_HOME_PASSWORD={PASSWORD}\n", "")
    )
    monkeypatch.setenv("QBIT_HOME_PASSWORD", PASSWORD)
    shell, said = _edit(_address(server))
    shell.press_key("down")
    _type(shell, name.removeprefix("home"))

    shell.press_key("enter")

    assert said, screen(shell)
    assert any(PASSWORD.encode() in body for _, body, _ in server.seen)
    assert PASSWORD not in target.read_text()


def test_a_rename_with_a_typed_secret_is_written_once(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    _saved_home(target, _address(server))
    writes: list[str] = []
    write = config.write_private_text

    def only_once(destination: Path, text: str, **options: Any) -> None:
        if writes:
            raise OSError(28, "No space left on device")
        writes.append(text)
        write(destination, text, **options)

    monkeypatch.setattr(config, "write_private_text", only_once)
    shell, said = _edit(_address(server))
    shell.press_key("down")
    _type(shell, "2")
    for _ in range(3):
        shell.press_key("down")
    _type(shell, "UNMISTAKABLE-new")

    shell.press_key("enter")

    assert said, screen(shell)
    kept = target.read_text()
    assert "QBIT_HOME2_PASSWORD" in kept and "UNMISTAKABLE-new" in kept


def test_another_way_to_sign_in_says_that_nothing_is_saved_for_it(
    target: Path, server: _FakeQbit
) -> None:
    _saved_home(target, _address(server))
    shell, said = _edit(_address(server))
    for _ in range(2):
        shell.press_key("down")
    shell.press_key("right")

    shell.press_key("enter")

    assert "none is saved" in screen(shell)
    assert not server.requests and not said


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
        (("up", "up", "enter"), ["cellar"]),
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


# -- the window that manages them ----------------------------------------------


def _read_row(
    name: str,
    connection: ConnectionState = ConnectionState.CONNECTED,
    *,
    current: bool = False,
    host: str = "127.0.0.1:1",
    version: str = "5.2.1",
    status: str = "connected",
) -> Instance:
    """An instance read once, five minutes ago."""
    client = library_client(
        qbittorrent_version=version,
        connection_status=status,
        session_wasted=5_000_000,
    )
    controller = TuiController(client_factory=lambda: client, host=HOST)
    controller.apply_refresh_success(controller.collect_refresh())
    state = controller.state
    state.connection = connection
    state.last_successful_refresh = datetime.now(UTC) - timedelta(minutes=5)
    return Instance(name, host, state, current)


def _managed(*rows: Instance) -> tuple[Shell, list[str]]:
    shell, shown, _looked = _listed_shell(*rows)
    shell.press_key("o")
    if len(rows) > 1:
        shell.press_key("o")
    assert isinstance(shell.stage.window, InstancesWindow)
    return shell, shown


def _pair() -> tuple[Instance, ...]:
    return (
        _read_row("home", current=True),
        _read_row("attic", ConnectionState.RECONNECTING),
    )


def test_one_instance_leaves_nothing_to_choose() -> None:
    shell, _shown = _managed(_read_row("default", current=True))

    assert "Add an Instance…" in screen(shell)


def _refusing(failure: Exception, *rows: Instance) -> Shell:
    """A shell over `rows` whose connection ends in `failure`."""

    def refused() -> Any:
        raise failure

    controller = TuiController(client_factory=refused, host=HOST)
    controller.refresh()
    shell = Shell(controller, instances=lambda: rows)
    wait(shell, 6)
    return shell


def _lost_line(shell: Shell) -> str:
    return screen(shell).split("\n")[-3]


@pytest.mark.parametrize(
    ("failure", "word"),
    [
        (QbitAuthenticationError("Fails."), "Login refused"),
        (ConfigError("a setting is wrong"), "Not configured"),
    ],
    ids=["login", "settings"],
)
@pytest.mark.parametrize(
    ("names", "said", "keys"),
    [
        (("default",), "o then e", ("o", "e")),
        (("home", "attic"), "o, o then e", ("o", "o", "e")),
    ],
    ids=["one", "several"],
)
def test_a_refused_connection_names_the_keys_that_open_it_again(
    failure: Exception,
    word: str,
    names: tuple[str, ...],
    said: str,
    keys: tuple[str, ...],
) -> None:
    rows = [_row(name, current=name == names[0]) for name in names]
    shell = _refusing(failure, *rows)

    line = _lost_line(shell)

    assert word in line
    assert f"  {said} Edit Connection" in line
    for key in keys:
        shell.press_key(key)
    assert isinstance(shell.stage.window, ConnectWindow)


def test_all_together_refused_names_the_key_that_picks_an_instance() -> None:
    rows = (
        Instance(TOGETHER, "", None, True),
        _row("home", ConnectionState.AUTH_FAILED),
        _row("attic", ConnectionState.AUTH_FAILED),
    )
    shell = _refusing(QbitAuthenticationError("Fails."), *rows)

    line = _lost_line(shell)

    assert "o Choose an Instance" in line
    assert "Edit Connection" not in line


def test_a_silent_instance_and_a_window_name_no_way_back() -> None:
    row = _row("default", current=True)
    silent = _refusing(qbittorrentapi.APIConnectionError("cut"), row)
    covered = _refusing(QbitAuthenticationError("Fails."), row)
    covered.press_key("?")

    assert "Edit Connection" not in screen(silent)
    assert "Edit Connection" not in screen(covered)


@pytest.mark.parametrize("width", [80, 120])
def test_the_keys_take_no_room_from_the_reason(width: int) -> None:
    why = "QBIT_HOST is not an address."
    shell = _refusing(ConfigError(why), _row("default", current=True))

    above, line = screen(shell, width, 24).split("\n")[-4:-2]

    assert why in line
    assert "o then e Edit Connection" in (above if width == 80 else line)


def test_the_row_that_adds_names_the_key_it_answers() -> None:
    shell, _shown = _managed(_read_row("default", current=True))
    shell.press_key("down")

    window = shell.stage.window

    assert window is not None
    assert "+" in {hint.key for hint in window.hints() if hint}


@pytest.mark.parametrize(
    "keys",
    [
        ("o",),
        ("o", "o"),
        ("o", "o", "down", "down"),
        ("o", "o", "e"),
        ("o", "o", "+"),
    ],
)
def test_the_foot_of_an_instance_window_says_to_move_once(
    keys: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = Current("https://saved.example", "admin")
    monkeypatch.setattr(instances, "current_connection", lambda name: saved)
    shell, _shown, _looked = _listed_shell(*_pair())

    for key in keys:
        shell.press_key(key)

    window = shell.stage.window
    assert window is not None
    moves = [
        hint.key for hint in window.hints() if hint and hint.label == "Move"
    ]
    assert moves == ["↑↓"]


def test_the_foot_of_the_welcome_says_to_move_once(target: Path) -> None:
    shell, _said = _welcome()

    foot = screen(shell).split("\n")[-1]

    assert foot.count("Move") == 1 and "tab" not in foot


@pytest.mark.parametrize(
    "keys", [("o",), ("o", "o"), ("o", "o", "e"), ("o", "o", "+")]
)
def test_ctrl_r_does_nothing_under_a_window_of_the_instances(
    keys: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = Current("https://saved.example", "admin")
    monkeypatch.setattr(instances, "current_connection", lambda name: saved)
    shell, _shown, _looked = _listed_shell(*_pair())
    for key in keys:
        shell.press_key(key)
    before = screen(shell)

    shell.press_key("ctrl+r")

    assert shell.stage.notice is None
    assert screen(shell) == before


def test_ctrl_r_does_nothing_on_the_welcome(target: Path) -> None:
    shell, _said = _welcome()
    _type(shell, "https://host")
    before = screen(shell)

    shell.press_key("ctrl+r")

    assert shell.stage.notice is None
    assert screen(shell) == before


def _spot(
    shell: Shell, said: str, size: tuple[int, int] = (120, 36)
) -> tuple[int, int]:
    """The column and line where `said` first stands."""
    for row, line in enumerate(screen(shell, *size).split("\n")):
        if said in line:
            return line.index(said), row
    raise AssertionError(said)


def _flowing() -> tuple[Instance, ...]:
    """`_pair`, the first one with a second of its rates measured."""
    home, attic = _pair()
    assert home.state is not None
    history = home.state.rate_history
    history.settle(history.open_slot(), download=14_800_000, upload=4_100_000)
    return home, attic


@pytest.mark.parametrize("downs", [0, 2], ids=["elsewhere", "chosen"])
def test_the_menu_writes_its_managing_row_in_the_ticks_column(
    downs: int,
) -> None:
    shell, _shown, _looked = _listed_shell(*_flowing())
    shell.press_key("o")
    for _ in range(downs):
        shell.press_key("down")

    column, row = _spot(shell, "Manage Instances…")
    frame = shell.draw(120, 36)
    lines = screen(shell).split("\n")
    home = next(line for line in lines if "✓" in line and "home" in line)
    key = lines[row].rindex("o")

    assert column == home.rindex("✓")
    assert frame.rows[row][column].ink == frame.palette.text
    ink = frame.palette.text if downs else frame.palette.faint
    assert frame.rows[row][key].ink == ink
    # The rates of the menu keep their own step.
    assert home.index("↓") - home.index("↑") == 10
    assert key - home.index("↓") == 7


@pytest.mark.parametrize("downs", [0, 1], ids=["elsewhere", "chosen"])
def test_the_window_writes_its_adding_row_under_its_heading(
    downs: int,
) -> None:
    shell, _shown = _managed(_read_row("default", current=True))
    # The heading of the instance under the cursor, read before it leaves.
    heading, _ = _spot(shell, "Connection")
    for _ in range(downs):
        shell.press_key("down")

    column, row = _spot(shell, "Add an Instance…")
    frame = shell.draw(120, 36)
    key = screen(shell).split("\n")[row].index("+", column)

    assert column == heading
    assert frame.rows[row][column].ink == frame.palette.text
    ink = frame.palette.text if downs else frame.palette.faint
    assert frame.rows[row][key].ink == ink


def test_the_window_lays_its_rows_as_drawn() -> None:
    shell, _shown = _managed(*_flowing())

    heading, _ = _spot(shell, "Connection")
    _, row = _spot(shell, "✓")
    home = screen(shell).split("\n")[row]

    found = [home.index(said) for said in ("✓", "home", "127.0", "↑", "↓")]
    assert [at - heading for at in found] == [0, 3, 18, 64, 77]


@pytest.mark.parametrize("keys", [(), ("o",)], ids=["menu", "window"])
def test_the_instance_menu_leaves_the_bar_it_hangs_from_lit(
    keys: tuple[str, ...],
) -> None:
    shell, _shown, _looked = _listed_shell(*_three())
    wait(shell, 1)

    def inks(*rows: int) -> list[list[object]]:
        frame = shell.draw(120, 36)
        return [
            [cell.ink for cell in frame.rows[row][:60] if cell.glyph != " "]
            for row in rows
        ]

    bar, page = inks(0, 1), inks(*range(2, 34))
    shell.press_key("o")
    for key in keys:
        shell.press_key(key)
    wait(shell, 1)

    assert shell.stage.window is not None
    assert (inks(0, 1) == bar) is (not keys)
    assert inks(*range(2, 34)) != page


@pytest.mark.parametrize(("size", "row"), [((120, 36), 10), ((160, 45), 14)])
def test_the_welcome_stands_where_it_is_drawn(
    target: Path, size: tuple[int, int], row: int
) -> None:
    shell, _said = _welcome()
    shell.advance(5)

    assert _spot(shell, "Connect to qBittorrent", size)[1] == row


@pytest.mark.parametrize(("size", "row"), [((120, 36), 9), ((160, 45), 14)])
def test_the_sheet_of_an_instance_stands_where_it_is_drawn(
    target: Path, size: tuple[int, int], row: int
) -> None:
    shell, _said = _sheet(names=("home",))

    assert _spot(shell, "Add an Instance", size)[1] == row


@pytest.mark.parametrize(
    "keys",
    [(), ("b", "o", "b", "backspace", "backspace", "backspace")],
    ids=["left_alone", "typed_then_erased"],
)
def test_the_suggested_user_is_the_one_used_until_one_is_typed(
    target: Path, server: _FakeQbit, keys: tuple[str, ...]
) -> None:
    shell, said = _welcome()
    _type(shell, _address(server))
    shell.press_key("down")
    shell.press_key("down")
    for key in keys:
        shell.press_key(key)
    shell.press_key("down")
    _type(shell, PASSWORD)
    column, row = _spot(shell, "admin")
    frame = shell.draw(120, 36)
    assert frame.rows[row][column].ink == frame.palette.faint

    shell.press_key("enter")

    ((typed, _saved, _version),) = said
    assert typed.user == "admin"
    assert "QBIT_USER=admin" in target.read_text().replace('"', "")


def test_a_typed_user_replaces_the_suggested_one(
    target: Path, server: _FakeQbit
) -> None:
    shell, said = _welcome()
    _type(shell, _address(server))
    shell.press_key("down")
    shell.press_key("down")
    _type(shell, "bob")
    assert "admin" not in screen(shell)
    shell.press_key("down")
    _type(shell, PASSWORD)

    shell.press_key("enter")

    ((typed, _saved, _version),) = said
    assert typed.user == "bob"


def test_an_erased_user_of_a_saved_connection_is_not_suggested_again(
    target: Path, server: _FakeQbit
) -> None:
    _saved_home(target, _address(server))
    before = target.read_text()
    shell, said = _edit(_address(server))
    for _ in range(3):
        shell.press_key("down")
    for _ in "admin":
        shell.press_key("backspace")
    shell.press_key("down")
    _type(shell, "UNMISTAKABLE-new")
    assert "admin" not in screen(shell)

    shell.press_key("enter")

    assert not said and not server.requests
    assert target.read_text() == before


def test_a_user_of_spaces_is_refused_before_any_request(
    target: Path, server: _FakeQbit
) -> None:
    shell, said = _welcome()
    _type(shell, _address(server))
    shell.press_key("down")
    shell.press_key("down")
    _type(shell, "  ")
    shell.press_key("down")
    _type(shell, PASSWORD)

    shell.press_key("enter")

    assert not said and not server.requests
    assert not target.exists()


def test_the_suggested_user_stays_written_while_a_key_signs_in(
    target: Path,
) -> None:
    shell, _said = _welcome()
    shell.press_key("down")
    shell.press_key("right")
    assert "API Key" in screen(shell)

    column, row = _spot(shell, "admin")

    frame = shell.draw(120, 36)
    assert frame.rows[row][column].ink == frame.palette.faint


@pytest.mark.parametrize("with_key", [False, True], ids=["password", "key"])
@pytest.mark.parametrize("pressed", ["tab", "shift+tab"])
def test_tab_walks_every_field_of_the_sheet_both_ways(
    with_key: bool, pressed: str
) -> None:
    shell, _said = _sheet(names=("home",))
    if with_key:
        for key in ("down", "down", "right", "up", "up"):
            shell.press_key(key)
    window = shell.stage.window
    assert isinstance(window, ConnectWindow)
    signs = ["API Key"] if with_key else ["User", "Password"]
    others = ["Name", "Sign In With", *signs]
    if pressed == "shift+tab":
        others.reverse()

    walked = []
    for _ in range(len(others) + 1):
        shell.press_key(pressed)
        walked.append(window.field.label)

    assert walked == [*others, "Address"]


@pytest.mark.parametrize("size", [(120, 36), (160, 45), (260, 80)])
def test_the_window_says_what_each_instance_gives(
    size: tuple[int, int],
) -> None:
    shell, _shown = _managed(*_pair())

    said = screen(shell, *size)

    lines = said.split("\n")
    home = next(line for line in lines if "✓  home" in line)
    attic = next(line for line in lines if " attic" in line)
    assert "127.0.0.1:1" in home and "torrents" in home
    assert "× no answer for 5 min" in attic and "torrents" not in attic
    for expected in ("Connected", "qBittorrent 5.2.1", "4.8 MiB"):
        assert expected in said
    for hint in ("Move", "Show", "Edit", "Add", "Close"):
        assert hint in lines[-1]
    assert all(len(line) <= size[0] for line in lines)


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        (
            (_read_row("home", current=True, status="firewalled"),),
            ("Behind a Firewall", "Peers can’t call in."),
        ),
        (
            (_read_row("home", ConnectionState.RECONNECTING, current=True),),
            ("No Answer", "Check that qBittorrent", "as Last Read"),
        ),
        (
            (_row("home", None, current=True),),
            ("Since It Started", "Its Settings", "–"),
        ),
    ],
    ids=["firewalled", "muted", "never_read"],
)
def test_the_window_tells_how_the_instance_under_the_cursor_is_doing(
    rows: tuple[Instance, ...], expected: tuple[str, ...]
) -> None:
    shell, _shown = _managed(*rows)

    said = screen(shell)

    for words in expected:
        assert words in said


def test_what_the_server_says_reaches_the_window_as_text() -> None:
    shell, _shown = _managed(
        _read_row(
            "home",
            current=True,
            host="evil\x1b[2J‮:1",
            version="5\x1b]0;x\x07",
        )
    )

    said = screen(shell)

    # A frame drops what takes no cell, so only the spelled-out form tells
    # that the window did not leave it to the frame.
    assert "evil\\x1b[2J\\u202e:1" in said
    assert "qBittorrent 5\\x1b]0;x\\x07" in said


@pytest.mark.parametrize(
    ("keys", "heading", "address"),
    [
        (("e",), "Edit Connection", "https://saved.example"),
        (("down", "e"), "Edit Connection", "https://saved.example"),
        (("+",), "Add an Instance", ""),
        (("down", "down", "enter"), "Add an Instance", ""),
    ],
)
def test_the_window_edits_and_adds_through_the_connection_sheet(
    keys: tuple[str, ...],
    heading: str,
    address: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    def saved(name: str) -> Current:
        asked.append(name)
        return Current("https://saved.example", "admin")

    monkeypatch.setattr(instances, "current_connection", saved)
    shell, _shown = _managed(*_pair())

    for key in keys:
        shell.press_key(key)

    window = _window(shell)
    assert window.heading == heading
    assert window.address.value == address
    assert asked == ([window.name.value] if address else [])
    assert window.name.value == ("" if not address else asked[0])


def test_the_window_shows_the_instance_under_its_cursor() -> None:
    shell, shown = _managed(*_pair())

    shell.press_key("down")
    shell.press_key("enter")

    assert shown == ["attic"] and shell.stage.window is None


def test_a_click_shows_an_instance_and_another_adds_one() -> None:
    for label, sheet, chosen in (
        ("attic", False, ["attic"]),
        ("Add an Instance…", True, []),
    ):
        shell, shown = _managed(*_pair())
        lines = screen(shell).split("\n")
        row = next(n for n, line in enumerate(lines) if label in line)

        shell.press(lines[row].index(label), row)

        assert shown == chosen
        assert isinstance(shell.stage.window, ConnectWindow) is sheet


def test_more_instances_than_fit_follow_the_cursor() -> None:
    rows = [_row(f"box-{n:02}", None, current=n == 0) for n in range(30)]
    shell, _shown = _managed(*rows)
    assert "box-29" not in screen(shell)

    shell.press_key("up")
    shell.press_key("up")

    said = screen(shell)
    window = said.partition("\n")[2]  # the corner still names the first
    assert "box-29" in window and "box-00" not in window
    assert "Since It Started" in said and "Close" in said.split("\n")[-1]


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
    """Wait for what `reached` tells of, however slow the machine. The
    deadline only ends a test which would never get there."""
    deadline = time.monotonic() + 60
    while not reached():
        if time.monotonic() > deadline:
            raise AssertionError("never reached")
        await pilot.pause(0.02)


async def _ready(app: CanvasApp, pilot: Pilot[None]) -> None:
    await _until(pilot, lambda: app.instances.value is not None)
    await _until(pilot, lambda: "home ▾" in _screen(app))


async def _switch_to_nas(app: CanvasApp, pilot: Pilot[None]) -> None:
    await pilot.press("o", "down", "enter")
    assert app.instance == "nas"


@pytest.mark.parametrize(
    "keys, opened",
    [
        (("o", "down", "enter"), {"nas"}),
        (("o", "up", "enter"), {"nas", "attic"}),
    ],
    ids=["one instance", "all together"],
)
async def test_an_instance_first_opened_after_an_internal_error_sends_nothing(
    listed: None, keys: tuple[str, ...], opened: set[str]
) -> None:
    app = _app(library_client(), _other_library())
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        assert not opened & set(app._controllers)
        app._halt(app.controller, ValueError("boom"))

        await pilot.press(*keys)

        await _until(pilot, lambda: opened <= set(app._controllers))
        for name in opened:
            with pytest.raises(QbitConnectionError, match="internal error"):
                app._controllers[name].mutations.switch_alternative_limits(True)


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


async def test_the_launched_app_reads_every_instance_all_together(
    listed: None,
) -> None:
    home, nas = library_client(), _other_library()
    app = _app(home, nas, refresh_interval=0.05)

    def peers_read() -> int:
        return sum(name == "sync_torrent_peers" for name, *_ in nas.calls)

    def data_read() -> bool:
        controller = app._controllers.get("nas")
        return controller is not None and all(
            reading.value is not None
            for reading in (
                controller.state.space,
                controller.state.changes,
                controller.state.free_space,
                controller.state.trackers,
                controller.state.history,
            )
        )

    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        assert nas.sync_maindata_calls == 0
        await pilot.press("o", "up", "enter")
        assert app.instance == TOGETHER

        # The silent third instance holds nothing back.
        await _until(pilot, data_read)
        await _until(pilot, lambda: peers_read() > 0)
        await pilot.press("2")
        await _until(pilot, lambda: "example-8.iso" in _screen(app))
        assert "example-1.iso" in _screen(app)

        # One instance again: the others are left alone.
        await pilot.press("o", "down", "enter")
        assert app.instance == "home"
        await pilot.pause(0.3)
        read, at = nas.sync_maindata_calls, home.sync_maindata_calls
        await _until(pilot, lambda: home.sync_maindata_calls > at + 3)
        assert nas.sync_maindata_calls == read


async def test_all_together_the_space_freed_is_read_on_each_instance(
    listed: None,
) -> None:
    def holding(gib: int) -> FakeQbitClient:
        size = gib * 2**30
        held = torrent(
            1,
            state="stalledUP",
            size=size,
            total_size=size,
            completed=size,
            content_path="/data/one",
        )
        return library_client(torrents=[held])

    home, nas = holding(1), holding(3)
    app = _app(home, nas, refresh_interval=0.05)

    def kept() -> list[object]:
        read = app._controllers.values()
        return [controller.state.estimate.value for controller in read]

    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await pilot.press("o", "up", "enter")
        await pilot.press("2")
        await _until(pilot, lambda: "example-1.iso" in _screen(app))
        page = app.shell.page
        assert isinstance(page, TorrentsPage)
        order = next(o for o in page.orders if o.field == "freed")
        page.sort_by(order)

        def sized(figure: str, name: str) -> bool:
            # The figure, the ratio, the seeds, then the instance.
            line = rf"{figure} GiB\s+[\d.]+\s+\S+\s+{name}\b"
            return bool(re.search(line, _screen(app)))

        await _until(pilot, lambda: sized(r"3\.0", "nas"))
        await _until(pilot, lambda: sized(r"1\.0", "home"))
        page.sort_by(page.orders[0])
        await _until(pilot, lambda: not any(kept()))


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


@pytest.mark.parametrize("confirmed", [True, False], ids=["confirmed", "read"])
@pytest.mark.parametrize("many", [False, True], ids=["one", "folder"])
async def test_an_add_not_sent_yet_never_follows_to_another_instance(
    listed: None, tmp_path: Path, many: bool, confirmed: bool
) -> None:
    home, nas = library_client(), _other_library()
    app = _app(home, nas)
    magnet = f"magnet:?xt=urn:btih:{'ab' * 20}&dn=Demo"
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        app.canvas.post_message(
            events.Paste(str(_folder(tmp_path)) if many else magnet)
        )
        read = "2 new torrents" if many else "comes with its metadata"
        await _until(pilot, lambda: read in _screen(app))
        if confirmed:
            # No request starts while this lasts: the add waits its turn.
            with app.shell.stage.hold(lambda: True):
                await pilot.press("enter")
                await pilot.pause(0.1)
                app.show_instance("nas")
            name = "batch" if many else "Demo"
            said = f"home: {name}: not added"
            await _until(pilot, lambda: said in _screen(app))
        else:
            app.show_instance("nas")
            await _until(pilot, lambda: nas.sync_maindata_calls > 0)
            await _until(pilot, lambda: "nas ▾" in _screen(app))
            await pilot.press("enter")
            await app.workers.wait_for_complete()

    for client in (home, nas):
        assert "torrents_add" not in [name for name, *_ in client.calls]


async def test_a_folder_under_way_is_added_to_its_instance_alone(
    listed: None, tmp_path: Path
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
        app.canvas.post_message(events.Paste(str(_folder(tmp_path))))
        await _until(pilot, lambda: "2 new torrents" in _screen(app))
        await pilot.press("enter")
        await _until(pilot, sent.is_set)

        await pilot.press("escape")
        await _switch_to_nas(app, pilot)
        answer.set()

        await _until(pilot, lambda: "home: Added 2 torrents" in _screen(app))
    assert [name for name, *_ in home.calls].count("torrents_add") == 1
    assert "torrents_add" not in [name for name, *_ in nas.calls]


def test_a_list_written_elsewhere_does_not_part_the_name_from_the_server(
    target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target.parent.mkdir(parents=True)
    target.write_text(
        f"QBIT_HOST=http://main:1\nQBIT_USER=admin\nQBIT_PASSWORD={PASSWORD}\n"
    )
    asked: list[str] = []

    def connect(config: QbitConfig, **_: object) -> FakeQbitClient:
        asked.append(config.host)
        return library_client()

    monkeypatch.setattr(app_services, "_create_qbit_client", connect)
    monkeypatch.setattr(
        connecting, "create_qbit_client", lambda *_, **__: library_client()
    )
    shown: list[tuple[str | None, str]] = []

    async def through_the_form(app: CanvasApp) -> None:
        async with app.run_test(size=SIZE) as pilot:
            await _until(pilot, lambda: app.instances.value is not None)
            # Another terminal.
            target.write_text(
                'QBIT_INSTANCES="default,box"\nQBIT_DEFAULT_INSTANCE=box\n'
                + target.read_text()
                + "QBIT_BOX_HOST=http://box:2\nQBIT_BOX_USER=admin\n"
                "QBIT_BOX_PASSWORD=UNMISTAKABLE-BOX\n"
            )
            await _until(pilot, lambda: bool(asked))
            before = len(asked)
            await pilot.press("2", "o", "e")
            await pilot.press("enter")
            await _until(pilot, lambda: len(asked) > before)
            shown.append((app.instance, asked[-1]))

    def launch(**given: Any) -> None:
        app = CanvasApp(
            client_factory=given["client_factory"],
            host=given["host"],
            refresh_interval=60.0,
        )
        asyncio.run(through_the_form(app))

    monkeypatch.setattr(canvas_app, "run_canvas", launch)
    try:
        result = CliRunner().invoke(cli_app, ["tui"])

        assert result.exit_code == 0, result.output
        assert shown == [("default", "http://main:1")]
    finally:
        _forget_project_env_history()


def _saving_app(made: list[str], fresh: FakeQbitClient) -> CanvasApp:
    """One instance saved; `fresh` answers for whatever is connected next."""

    def connect(name: str) -> tuple[Callable[[], Any], str]:
        made.append(name)
        return (lambda: fresh), HOST

    return CanvasApp(
        client_factory=library_client,
        connect=connect,
        refresh_interval=60.0,
        host=HOST,
    )


async def test_an_added_instance_is_shown_on_its_own_connection(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    _saved_home(target, _address(server))
    made: list[str] = []
    fresh = _other_library()
    app = _saving_app(made, fresh)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: app.instances.value is not None)
        await pilot.press("2", "o", "+")
        app.canvas.post_message(events.Paste(_address(server)))
        await pilot.press("down", "a", "t", "t", "i", "c")
        await pilot.press("down", "down", "down")
        app.canvas.post_message(events.Paste(PASSWORD))

        await pilot.press("enter")

        await _until(pilot, lambda: "attic ▾" in _screen(app))
        await _until(pilot, lambda: "example-8.iso" in _screen(app))
        assert "UNMISTAKABLE" not in _screen(app)
    assert made[0] == "attic" and app.instance == "attic"


async def test_an_edited_instance_is_read_from_its_new_settings(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    _saved_home(target, _address(server))
    made: list[str] = []
    fresh = _other_library()
    app = _saving_app(made, fresh)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: app.instances.value is not None)
        await pilot.press("2")
        await _until(pilot, lambda: "example-1.iso" in _screen(app))
        before = app.controller
        await pilot.press("o", "e")

        await pilot.press("enter")

        await _until(pilot, lambda: fresh.sync_maindata_calls > 0)
        await _until(pilot, lambda: "example-8.iso" in _screen(app))
        assert app.controller is not before and app.shell.stage.window is None
    assert made == ["home"]


async def test_every_warning_of_a_rename_is_counted(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    _saved_home(target, _address(server))
    monkeypatch.setenv("QBIT_HOME_USER", "admin")
    monkeypatch.setenv("QBIT_HOME_PASSWORD", PASSWORD)
    app = _saving_app([], _other_library())
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: app.instances.value is not None)
        await pilot.press("2", "o", "e", "down", "2")

        await pilot.press("enter")

        await _until(pilot, lambda: "2 warnings" in _screen(app))


class _Mute:
    """A loopback server that takes a connection and never answers, or only
    the first question of a client when `head` is set. With `holds`, a
    connection is cut after its question, once its event is set."""

    def __init__(self) -> None:
        self.head = False
        self.holds: list[threading.Event] = []
        self.taken: list[socket.socket] = []
        self.asked = 0
        self.logins = 0
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.address = f"http://127.0.0.1:{self._listener.getsockname()[1]}"
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        with suppress(OSError):
            while True:
                taken = self._listener.accept()[0]
                self.taken.append(taken)
                threading.Thread(
                    target=self._hear, args=(taken,), daemon=True
                ).start()

    def _hear(self, taken: socket.socket) -> None:
        with suppress(OSError):
            while asked := taken.recv(65536):
                self.asked += 1
                if self.holds:
                    self.holds.pop(0).wait(30)
                    taken.shutdown(socket.SHUT_RDWR)
                    return
                self.logins += asked.count(b"POST /api/v2/auth/login")
                if self.head and asked.startswith(b"HEAD "):
                    taken.sendall(
                        b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"
                    )

    def cut(self) -> None:
        for each in self.taken:
            with suppress(OSError):
                each.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        self._listener.close()
        for each in self.taken:
            each.close()


@pytest.fixture
def mute() -> Iterator[_Mute]:
    silent = _Mute()
    yield silent
    silent.close()


def _beside_a_mute_one(
    target: Path,
    server: _FakeQbit,
    mute: _Mute,
    monkeypatch: pytest.MonkeyPatch,
) -> CanvasApp:
    """`home` answers, `nas` never does: both saved."""
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    for variable in ("HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(variable, raising=False)
    _saved_home(target, _address(server))
    target.write_text(
        target.read_text().replace("INSTANCES=home", "INSTANCES=home,nas")
        + f"QBIT_NAS_HOST={mute.address}\n"
        + "QBIT_NAS_USER=admin\n"
        + f"QBIT_NAS_PASSWORD={PASSWORD}\n"
    )
    return CanvasApp(
        client_factory=library_client, host=HOST, refresh_interval=60.0
    )


@pytest.mark.parametrize("gesture", ["add", "edit its own"])
async def test_an_instance_is_saved_while_another_never_answers(
    target: Path,
    server: _FakeQbit,
    mute: _Mute,
    monkeypatch: pytest.MonkeyPatch,
    gesture: str,
) -> None:
    app = _beside_a_mute_one(target, server, mute, monkeypatch)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: app.instances.value is not None)
        await pilot.press("2", "o")
        # Its login waits for an answer.
        await _until(pilot, lambda: bool(mute.taken))
        # The menu, then the window that manages the instances.
        await pilot.press("o")
        if gesture == "add":
            await pilot.press("+")
            app.canvas.post_message(events.Paste(_address(server)))
            await pilot.press("down", "a", "t", "t", "i", "c")
            name = "attic"
        else:
            await pilot.press("down", "e")
            await pilot.press(*["backspace"] * len(mute.address))
            app.canvas.post_message(events.Paste(_address(server)))
            await pilot.press("down")
            name = "nas"
        await pilot.press("down", "down", "down")
        app.canvas.post_message(events.Paste(PASSWORD))
        await pilot.pause()

        await pilot.press("enter")

        await _until(pilot, lambda: app.instance == name)
    saved = config.load_instance_config(name)
    assert saved.host == _address(server)
    assert _LOGIN in server.requests


async def test_the_instance_on_screen_is_waited_for_as_long_as_ever(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    _saved_home(target, _address(server))
    answer = server._answer_to

    def late(asked: tuple[str, str], *sent: Any) -> Any:
        if asked == _LOGIN:
            time.sleep(6.0)
        return answer(asked, *sent)

    monkeypatch.setattr(server, "_answer_to", late)
    monkeypatch.setattr(config, "_selected", "home")
    # Past both the wait of another instance's sign-in and its deadline.
    monkeypatch.setattr(canvas_app, "SIGN_IN_SECONDS", 2.0)
    app = CanvasApp(host=HOST, refresh_interval=60.0)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.pause(6.0)

        # Asked only once signed in.
        await _until(pilot, lambda: _WEB_API in server.requests)


async def test_an_instance_is_added_while_the_one_on_screen_never_answers(
    target: Path,
    server: _FakeQbit,
    mute: _Mute,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _beside_a_mute_one(target, server, mute, monkeypatch)
    monkeypatch.setattr(config, "_selected", "nas")
    app = CanvasApp(host=HOST, refresh_interval=60.0)
    async with app.run_test(size=SIZE) as pilot:
        # Its login waits for an answer.
        await _until(pilot, lambda: bool(mute.taken))
        await _until(pilot, lambda: app.instances.value is not None)
        # The menu, then the window that manages the instances.
        await pilot.press("o", "o", "+")
        app.canvas.post_message(events.Paste(_address(server)))
        await pilot.press("down", "a", "t", "t", "i", "c")
        await pilot.press("down", "down", "down")
        app.canvas.post_message(events.Paste(PASSWORD))
        await pilot.pause()

        await pilot.press("enter")

        await _until(pilot, lambda: app.instance == "attic")
    assert config.load_instance_config("attic").host == _address(server)


async def test_an_instance_that_never_answers_is_said_so_shortly(
    target: Path,
    server: _FakeQbit,
    mute: _Mute,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(canvas_app, "SIGN_IN_SECONDS", 1.0)
    app = _beside_a_mute_one(target, server, mute, monkeypatch)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: app.instances.value is not None)

        await pilot.press("2", "o")

        await _until(pilot, lambda: "no answer" in _screen(app))


async def test_nothing_of_another_instance_leaves_while_a_try_runs(
    target: Path,
    server: _FakeQbit,
    mute: _Mute,
    dripping: _Dripping,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Neither the other sign-in nor the try ends by itself.
    monkeypatch.setattr(canvas_app, "SIGN_IN_SECONDS", 60.0)
    monkeypatch.setattr(connecting, "TRY_SECONDS", 60.0)
    mute.head = True
    app = _beside_a_mute_one(target, server, mute, monkeypatch)
    held = threading.Event()
    wait = app._may_send.wait

    def asked_to_wait(timeout: float | None = None) -> bool:
        if not app._may_send.is_set():
            held.set()
        return wait(timeout)

    monkeypatch.setattr(app._may_send, "wait", asked_to_wait)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: app.instances.value is not None)
        await pilot.press("2", "o")
        await _until(pilot, lambda: mute.logins == 1)
        await pilot.press("o", "+")
        app.canvas.post_message(events.Paste(dripping.address))
        await pilot.press("down", "a", "t", "t", "i", "c")
        await pilot.press("down", "down", "down")
        app.canvas.post_message(events.Paste(PASSWORD))
        await pilot.pause()
        await pilot.press("enter")
        await _until(pilot, dripping.asked.is_set)

        # The other sign-in loses its connection: what it would send next
        # waits for the try to end.
        mute.cut()
        await _until(pilot, lambda: held.is_set() or mute.logins > 1)

        assert mute.logins == 1
        await pilot.press("escape")


@pytest.mark.parametrize(
    ("gesture", "recorded"),
    [
        ("switch", "nas"),
        ("add", "attic"),
        ("edit", "home"),
        ("rename", "home2"),
        ("one connection", ""),
    ],
)
async def test_the_journal_names_the_instance_a_change_was_sent_to(
    gesture: str,
    recorded: str,
    target: Path,
    server: _FakeQbit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    _saved_home(target, _address(server))
    if gesture == "switch":
        target.write_text(
            target.read_text().replace("INSTANCES=home", "INSTANCES=home,nas")
            + f"QBIT_NAS_HOST={_address(server)}\n"
        )
    if gesture == "one connection":
        target.write_text(
            target.read_text()
            .replace("QBIT_INSTANCES=home\n", "")
            .replace("QBIT_HOME_", "QBIT_")
        )
    else:
        # The selection `qbit-ops tui` starts a session with.
        monkeypatch.setattr(config, "_selected", "home")
    app = CanvasApp(
        client_factory=client_of,
        connect=lambda name: (client_of, HOST),
        refresh_interval=60.0,
        host=HOST,
    )
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: app.instances.value is not None)
        if gesture == "switch":
            await pilot.press("o", "down", "enter")
        elif gesture == "add":
            await pilot.press("o", "+")
            app.canvas.post_message(events.Paste(_address(server)))
            await pilot.press("down", "a", "t", "t", "i", "c")
            await pilot.press("down", "down", "down")
            app.canvas.post_message(events.Paste(PASSWORD))
            await pilot.press("enter")
        elif gesture == "edit":
            await pilot.press("o", "e", "enter")
        elif gesture == "rename":
            await pilot.press("o", "e", "down", "2", "enter")
        await _until(pilot, lambda: app.shell.stage.window is None)

        await pilot.press("3")
        await _until(pilot, lambda: "Not answering" in _screen(app))
        await pilot.press("a", "d")
        await _until(pilot, lambda: "None of them" in _screen(app))
        await pilot.press("down")
        await _until(pilot, lambda: _can_send(app))
        await pilot.press("enter")
        await _until(pilot, lambda: bool(read_journal()))

    assert [entry.name for entry in read_journal()] == [recorded]


@pytest.mark.parametrize("gesture", ["add", "edit", "rename"])
async def test_the_session_takes_the_settings_of_the_file_it_saved(
    gesture: str,
    target: Path,
    server: _FakeQbit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for variable in (
        "HTTP_PROXY",
        "http_proxy",
        "NO_PROXY",
        "no_proxy",
        "REQUESTS_CA_BUNDLE",
        "HTTPS_PROXY",
    ):
        # Recorded, so that what a load leaves is taken back.
        monkeypatch.setenv(variable, "")
        monkeypatch.delenv(variable)
    monkeypatch.setenv("HTTPS_PROXY", "http://shell.invalid:3128")
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    _saved_home(target, _address(server))
    connection = target.read_text()
    target.write_text(f"{connection}HTTP_PROXY=http://old.invalid:3128\n")
    _forget_project_env_history()
    config.select_instance("home")
    attic = _FakeQbit()
    try:
        # As the command does before the canvas opens.
        config.load_qbit_config()
        assert os.environ["HTTP_PROXY"] == "http://old.invalid:3128"
        app = _saving_app([], _other_library())
        async with app.run_test(size=SIZE) as pilot:
            await _until(pilot, lambda: app.instances.value is not None)
            # The file is changed by hand, then saved from the canvas.
            bundle = str(target.parent / "bundle.pem")
            target.write_text(
                f"{connection}REQUESTS_CA_BUNDLE={bundle}\n"
                "HTTPS_PROXY=http://file.invalid:3128\n"
            )
            if gesture == "add":
                await pilot.press("o", "+")
                # Another server: one at the address in use is tried with
                # the settings in use.
                app.canvas.post_message(events.Paste(_address(attic)))
                await pilot.press("down", "a", "t", "t", "i", "c")
                await pilot.press("down", "down", "down")
                app.canvas.post_message(events.Paste(PASSWORD))
                await pilot.press("enter")
            elif gesture == "edit":
                await pilot.press("o", "e", "enter")
            else:
                await pilot.press("o", "e", "down", "2", "enter")
            await _until(pilot, lambda: app.shell.stage.window is None)

            # Read first: a failure must not print the environment.
            in_use = [
                os.environ.get(name)
                for name in (
                    "HTTP_PROXY",
                    "REQUESTS_CA_BUNDLE",
                    "HTTPS_PROXY",
                )
            ]
            assert in_use == [None, bundle, "http://shell.invalid:3128"]
    finally:
        attic.close()
        _forget_project_env_history()


def _without_shared_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for variable in (
        "HTTP_PROXY",
        "http_proxy",
        "NO_PROXY",
        "no_proxy",
        "REQUESTS_CA_BUNDLE",
    ):
        # Recorded, so that what a load leaves is taken back.
        monkeypatch.setenv(variable, "")
        monkeypatch.delenv(variable)


def _answers_a_refresh(server: _FakeQbit) -> None:
    """Answer what one refresh asks, so that the connection stays."""
    for read, answered in (
        ("transfer/info", b'{"dl_info_speed":0,"up_info_speed":0}'),
        ("sync/maindata", b'{"rid":1}'),
        ("torrents/info", b"[]"),
    ):
        for method in ("GET", "POST"):
            server.answers[method, f"/api/v2/{read}"] = (200, answered)


def _saves_of(monkeypatch: pytest.MonkeyPatch) -> list[Saved]:
    saves: list[Saved] = []
    real = connection.save_tried

    def save(*args: Any, **kwargs: Any) -> Saved:
        saves.append(real(*args, **kwargs))
        return saves[-1]

    monkeypatch.setattr(connection, "save_tried", save)
    return saves


async def test_a_connection_of_the_shell_takes_nothing_of_a_file_left_aside(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    _without_shared_settings(monkeypatch)
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    # The shell names `server`, the file another one, behind a proxy.
    monkeypatch.setenv("QBIT_HOST", _address(server))
    monkeypatch.setenv("QBIT_USER", "admin")
    monkeypatch.setenv("QBIT_PASSWORD", PASSWORD)
    proxy, attic = _FakeQbit(), _FakeQbit()
    # So the connection of the shell keeps its session.
    _answers_a_refresh(server)
    target.parent.mkdir(parents=True)
    target.write_text(
        "QBIT_HOST=http://other.invalid:8080\n"
        "QBIT_USER=admin\n"
        f"QBIT_PASSWORD={PASSWORD}\n"
        f"HTTP_PROXY={_address(proxy)}\n"
        f"REQUESTS_CA_BUNDLE={target.parent / 'bundle.pem'}\n"
    )
    target.chmod(0o600)
    try:
        # As the command does before the canvas opens.
        config.load_qbit_config()
        app = CanvasApp(host=HOST, refresh_interval=60.0)
        async with app.run_test(size=SIZE) as pilot:
            await _until(pilot, lambda: app.instances.value is not None)
            # Signed in, with a session that could be sent again.
            await _until(
                pilot,
                lambda: (
                    app.controller.state.connection is ConnectionState.CONNECTED
                ),
            )
            await pilot.press("o", "+")
            app.canvas.post_message(events.Paste(_address(attic)))
            await pilot.press("down", "a", "t", "t", "i", "c")
            await pilot.press("down", "down", "down")
            app.canvas.post_message(events.Paste(PASSWORD))
            await pilot.press("enter")
            await _until(pilot, lambda: app.shell.stage.window is None)
            # Read first: a failure must not print the environment.
            in_use = [
                os.environ.get(name)
                for name in ("HTTP_PROXY", "REQUESTS_CA_BUNDLE")
            ]
            answered = len(server.requests)

            def proxied(fake: _FakeQbit = server) -> list[tuple[str, str]]:
                """What the proxy is asked for `fake`."""
                return [
                    request
                    for request in proxy.requests
                    if request[1].startswith(_address(fake))
                ]

            # The instance just saved is reached as its file says.
            await _until(
                pilot,
                lambda: any("transfer" in path for _, path in proxied(attic)),
            )
            assert not attic.requests

            app.show_instance("default")

            await _until(
                pilot,
                lambda: len(server.requests) > answered or bool(proxied()),
            )
            assert not proxied()
            assert in_use == [None, None]
    finally:
        proxy.close()
        attic.close()
        _forget_project_env_history()


@pytest.mark.parametrize(
    "exported, launched, written, taken",
    [
        ("http://nas.invalid:8080", False, "HTTP_PROXY={}\n", False),
        ("http://old.invalid:8080", False, "HTTP_PROXY={}\n", True),
        ("http://nas.invalid:8080", False, "MY_OWN_LINE={}\n", False),
        # The process keeps the proxy it was launched with.
        ("http://nas.invalid:8080", True, "MY_OWN_LINE={}\n", True),
    ],
    ids=[
        "left aside for another",
        "read by all",
        "no proxy nor certificate",
        "a proxy taken out",
    ],
)
async def test_a_save_takes_the_settings_every_instance_reads(
    target: Path,
    server: _FakeQbit,
    monkeypatch: pytest.MonkeyPatch,
    exported: str,
    launched: bool,
    written: str,
    taken: bool,
) -> None:
    _without_shared_settings(monkeypatch)
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    monkeypatch.setenv("QBIT_NAS_HOST", exported)
    _saved_home(target, _address(server))
    connections = target.read_text().replace(
        "INSTANCES=home", "INSTANCES=home,nas"
    )
    connections += (
        "QBIT_NAS_HOST=http://old.invalid:8080\n"
        "QBIT_NAS_USER=admin\n"
        f"QBIT_NAS_PASSWORD={PASSWORD}\n"
    )
    proxy = _FakeQbit()
    launch = f"HTTP_PROXY={_address(proxy)}\n" if launched else ""
    target.write_text(connections + launch)
    _forget_project_env_history()
    config.select_instance("home")
    saves = _saves_of(monkeypatch)
    try:
        config.load_qbit_config()
        app = _saving_app([], _other_library())
        async with app.run_test(size=SIZE) as pilot:
            await _until(pilot, lambda: app.instances.value is not None)
            # The file is changed by hand, then `home` saved from the canvas.
            target.write_text(connections + written.format(_address(proxy)))
            await pilot.press("o", "o", "e", "enter")
            await _until(pilot, lambda: bool(saves))

            # Read first: a failure must not print the environment.
            in_use = os.environ.get("HTTP_PROXY")
            assert in_use == (_address(proxy) if taken else None)
            # The connection it opens has what the file now says.
            given = config.load_instance_config("home").network or {}
            said = _address(proxy) if "HTTP_PROXY" in written else None
            assert given["HTTP_PROXY"] == said
    finally:
        proxy.close()
        _forget_project_env_history()


@pytest.mark.parametrize("written", [True, False], ids=["saved", "not saved"])
async def test_a_replaced_connection_sends_nothing_more(
    target: Path,
    server: _FakeQbit,
    monkeypatch: pytest.MonkeyPatch,
    written: bool,
) -> None:
    _without_shared_settings(monkeypatch)
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    proxy, moved = _FakeQbit(), _FakeQbit()
    target.parent.mkdir(parents=True)
    target.write_text(
        f"QBIT_HOST={_address(server)}\n"
        f"QBIT_API_KEY={KEY}\n"
        f"HTTP_PROXY={_address(proxy)}\n"
    )
    target.chmod(0o600)
    # The first read behind the proxy waits for the save to be over.
    asked, answer = threading.Event(), threading.Event()
    answered = proxy._answer_to

    def slow(request: Any, body: bytes, cookie: str | None) -> Any:
        if request[0] == "GET" and not asked.is_set():
            asked.set()
            answer.wait(60)
        return answered(request, body, cookie)

    monkeypatch.setattr(proxy, "_answer_to", slow)
    failed: list[str] = []

    def refuse(*args: Any, **kwargs: Any) -> None:
        failed.append("write")
        raise OSError("read-only")

    try:
        config.load_qbit_config()
        app = CanvasApp(host=HOST, refresh_interval=60.0)
        async with app.run_test(size=SIZE) as pilot:
            await _until(pilot, asked.is_set)
            await _until(pilot, lambda: app.instances.value is not None)
            former = app.controller
            if not written:
                monkeypatch.setattr(config, "write_private_text", refuse)
            await pilot.press("o", "e")
            await pilot.press(*["backspace"] * len(_address(server)))
            app.canvas.post_message(events.Paste(_address(moved)))
            await pilot.press("down", "down", "down")
            app.canvas.post_message(events.Paste(KEY))
            await pilot.press("enter")
            await _until(
                pilot,
                lambda: bool(failed) or app.shell.stage.window is None,
            )
            behind = len(proxy.requests)

            answer.set()

            await _until(pilot, lambda: not app._under_way("refresh", former))
            # Nothing reaches the former address but through its proxy.
            assert not server.requests
            assert (len(proxy.requests) > behind) is not written
    finally:
        answer.set()
        proxy.close()
        moved.close()
        _forget_project_env_history()


@pytest.mark.parametrize(
    "keys", [("o", "e"), ("o", "e", "down", "2")], ids=["edit", "rename"]
)
async def test_a_replaced_connection_writes_no_outage_in_the_history(
    keys: tuple[str, ...],
    target: Path,
    server: _FakeQbit,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    _saved_home(target, _address(server))
    _answers_a_refresh(server)
    config.select_instance("home")
    # Once armed, the first read waits for the save to be over.
    armed, asked, answer = (threading.Event() for _ in range(3))
    answered = server._answer_to

    def slow(request: Any, body: bytes, cookie: str | None) -> Any:
        if request[0] != "HEAD" and armed.is_set() and not asked.is_set():
            asked.set()
            answer.wait(10)
        return answered(request, body, cookie)

    monkeypatch.setattr(server, "_answer_to", slow)

    def recorded() -> list[str]:
        history = load_history(history_path(_address(server)))
        return [event.kind for event in history.events]

    try:
        config.load_qbit_config()
        app = CanvasApp(host=HOST, refresh_interval=60.0)
        async with app.run_test(size=SIZE) as pilot:
            await _until(pilot, lambda: app.instances.value is not None)
            former = app.controller
            # A reading is recorded once "Keep History" is known.
            await _until(
                pilot,
                lambda: (
                    former.state.history_recording is True
                    and not app._under_way("refresh", former)
                ),
            )
            # An outage is told only after a reading that answered.
            app._refresh_library()
            await _until(
                pilot,
                lambda: (
                    former.state.history_write is not None
                    and not app._under_way("refresh", former)
                ),
            )
            armed.set()
            app._refresh_library()
            await _until(pilot, asked.is_set)
            await pilot.press(*keys, "enter")
            await _until(pilot, lambda: app.shell.stage.window is None)

            answer.set()

            await _until(
                pilot,
                lambda: (
                    not app._under_way("refresh", former)
                    and not app._under_way("record", former)
                    and app.controller.state.history_recording is True
                    and not app._under_way("refresh", app.controller)
                ),
            )
            assert app.controller is not former
            app._refresh_library()
            await _until(
                pilot, lambda: app.controller.state.history_write is not None
            )
            assert recorded() == []

            # The connection on screen still records its own outage.
            def down(client: Any) -> None:
                raise qbittorrentapi.APIConnectionError("down")

            monkeypatch.setattr(qbittorrentapi.Client, "transfer_info", down)
            app._refresh_library()
            await _until(pilot, lambda: recorded() == ["instance_silent"])
    finally:
        answer.set()
        _forget_project_env_history()


async def test_a_reading_that_answers_a_replaced_connection_late_is_dropped(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    _saved_home(target, _address(server))
    _answers_a_refresh(server)
    config.select_instance("home")
    asked, answer = threading.Event(), threading.Event()

    try:
        config.load_qbit_config()
        app = CanvasApp(host=HOST, refresh_interval=60.0)
        async with app.run_test(size=SIZE) as pilot:
            await _until(pilot, lambda: app.instances.value is not None)
            former = app.controller
            await _until(
                pilot,
                lambda: (
                    former.state.history_recording is True
                    and not app._under_way("refresh", former)
                    and not app._under_way("record", former)
                ),
            )
            recorded: list[TuiController] = []
            record = app._record

            def noted(controller: TuiController, result: Any) -> None:
                recorded.append(controller)
                record(controller, result)

            # The reading succeeds, and is handed over once the save is over.
            collect = former.collect_refresh

            def late() -> Any:
                read = collect()
                asked.set()
                answer.wait(10)
                return read

            monkeypatch.setattr(app, "_record", noted)
            monkeypatch.setattr(former, "collect_refresh", late)
            app._refresh_library()
            await _until(pilot, asked.is_set)
            await pilot.press("o", "e", "enter")
            await _until(pilot, lambda: app.shell.stage.window is None)

            answer.set()

            await _until(pilot, lambda: not app._under_way("refresh", former))
            await pilot.pause()
            assert app.controller is not former
            assert former not in recorded
    finally:
        answer.set()
        _forget_project_env_history()


async def test_the_connection_of_a_first_run_is_read(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    _answers_a_refresh(server)
    app = CanvasApp(host=HOST, refresh_interval=60.0, first_run=True)
    async with app.run_test(size=SIZE) as pilot:
        # The list names the connection of the welcome `default`.
        await _until(pilot, lambda: app.instances.value is not None)
        app.canvas.post_message(events.Paste(_address(server)))
        await pilot.press("down", "down", "down")
        app.canvas.post_message(events.Paste(PASSWORD))

        await pilot.press("enter")

        await _until(
            pilot,
            lambda: (
                app.controller.state.connection is ConnectionState.CONNECTED
            ),
        )


# -- beside the History tab and Settings ---------------------------------------

NAS_HOST = "http://nas.example:2"


def _apart(
    home: FakeQbitClient, nas: FakeQbitClient, **fields: Any
) -> CanvasApp:
    """As `_app`, `nas` at an address of its own."""
    settings = {"refresh_interval": 60.0, "host": HOST, **fields}
    return CanvasApp(
        client_factory=lambda: home,
        connect=lambda name: (lambda: nas, NAS_HOST),
        **settings,
    )


def _two_libraries() -> tuple[FakeQbitClient, FakeQbitClient]:
    """`home` has changed `example-1.iso`, `nas` has changed
    `example-8.iso`, each at its own address: both are in the journal."""
    home, nas = _live(), _live()
    nas.host = NAS_HOST  # type: ignore[attr-defined]
    nas.torrents = [torrent(8, category="isos")]
    _changed(home)
    _changed(nas, every=True)
    return home, nas


async def test_the_history_follows_the_instance_and_what_is_new_with_it(
    listed: None,
) -> None:
    note_visit(HOST, Visit(0, 0, 0))
    note_visit(NAS_HOST, Visit(0, 0, 0))
    app = _apart(*_two_libraries())
    async with app.run_test(size=SIZE) as pilot:

        def told(name: str, *, new: bool) -> bool:
            return any(
                name in line and (" new" in line) is new
                for line in _screen(app).split("\n")
            )

        await _ready(app, pilot)
        await pilot.press("5")
        await _until(pilot, lambda: told("example-1.iso", new=True))

        await _switch_to_nas(app, pilot)

        await _until(pilot, lambda: told("example-8.iso", new=True))
        assert "example-1.iso" not in _screen(app)
        home_visit, nas_visit = read_visit(HOST), read_visit(NAS_HOST)
        assert home_visit is not None and home_visit.changes
        assert nas_visit == Visit(0, 0, 0)

        await pilot.press("o", "up", "enter")

        await _until(pilot, lambda: told("example-1.iso", new=False))
        nas_visit = read_visit(NAS_HOST)
        assert nas_visit is not None and nas_visit.changes


async def test_an_undo_is_recorded_under_the_instance_it_is_sent_to(
    listed: None,
) -> None:
    home, nas = _two_libraries()
    changed = len(read_journal())
    app = _apart(home, nas)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await pilot.press("5")
        await _switch_to_nas(app, pilot)
        await _until(pilot, lambda: "example-8.iso" in _screen(app))
        await pilot.press("u")
        await _until(pilot, lambda: _can_send(app))

        await pilot.press("enter")

        await _until(pilot, lambda: len(read_journal()) > changed)

    newest = max(read_journal(), key=lambda entry: entry.at)
    assert newest.name == "nas"
    assert nas.torrents[0]["category"] == "isos"
    assert home.torrents[0]["category"] == "linux"


async def test_only_the_tab_on_screen_is_shown_on_the_next_instance(
    listed: None,
) -> None:
    save_tui_preferences(TuiPreferences(open_on="torrents"))
    app = _app(library_client(), _other_library())
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        assert app.shell.page.title == "Torrents"
        await pilot.press("1")

        await _switch_to_nas(app, pilot)

        assert [page.shown for page in app.shell.pages] == [
            page.title == "Overview" for page in app.shell.pages
        ]


@pytest.mark.parametrize(
    "keys", [("t", "down"), ("2", "s", "down")], ids=["theme", "order"]
)
async def test_what_a_window_only_tries_does_not_follow_the_instance(
    listed: None, keys: tuple[str, ...]
) -> None:
    app = _app(library_client(), _other_library())
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await pilot.press("2")

        def tried() -> tuple[str, object]:
            page = app.shell.pages[1]
            assert isinstance(page, TorrentsPage)
            return app.shell.stage.palette.name, page.order

        before = tried()
        await pilot.press(*keys)
        assert tried() != before

        # No key reaches the instances under another window.
        app.show_instance("nas")

        assert app.shell.stage.window is None
        assert tried() == before


async def test_what_settings_chose_stays_on_the_next_instance(
    listed: None,
) -> None:
    app = _app(library_client(), _other_library())
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        # Read once: it is told the choice, not made after it.
        await _switch_to_nas(app, pilot)
        await _until(
            pilot,
            lambda: app.controller.state.history_recording is True,
        )
        await pilot.press("o", "up", "enter")
        await pilot.press(",", "down", "left", "down", "down", "left")
        await pilot.press("down", "left", "left", "enter")
        assert app.shell.stage.window is None

        await _switch_to_nas(app, pilot)

        assert app.shell.stage.calm
        assert app.shell.stage.interval == 10.0
        assert app.controller.state.history_recording is False


async def test_a_history_chosen_after_a_switch_is_kept_under_that_instance(
    listed: None,
) -> None:
    save_tui_preferences(TuiPreferences(keep_history="off"))
    app = _apart(library_client(), _other_library(), refresh_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await _switch_to_nas(app, pilot)
        await _until(
            pilot,
            lambda: app.controller.state.history_recording is False,
        )

        await pilot.press(",", "down", "down", "down", "down", "right")
        await pilot.press("enter")

        await _until(pilot, history_path(NAS_HOST).exists)
        assert not history_path(HOST).exists()


def test_the_help_lists_the_instances_after_the_tabs() -> None:
    shell, _shown, _looked = _listed_shell(*_three())
    shell.press_key("?")

    lines = screen(shell).split("\n")

    def at(said: str) -> int:
        return next(row for row, line in enumerate(lines) if said in line)

    assert at("Instances") == at("Tab Before, After") + 1
    assert at("Instances") < at("Settings")


def test_the_instances_window_dims_the_top_bar_as_the_others_do() -> None:
    shell, _shown, _looked = _listed_shell(*_three()[:1])
    wait(shell, 1)

    def inks() -> list[list[object]]:
        frame = shell.draw(120, 36)
        return [
            [cell.ink for cell in frame.rows[row] if cell.glyph != " "]
            for row in (0, 1)
        ]

    lit = inks()
    shell.press_key("o")
    wait(shell, 1)

    assert shell.stage.window is not None
    for dimmed, before in zip(inks(), lit, strict=True):
        assert len(dimmed) == len(before)
        assert all(a != b for a, b in zip(dimmed, before, strict=True))


# -- a change and the instance it was read from --------------------------------


def _to_change(change: str) -> FakeQbitClient:
    """The library of `home`, with something `change` would alter."""
    if change == "undo":
        client = _live()
        _changed(client)
    else:
        client = _mixed()
    client.host = HOST  # type: ignore[attr-defined]
    return client


async def _about_to_send(
    app: CanvasApp, pilot: Pilot[None], change: str
) -> None:
    """The window of `change` on screen, read and ready for `enter`."""
    if change == "undo":
        await pilot.press("5", "u")
    else:
        await pilot.press("2", "ctrl+a", "a", *_CONFIRMED[change])
    await _until(pilot, lambda: _can_send(app))


def _can_send(app: CanvasApp) -> bool:
    """Whether `enter` sends what the window on screen says."""
    window = app.shell.stage.window
    if isinstance(window, UndoWindow | RemoveWindow):
        return window._ready()
    change = getattr(window, "change", None)
    return change is not None and change.ready


@pytest.mark.parametrize("how", ["closed", "open"])
@pytest.mark.parametrize(
    "change", ["pause", "category", "tags", "limits", "delete", "undo"]
)
async def test_a_change_read_before_a_switch_is_sent_to_no_instance(
    change: str, how: str, listed: None
) -> None:
    home, nas = _to_change(change), _other_library()
    app = _apart(home, nas)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await _about_to_send(app, pilot, change)
        home.calls.clear()
        # The send waits for its turn while the screen changes.
        with app.controller.requests_held_back():
            await pilot.press("enter")
            if how == "closed":
                await pilot.press("escape")
                await _switch_to_nas(app, pilot)
            else:
                app.show_instance("nas")
        await _until(pilot, lambda: "home: " in _screen(app))

    assert _mutations(home) == []
    assert _mutations(nas) == []


@pytest.mark.parametrize(
    ("change", "write", "said"),
    [
        ("pause", "torrents_pause", "home: Paused"),
        ("delete", "torrents_delete", "home: Deleted"),
        ("undo", "torrents_set_category", "home: Undone"),
    ],
)
async def test_what_came_of_a_change_follows_the_screen_with_its_instance(
    change: str, write: str, said: str, listed: None
) -> None:
    home, nas = _to_change(change), _other_library()
    answer, sent = threading.Event(), threading.Event()
    real = getattr(home, write)

    def slow(*args: Any, **kwargs: Any) -> Any:
        sent.set()
        answer.wait(30)
        return real(*args, **kwargs)

    app = _apart(home, nas)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await _about_to_send(app, pilot, change)
        setattr(home, write, slow)
        await pilot.press("enter")
        await _until(pilot, sent.is_set)

        await pilot.press("escape")
        await _switch_to_nas(app, pilot)
        answer.set()

        await _until(pilot, lambda: said in _screen(app))
    assert _mutations(nas) == []


async def test_a_torrent_change_is_recorded_under_the_instance_it_is_sent_to(
    listed: None,
) -> None:
    nas = _other_library()
    nas.host = NAS_HOST  # type: ignore[attr-defined]
    app = _apart(library_client(), nas)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await _switch_to_nas(app, pilot)
        await pilot.press("2")
        await _until(pilot, lambda: "example-8.iso" in _screen(app))
        await _about_to_send(app, pilot, "pause")

        await pilot.press("enter")

        await _until(pilot, lambda: bool(read_journal()))

    assert [entry.name for entry in read_journal()] == ["nas"]


# -- a connection made again ---------------------------------------------------


@pytest.mark.parametrize("change", ["pause", "delete"])
async def test_no_preview_is_taken_before_a_new_client_lists_the_library(
    change: str, listed: None
) -> None:
    first, second = _to_change(change), _to_change(change)
    clients = [first]
    app = CanvasApp(
        client_factory=lambda: clients[-1],
        connect=lambda name: (lambda: second, HOST),
        host=HOST,
        refresh_interval=60.0,
    )
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await pilot.press("2", "ctrl+a")
        clients.append(second)
        app.controller.apply_refresh_failure(QbitConnectionError("gone"))

        await pilot.press("a", *_CONFIRMED[change])
        await _until(
            pilot,
            lambda: (
                "the connection changed" in _screen(app) or _can_send(app)
            ),
        )
        assert "Not read: the connection changed" in _screen(app)
        # Under a window that cannot delete, `enter` is its Cancel.
        await pilot.press("enter")
        assert _mutations(second) == []

        # Once the new client has listed the library, it can be asked again.
        if app.shell.stage.window is not None:
            await pilot.press("escape")
        app._refresh_library()
        controller = app.controller
        await _until(
            pilot,
            lambda: (
                controller.listed_client_identity == controller.client_identity
            ),
        )
        await pilot.press("a", *_CONFIRMED[change])
        await _until(pilot, lambda: _can_send(app))

        async def answered() -> None:
            while not _mutations(second):
                await pilot.press("enter")
                await pilot.pause(0.05)

        await asyncio.wait_for(answered(), 60)


# -- after an internal error ---------------------------------------------------

#: The start of the refusal: a window wraps the rest.
_STOPPED = "The TUI stopped"


def _defect(result: object) -> None:
    raise RuntimeError("a defect")


async def test_an_internal_error_on_one_instance_stops_what_others_send(
    listed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, nas = library_client(), _other_library()
    app = _app(home, nas, refresh_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await _switch_to_nas(app, pilot)
        await pilot.press("2")
        await _until(pilot, lambda: "example-8.iso" in _screen(app))
        await pilot.press("o", "up", "enter")
        assert app.instance == "home"
        monkeypatch.setattr(app.controller, "apply_refresh_success", _defect)
        await _until(pilot, lambda: "Restart qbit-ops." in _screen(app))
        await _switch_to_nas(app, pilot)
        await _about_to_send(app, pilot, "pause")
        nas.calls.clear()

        async def answered() -> None:
            # `enter` is ignored until the window has been read.
            while not (_STOPPED in _screen(app) or _mutations(nas)):
                await pilot.press("enter")
                await pilot.pause(0.05)

        await asyncio.wait_for(answered(), 60)

        assert _mutations(nas) == []


async def test_no_connection_is_tried_after_an_internal_error(
    target: Path, server: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    _saved_home(target, _address(server))
    app = _saving_app([], _other_library())
    monkeypatch.setattr(app.controller, "apply_refresh_success", _defect)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: app.instances.value is not None)
        await _until(pilot, lambda: "Restart qbit-ops." in _screen(app))
        await pilot.press("2", "o", "+")
        app.canvas.post_message(events.Paste(_address(server)))
        await pilot.press("down", "a", "t", "t", "i", "c")
        await pilot.press("down", "down", "down")
        app.canvas.post_message(events.Paste(PASSWORD))
        await pilot.pause()

        await pilot.press("enter")

        await _until(
            pilot,
            lambda: _STOPPED in _screen(app) or app.instance == "attic",
        )
        assert _STOPPED in _screen(app)
    assert _LOGIN not in server.requests
    assert "attic" not in target.read_text()


# -- a command shown in a tracker window ---------------------------------------

#: An address the change journal cannot show.
_UNSHOWABLE = "https://delta!example/announce"


def _window_words(app: CanvasApp) -> str:
    """The words of the open window, its wrapped lines joined."""
    window = app.shell.stage.window
    if window is None:
        return ""
    lines = _screen(app).splitlines()
    left = min(zone.left for zone in window.zones)
    right = max(zone.right for zone in window.zones)
    inside = " ".join(line[left:right] for line in lines)
    return " ".join(re.sub("[│╭╮╰╯─]", " ", inside).split())


async def _ask_for(
    app: CanvasApp, pilot: Pilot[None], keys: tuple[str, ...], address: str
) -> None:
    """Open a change of the failing tracker, typed `address`."""
    await pilot.press("3")
    await _until(pilot, lambda: "bravo.example" in _screen(app))
    for key in keys:
        await pilot.press(key)
        await pilot.pause()
    await _until(pilot, lambda: app.shell.stage.window is not None)
    app.canvas.post_message(events.Paste(address))


@pytest.mark.parametrize(
    ("keys", "command"),
    [(("r",), "trackers replace"), (("a", "s"), "trackers add-if-present")],
    ids=["replace", "add"],
)
@pytest.mark.parametrize(
    ("address", "said"),
    [
        (NEW, "Choose one with {} --source-index."),
        (_UNSHOWABLE, "This host cannot be shown: use {}."),
    ],
    ids=["several-addresses", "unshowable-host"],
)
@pytest.mark.parametrize("name", ["home", "nas"])
async def test_a_command_shown_aims_the_instance_on_screen(
    name: str,
    address: str,
    said: str,
    keys: tuple[str, ...],
    command: str,
    listed: None,
) -> None:
    app = _app(client_of(_TWO_PATHS), client_of(_TWO_PATHS))
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        if name == "nas":
            await _switch_to_nas(app, pilot)

        await _ask_for(app, pilot, keys, address)

        # `home` is the default: its command names none.
        aimed = "" if name == "home" else " --instance nas"
        expected = said.format(command + aimed)
        await _until(pilot, lambda: expected in _window_words(app))


@pytest.mark.parametrize(
    ("address", "said"),
    [
        (NEW, "Choose one with trackers replace --instance home "),
        (_UNSHOWABLE, "use trackers replace --instance home."),
    ],
    ids=["several-addresses", "unshowable-host"],
)
async def test_a_command_shown_over_all_instances_names_one(
    address: str, said: str, listed: None
) -> None:
    app = _app(client_of(_TWO_PATHS), client_of(_TWO_PATHS))
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await pilot.press("o", "up", "enter")

        await _ask_for(app, pilot, ("r",), address)

        await _until(pilot, lambda: said in _window_words(app))


async def test_a_command_shown_for_a_part_not_sent_names_its_instance(
    listed: None,
) -> None:
    home, nas = client_of(), client_of()
    app = _app(home, nas)
    async with app.run_test(size=SIZE) as pilot:
        await _ready(app, pilot)
        await pilot.press("o", "up", "enter")
        await _ask_for(app, pilot, ("r",), NEW)
        sheet = app.shell.stage.window
        assert isinstance(sheet, AddressSheet)
        await _until(pilot, sheet.ready)
        # A second address appears on `nas` before the change is sent.
        nas.trackers_by_hash = client_of(_TWO_PATHS).trackers_by_hash

        async def answered() -> None:
            # `enter` is ignored until the window has been read.
            while "Several addresses" not in _window_words(app):
                await pilot.press("enter")
                await pilot.pause(0.05)

        await asyncio.wait_for(answered(), 60)

        assert (
            "On nas: Several addresses match. Choose one with "
            "trackers replace --instance nas --source-index."
            in _window_words(app)
        )

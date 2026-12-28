"""What a failed request says: a status, or that no answer came.

The real library talks to a fake server on a local port the system
picks, so the exception under test is the one the library raises: it
quotes the path it asked for, or the body the server answered.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
import qbittorrentapi
from typer.testing import CliRunner

from qbit_core.config import QbitConfig
from qbit_core.features.connection_setup import try_connection
from qbit_core.features.space import read_free_space
from qbit_core.features.torrent_import import _error_message
from qbit_core.qbit.client import (
    classify_recoverable_qbit_failure,
    create_qbit_client,
    failure_text,
)
from qbit_ops.cli.app import app
from qbit_ops.tui.app import QbitOpsTuiApp
from qbit_ops.tui.state import _classify_one_mutation_error
from qbit_ops.tui.widgets.status_bar import ConnectionBanner

# Stands for what must not be repeated: a path of the address, a body.
MARKER = "ZQXJ"
_KEY = "UNMISTAKABLE-CONNECTING-KEY"

# A status and a body; or the connection dropped, after the server stopped
# listening ("gone") or after a silence longer than the timeout ("slow").
Answer = tuple[int, str] | str
_SILENCE = 1.0


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    answer: Answer = "dropped"
    # What the two requests made while connecting get.
    login: tuple[int, str] = (200, "Ok.")
    version: tuple[int, str] = (200, "2.11.0")

    def stop_listening(self) -> None:
        self.shutdown()
        self.server_close()


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _reply(self, status: int, body: str) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie", "SID=fake; path=/")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body.encode())

    def do_HEAD(self) -> None:
        self._reply(200, "")

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.endswith("/auth/login"):
            self._reply(*self.server.login)
            return
        self._fail()

    def do_GET(self) -> None:
        if self.path.endswith("/app/webapiVersion"):
            self._reply(*self.server.version)
            return
        self._fail()

    def _fail(self) -> None:
        answer = self.server.answer
        if not isinstance(answer, str):
            self._reply(*answer)
            return
        if answer.startswith(("http://", "https://")):
            self.send_response(302)
            self.send_header("Location", answer)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if answer == "gone":
            self.server.stop_listening()
        elif answer == "slow":
            time.sleep(_SILENCE)
        self.close_connection = True


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Server]:
    """A qBittorrent that logs in, then fails every request."""
    fake = _Server(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=fake.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("QBIT_HOST", _address(fake))
    monkeypatch.delenv("QBIT_API_KEY", raising=False)
    try:
        yield fake
    finally:
        fake.shutdown()
        fake.server_close()


def _address(fake: _Server) -> str:
    return f"http://127.0.0.1:{fake.server_port}/{MARKER}"


def _raised(fake: _Server, *, timeout: float | None = None) -> Exception:
    client = create_qbit_client(
        QbitConfig(host=_address(fake), username="o", password="p"),
        request_timeout=timeout,
    )
    with pytest.raises(qbittorrentapi.APIError) as caught:
        client.torrents_info()
    return caught.value


_ANSWERS: dict[str, Answer] = {
    "dropped": "dropped",
    "gone": "gone",
    "500": (500, f"{MARKER} body"),
    "500 empty": (500, ""),
    "400": (400, f"{MARKER} body"),
    "404 empty": (404, ""),
    "409": (409, f"{MARKER} body"),
}


def _expected(fake: _Server, answer: Answer) -> str:
    if isinstance(answer, str):
        return "Unable to connect to qBittorrent at the address in QBIT_HOST."
    return f"qBittorrent answered with HTTP {answer[0]}."


@pytest.mark.parametrize("answer", _ANSWERS.values(), ids=_ANSWERS)
def test_a_failed_request_is_said_in_our_words(
    server: _Server, answer: Answer
) -> None:
    server.answer = answer

    error = _raised(server)

    expected = _expected(server, answer)
    assert failure_text(error) == expected
    failure = classify_recoverable_qbit_failure(error)
    assert failure is not None
    assert failure.message == expected
    # What the TUI shows for a failed action comes from the same place.
    mutation = _classify_one_mutation_error(error)
    assert mutation is not None
    assert mutation[1] == expected
    # And what an import reports for a refused batch.
    assert MARKER not in _error_message(error, 1)


@pytest.mark.parametrize("status", [404, 500, 502, 503])
@pytest.mark.parametrize("api_key", ["", _KEY], ids=["login", "key"])
async def test_an_http_error_while_connecting_is_said_by_its_code(
    server: _Server,
    monkeypatch: pytest.MonkeyPatch,
    api_key: str,
    status: int,
) -> None:
    """The login, or the version probe that stands for it with a key."""
    if api_key:
        monkeypatch.setenv("QBIT_API_KEY", api_key)
        server.version = (status, f"{MARKER} body")
    else:
        server.login = (status, f"{MARKER} body")
    expected = (
        f"qBittorrent at 127.0.0.1:{server.server_port} "
        f"answered with HTTP {status}."
    )
    config = QbitConfig(
        host=_address(server), username="o", password="p", api_key=api_key
    )

    # What `init` shows after its connection test.
    assert try_connection(config).detail == expected

    for command, exit_code in (
        (["torrents", "list"], 1),
        (["status"], 3),
        (["doctor", "--format", "json"], 2),
    ):
        result = CliRunner().invoke(app, command)
        assert expected in result.output
        assert result.exit_code == exit_code
        assert f"{MARKER} body" not in result.output

    tui = QbitOpsTuiApp(host=_address(server))
    async with tui.run_test(size=(200, 40)) as pilot:
        banner = tui.query_one("#banner", ConnectionBanner)
        deadline = time.monotonic() + 10
        # Not `wait_for_complete`, which raises the worker's own error.
        while expected not in str(banner.content):
            assert time.monotonic() < deadline, str(banner.content)
            await pilot.pause(0.01)


def test_a_redirected_request_names_the_setting_not_the_reached_address(
    server: _Server,
) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        elsewhere = taken.getsockname()[1]
    server.answer = f"https://127.0.0.1:{elsewhere}/api"

    error = _raised(server)

    assert str(elsewhere) in str(error)
    assert failure_text(error) == (
        "Unable to connect to qBittorrent at the address in QBIT_HOST."
    )


def test_the_library_exception_keeps_its_text_and_cause(
    server: _Server,
) -> None:
    server.answer = "gone"

    error = _raised(server)

    assert error.__context__ is not None
    assert f"{MARKER}/api" in str(error)


def test_an_answer_that_does_not_come_in_time_is_said_so(
    server: _Server,
) -> None:
    server.answer = "slow"

    error = _raised(server, timeout=_SILENCE / 4)

    assert failure_text(error) == (
        "No answer in time from qBittorrent at the address in QBIT_HOST."
    )


def test_a_page_given_for_the_default_save_path_is_not_listed_as_one(
    server: _Server,
) -> None:
    """The library hands the text of any answer over as the save path."""
    server.answer = (200, f"<html>{MARKER}</html>")
    client = create_qbit_client(
        QbitConfig(host=_address(server), username="o", password="p")
    )

    disks = read_free_space(
        client,
        [{"save_path": "/a"}],
        api_version="2.11.0",
        default_path_free=1,
    )

    assert [(disk.path, disk.free_bytes) for disk in disks] == [("/a", None)]


@pytest.mark.parametrize("answer", _ANSWERS.values(), ids=_ANSWERS)
@pytest.mark.parametrize(
    "command",
    [["torrents", "list"], ["status"], ["doctor", "--format", "json"]],
    ids=lambda command: command[-1],
)
def test_no_command_repeats_the_path_or_the_body(
    server: _Server, command: list[str], answer: Answer
) -> None:
    server.answer = answer

    result = CliRunner().invoke(app, command)

    if command[0] == "doctor":
        # Its checks that asked the server report the failure in `detail`.
        assert _expected(server, answer) in result.output
    else:
        assert result.exit_code != 0
    # `doctor` shows the configured address whole: that line is not a
    # failure text, so only the request path and the body count here.
    for quoted in (f"{MARKER}/api", f"{MARKER} body"):
        assert quoted not in result.output
    if command[0] != "doctor":
        assert _expected(server, answer) in result.output

"""A failed free space read keeps the session, on a server that wants it.

The real library talks to a fake qBittorrent on a local port the system
picks, which answers 403 to a request without the cookie of the last
login or the API key: the library sends a failed request again from a new
HTTP session, which a client that raises the error at once does not show.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs

import pytest
import requests
from qbittorrentapi import APIConnectionError
from typer.testing import CliRunner

from qbit_core.config import QbitConfig
from qbit_core.errors import QbitAuthenticationError
from qbit_core.features import status as status_features
from qbit_core.features.space import FREE_SPACE_SECONDS, read_free_space
from qbit_core.qbit.client import create_qbit_client
from qbit_ops.cli import error_boundary
from qbit_ops.cli.app import app
from qbit_ops.cli.commands import status as status_module
from qbit_ops.tui.state import TuiController

_KEY = "UNMISTAKABLE-SESSION-KEY"
# The timeout of a request the server stays silent on, until the test ends.
_TIMEOUT = 0.2
# Any other one: an answer a busy machine delays must not read as none.
_PATIENCE = 30.0

_DEFAULT = "/data"
_USED = ("/a", "/b", "/c")

# A status and a body; or no answer: the connection cut, or a silence.
Answer = tuple[int, str] | str

_ANSWERS: dict[str, Answer] = {
    "400": (400, "no"),
    "403": (403, "Forbidden"),
    "409": (409, "no"),
    "500": (500, "no"),
    "502": (502, "no"),
    "503": (503, "no"),
    "unreadable": (200, "<html>a page</html>"),
    "cut": "cut",
    "slow": "slow",
}
# No other request is owed after one of these: none was answered, a
# gateway's 502 and 503 included.
_UNANSWERED = ("502", "503", "cut", "slow")

# What fails: the default path request, or the free space of these paths.
_TARGETS: dict[str, tuple[str, ...]] = {
    "default": ("app/defaultSavePath",),
    "first": (_DEFAULT,),
    "middle": ("/b",),
    "last": ("/c",),
    "all": (_DEFAULT, *_USED),
}


def _torrents() -> dict[str, dict[str, Any]]:
    return {
        str(index)
        * 40: {
            "name": path,
            "state": "uploading",
            "save_path": path,
            "size": 1,
            "completed": 1,
            "progress": 1,
        }
        for index, path in enumerate(_USED, start=1)
    }


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.api_version = "2.16.0"
        self.failing: dict[str, Answer] = {}
        # The session ends on the next request for one of these.
        self.expiring: set[str] = set()
        # What a login after the first one gets, `None` for a new session.
        self.renewal: Answer | None = None
        self.session: str | None = None
        self.logins = 0
        # Requests refused for carrying no valid session or key.
        self.rebuffed: list[str] = []
        self.paths_asked: list[str] = []
        # Set when the test ends: a silent answer is given up then.
        self.over = threading.Event()


def _target(url: str, form: str) -> str:
    """What a request is about: its endpoint, or the path it asks of."""
    endpoint = url.partition("/api/v2/")[2].partition("?")[0]
    if endpoint == "app/getFreeSpaceAtPath":
        return parse_qs(form)["path"][0]
    return endpoint


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _reply(self, status: int, body: str, cookie: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        if cookie:
            self.send_header("Set-Cookie", f"SID={cookie}; path=/")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body.encode())

    def do_HEAD(self) -> None:
        self._reply(200, "")

    def do_GET(self) -> None:
        self._serve("")

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        self._serve(self.rfile.read(length).decode())

    def _serve(self, form: str) -> None:
        server = self.server
        endpoint = self.path.partition("/api/v2/")[2].partition("?")[0]
        if endpoint == "auth/login":
            server.logins += 1
            if server.logins > 1 and server.renewal is not None:
                self._fail(server.renewal)
                return
            server.session = f"session-{server.logins}"
            self._reply(200, "Ok.", server.session)
            return
        target = _target(self.path, form)
        if target in server.expiring:
            server.expiring.discard(target)
            server.session = None
        if not self._allowed():
            server.rebuffed.append(target)
            self._reply(403, "Forbidden")
            return
        if endpoint == "app/getFreeSpaceAtPath":
            server.paths_asked.append(target)
        failure = server.failing.get(target)
        if failure is None:
            self._reply(200, self._body(endpoint))
        else:
            self._fail(failure)

    def _fail(self, failure: Answer) -> None:
        if isinstance(failure, tuple):
            self._reply(*failure)
            return
        if failure == "slow":
            # Not `time.sleep`, which a watch test replaces.
            self.server.over.wait(_PATIENCE)
        self.close_connection = True

    def _allowed(self) -> bool:
        if self.headers.get("Authorization") == f"Bearer {_KEY}":
            return True
        cookie = f"SID={self.server.session}"
        return self.server.session is not None and cookie in (
            self.headers.get("Cookie") or ""
        )

    def _body(self, endpoint: str) -> str:
        torrents = _torrents()
        bodies = {
            "app/version": "v5.3.0",
            "app/webapiVersion": self.server.api_version,
            "app/defaultSavePath": _DEFAULT,
            "app/getFreeSpaceAtPath": "1000",
            "torrents/trackers": json.dumps(
                [{"url": "https://tracker.example/announce", "status": 2}]
            ),
            "transfer/info": '{"dl_info_speed": 0, "up_info_speed": 0}',
            "torrents/info": json.dumps(
                [{"hash": key, **row} for key, row in torrents.items()]
            ),
            "sync/maindata": json.dumps(
                {
                    "rid": 1,
                    "full_update": True,
                    "torrents": torrents,
                    "server_state": {"free_space_on_disk": 5000},
                }
            ),
        }
        return bodies[endpoint]


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Server]:
    fake = _Server()
    thread = threading.Thread(
        target=fake.serve_forever, args=(0.01,), daemon=True
    )
    thread.start()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("QBIT_HOST", f"http://127.0.0.1:{fake.server_port}")
    monkeypatch.delenv("QBIT_API_KEY", raising=False)
    create = error_boundary.create_qbit_client

    def create_patient(*args: Any, **kwargs: Any) -> Any:
        kwargs["request_timeout"] = _PATIENCE
        return create(*args, **kwargs)

    send = requests.Session.send

    def send_timed(session: Any, request: Any, **kwargs: Any) -> Any:
        about = _target(request.url, request.body or "")
        if fake.failing.get(about) == "slow":
            kwargs["timeout"] = _TIMEOUT
        return send(session, request, **kwargs)

    monkeypatch.setattr(error_boundary, "create_qbit_client", create_patient)
    monkeypatch.setattr(requests.Session, "send", send_timed)
    try:
        yield fake
    finally:
        fake.over.set()
        fake.shutdown()
        fake.server_close()


@pytest.fixture(params=["password", "key"])
def auth(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    if request.param == "key":
        monkeypatch.setenv("QBIT_API_KEY", _KEY)
    return request.param


def _status() -> tuple[int, dict[str, Any]]:
    result = CliRunner().invoke(app, ["status", "--format", "json"])
    return result.exit_code, json.loads(result.stdout)


def _disks(payload: dict[str, Any]) -> list[tuple[str, int | None]]:
    return [(d["save_path"], d["free_bytes"]) for d in payload["disks"]]


def _expected(
    api_version: str, answer: str, target: str
) -> tuple[list[tuple[str, int | None]], list[str]]:
    """The disks a report shows, and the paths whose free space is asked."""
    failed = _TARGETS[target]
    listed: list[str] = list(_USED)
    if target != "default":
        listed.insert(0, _DEFAULT)
    if api_version < "2.15.2":
        return [(path, None) for path in listed], []
    disks: list[tuple[str, int | None]] = []
    asked: list[str] = []
    answering = not (target == "default" and answer in _UNANSWERED)
    for path in listed:
        free = None
        if answering:
            asked.append(path)
            if path not in failed:
                free = 1000
            elif answer in _UNANSWERED:
                answering = False
        disks.append((path, free))
    return disks, asked


@pytest.mark.parametrize(
    ("api_version", "target"),
    [("2.15.1", "default"), *(("2.16.0", target) for target in _TARGETS)],
)
@pytest.mark.parametrize("answer", _ANSWERS)
def test_a_failed_read_costs_its_own_figure_and_keeps_the_session(
    server: _Server, auth: str, answer: str, api_version: str, target: str
) -> None:
    server.api_version = api_version
    server.failing = dict.fromkeys(_TARGETS[target], _ANSWERS[answer])

    code, payload = _status()

    alerts = [alert["code"] for alert in payload["alerts"]]
    logins = 1 if auth == "password" else 0
    if answer == "403":
        # A refusal that a new login does not lift is still said.
        assert (code, alerts) == (3, ["authentication_failed"])
        assert server.logins == 2 * logins
        return
    disks, asked = _expected(api_version, answer, target)
    assert (code, alerts) == (0, [])
    assert payload["transfers"]["total"] == len(_USED)
    assert _disks(payload) == disks
    assert server.paths_asked == asked
    assert (server.logins, server.rebuffed) == (logins, [])


def _watch(
    monkeypatch: pytest.MonkeyPatch, interval: float
) -> list[dict[str, Any]]:
    """Three cycles, long enough apart for each to read the disks."""
    cycles = []
    clock = SimpleNamespace(monotonic=lambda: len(cycles) * FREE_SPACE_SECONDS)
    monkeypatch.setattr(status_features, "time", clock)

    def sleep(seconds: float) -> None:
        cycles.append(seconds)
        if len(cycles) >= 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(status_module.time, "sleep", sleep)
    result = CliRunner().invoke(
        app,
        [
            "status",
            "--watch",
            "--format",
            "jsonl",
            "--interval",
            str(interval),
        ],
    )
    return [json.loads(line) for line in result.stdout.splitlines()]


@pytest.mark.parametrize("interval", [5.0, 60.0])
@pytest.mark.parametrize("target", ["default", "middle"])
@pytest.mark.parametrize("answer", ["500", "503", "cut", "slow"])
def test_watch_keeps_one_session_over_a_failed_read(
    server: _Server,
    auth: str,
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
    target: str,
    interval: float,
) -> None:
    server.failing = dict.fromkeys(_TARGETS[target], _ANSWERS[answer])

    cycles = _watch(monkeypatch, interval)

    disks, asked = _expected("2.16.0", answer, target)
    assert [
        (c["connection"]["connected"], c["transfers"]["total"], _disks(c))
        for c in cycles
    ] == [(True, len(_USED), disks)] * 3
    assert server.paths_asked == asked * 3
    assert server.logins == (1 if auth == "password" else 0)
    assert server.rebuffed == []


@pytest.mark.parametrize("expiring", ["app/defaultSavePath", "/b"])
def test_an_expired_session_is_renewed(server: _Server, expiring: str) -> None:
    server.expiring = {expiring}

    code, payload = _status()

    assert (code, payload["alerts"]) == (0, [])
    assert _disks(payload) == [(path, 1000) for path in (_DEFAULT, *_USED)]
    assert server.logins == 2
    assert server.rebuffed == [expiring]


@pytest.mark.parametrize(
    "refusal", [(401, ""), (200, "Fails."), (403, "")], ids=str
)
@pytest.mark.parametrize("expiring", ["app/defaultSavePath", "/b"])
def test_a_login_refused_on_renewal_is_said(
    server: _Server, expiring: str, refusal: tuple[int, str]
) -> None:
    server.expiring = {expiring}
    server.renewal = refusal

    code, payload = _status()

    assert code == 3
    assert [a["code"] for a in payload["alerts"]] == ["authentication_failed"]
    assert server.logins == 2
    assert server.rebuffed == [expiring]


@pytest.mark.parametrize("expiring", ["app/defaultSavePath", "/b"])
@pytest.mark.parametrize("answer", ["400", "409", "500", "502", "503", "cut"])
def test_a_login_that_fails_on_renewal_is_the_last_one_tried(
    server: _Server, answer: str, expiring: str
) -> None:
    """Each path left would cost another login: the reads end there."""
    server.expiring = {expiring}
    server.renewal = _ANSWERS[answer]

    code, payload = _status()

    assert (code, payload["alerts"]) == (0, [])
    read = {_DEFAULT: 1000, "/a": 1000} if expiring == "/b" else {}
    # Without the default path, only the paths in use are listed.
    listed = (_DEFAULT, *_USED) if expiring == "/b" else _USED
    assert _disks(payload) == [(path, read.get(path)) for path in listed]
    assert server.logins == 2


@pytest.mark.tui
@pytest.mark.parametrize("expiring", ["app/defaultSavePath", "/b"])
@pytest.mark.parametrize("answer", ["500", "503", "cut", "403"])
def test_a_login_that_fails_on_renewal_is_the_last_one_of_the_tui(
    server: _Server, answer: str, expiring: str
) -> None:
    controller = TuiController(client_factory=lambda: _client(server))
    controller.refresh()
    server.expiring = {expiring}
    server.renewal = _ANSWERS[answer]

    with suppress(QbitAuthenticationError):
        controller.collect_free_space()

    assert (server.logins, server.rebuffed) == (2, [expiring])


@pytest.mark.parametrize(
    "argv",
    [
        ["trackers", "status"],
        ["trackers", "list"],
        ["explain", "tracker", "--tracker", "tracker.example"],
    ],
    ids=" ".join,
)
def test_a_login_that_fails_on_renewal_stops_the_tracker_lookups(
    server: _Server, argv: list[str]
) -> None:
    """Each torrent left would cost another login."""
    server.api_version = "2.11.3"
    server.expiring = {"torrents/trackers"}
    server.renewal = _ANSWERS["500"]

    CliRunner().invoke(app, [*argv, "--format", "json"])

    # The library asks a lookup twice: two logins, those of the first one.
    assert (server.logins, server.rebuffed) == (3, ["torrents/trackers"])


@pytest.mark.parametrize(
    ("answer", "detail"),
    [
        ("500", "qBittorrent answered with HTTP 500."),
        ("503", "qBittorrent answered with HTTP 503."),
        (
            "cut",
            "Unable to connect to qBittorrent at the address in QBIT_HOST.",
        ),
        (
            "slow",
            "No answer in time from qBittorrent at the address in QBIT_HOST.",
        ),
    ],
)
def test_doctor_says_what_the_engine_load_read_got(
    server: _Server, answer: str, detail: str
) -> None:
    server.failing = {"sync/maindata": _ANSWERS[answer]}

    result = CliRunner().invoke(app, ["doctor", "--format", "json"])

    checks = {c["code"]: c for c in json.loads(result.stdout)["checks"]}
    load = checks["RUNTIME004"]
    assert (load["status"], load["detail"]) == ("fail", detail)
    assert (server.logins, server.rebuffed) == (1, [])


def _client(server: _Server) -> Any:
    host = f"http://127.0.0.1:{server.server_port}"
    return create_qbit_client(QbitConfig(host=host, username="o", password="p"))


def _read(client: Any, *used: str) -> list[tuple[str, int | None]]:
    disks = read_free_space(
        client,
        [{"save_path": path} for path in used],
        api_version="2.16.0",
        default_path_free=None,
    )
    return [(disk.path, disk.free_bytes) for disk in disks]


@pytest.mark.parametrize("lost", ["session", "server"])
def test_the_api_version_is_asked_again_on_a_new_connection(
    server: _Server, lost: str
) -> None:
    client = _client(server)
    assert client.app_web_api_version() == "2.16.0"
    server.api_version = "2.17.0"
    assert client.app_web_api_version() == "2.16.0"

    if lost == "session":
        server.expiring = {"transfer/info"}
        client.transfer_info()
    else:
        server.failing = {"transfer/info": "cut"}
        with pytest.raises(APIConnectionError):
            client.transfer_info()

    assert client.app_web_api_version() == "2.17.0"


def test_a_version_asked_again_with_its_session_is_not_an_old_one(
    server: _Server,
) -> None:
    client = _client(server)
    server.expiring = {"app/webapiVersion"}

    assert client.app_web_api_version() == "2.16.0"
    server.api_version = "2.17.0"
    assert client.app_web_api_version() == "2.17.0"


def test_a_path_that_cannot_be_sent_costs_its_own_figure(
    server: _Server,
) -> None:
    unencodable = "/a\udcff"

    disks = _read(_client(server), unencodable, "/b")

    assert disks == [(_DEFAULT, 1000), (unencodable, None), ("/b", 1000)]


def test_a_defect_under_the_request_is_raised(
    server: _Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client(server)
    send = requests.Session.request

    def broken(
        session: requests.Session, method: str, url: str, **kwargs: Any
    ) -> Any:
        if "getFreeSpaceAtPath" in url:
            raise TypeError("a defect")
        return send(session, method, url, **kwargs)

    monkeypatch.setattr(requests.Session, "request", broken)

    with pytest.raises(TypeError):
        _read(client, "/a")

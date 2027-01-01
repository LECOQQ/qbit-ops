"""Characterize `qbit_core.qbit.client.create_qbit_client`, the single place
that constructs a `qbittorrentapi.Client` and classifies its login
exceptions. It takes an explicit `QbitConfig`; loading configuration
from the environment is `qbit_ops.app_services.create_qbit_client`'s job
(see `tests/test_app_services.py`), never this boundary's.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import ipaddress
import json
import os
import socket
import ssl
import threading
import time
import traceback
import warnings
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi
import requests
import typer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from packaging.version import InvalidVersion
from requests.adapters import BaseAdapter, HTTPAdapter
from requests.exceptions import InvalidURL
from requests.models import Response
from requests.utils import select_proxy
from typer.testing import CliRunner
from urllib3.exceptions import LocationValueError, ProtocolError
from urllib3.util import connection as urllib3_connection
from urllib3.util import parse_url

from qbit_core.config import (
    HOST_VARIABLE,
    PASSWORD_VARIABLE,
    USER_VARIABLE,
    QbitConfig,
)
from qbit_core.errors import (
    ErrorCategory,
    InvalidInputError,
    QbitAuthenticationError,
    QbitBannedError,
    QbitConnectionError,
)
from qbit_core.features.backup import (
    apply_backup_restore,
    plan_backup_restore,
)
from qbit_core.features.trackers import sanitize_tracker_text
from qbit_core.qbit.client import (
    UNENCODABLE_VALUE_MESSAGE,
    UNREADABLE_ANSWER_MESSAGE,
    _blank_login_error,
    _connection_failure,
    _masking_hook,
    _own_route,
    _RedirectGuard,
    _RedirectRefused,
    _refuse_unreadable_answer,
    classify_recoverable_qbit_failure,
    create_qbit_client,
    failure_motif,
    failure_text,
    is_qbit_error,
    is_refused_login,
    is_unreadable_answer,
)
from qbit_ops.app_services import collect_tui_refresh
from qbit_ops.cli import error_boundary
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import (
    DoctorExitCode,
    ExitCode,
    StatusExitCode,
)
from qbit_ops.config import (
    ConfigError,
    _forget_project_env_history,
    load_qbit_config,
)
from qbit_ops.tui.state import ConnectionState, TuiController
from tests.fake_web_api import fake_web_api
from tests.support import all_imported_modules

_CONFIG = QbitConfig(
    host="http://qbit.example:8080", username="someone", password="s3cret"
)
# What every client is built with, besides the timeout: the whole of it,
# so a stray `verify=False` added next to the hook is seen.
_GUARD_ARGS = {
    "hooks": {
        "response": [
            _blank_login_error,
            _RedirectGuard(),
            _refuse_unreadable_answer,
        ]
    }
}


@pytest.fixture(autouse=True)
def _no_mcp_refusal_left_over(monkeypatch: pytest.MonkeyPatch) -> None:
    """The MCP server keeps a refused login for the life of the process."""
    with contextlib.suppress(ImportError):  # the `mcp` extra is optional
        import qbit_ops.mcp.server as server

        monkeypatch.setattr(server, "_refused_login", None)


class _FakeClient:
    """Minimal stand-in for `qbittorrentapi.Client` construction only."""

    def __init__(
        self, *, host: str, username: str, password: str, **_: Any
    ) -> None:
        self.host = host
        self.username = username
        self.password = password
        self.auth_log_in_calls = 0

    def auth_log_in(self) -> None:
        self.auth_log_in_calls += 1


def test_create_qbit_client_passes_configuration_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Configuration values reach `qbittorrentapi.Client` unmodified."""
    calls: list[dict[str, Any]] = []

    def _fake_client(
        *, host: str, username: str, password: str, **_: Any
    ) -> _FakeClient:
        calls.append({"host": host, "username": username, "password": password})
        return _FakeClient(host=host, username=username, password=password)

    monkeypatch.setattr("qbittorrentapi.Client", _fake_client)

    client = create_qbit_client(_CONFIG)

    assert calls == [
        {
            "host": "http://qbit.example:8080",
            "username": "someone",
            "password": "s3cret",
        }
    ]
    assert client.auth_log_in_calls == 1


def test_create_qbit_client_classifies_login_failed_as_authentication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`qbittorrentapi.LoginFailed` becomes `QbitAuthenticationError`."""

    class _RaisingClient(_FakeClient):
        def auth_log_in(self) -> None:
            raise qbittorrentapi.LoginFailed("bad credentials")

    monkeypatch.setattr("qbittorrentapi.Client", _RaisingClient)

    with pytest.raises(QbitAuthenticationError):
        create_qbit_client(_CONFIG)


def test_create_qbit_client_classifies_connection_error_as_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`qbittorrentapi.APIConnectionError` becomes `QbitConnectionError`."""

    class _RaisingClient(_FakeClient):
        def auth_log_in(self) -> None:
            raise qbittorrentapi.APIConnectionError("unreachable")

    monkeypatch.setattr("qbittorrentapi.Client", _RaisingClient)

    with pytest.raises(QbitConnectionError):
        create_qbit_client(_CONFIG)


_SECRET = "UNMISTAKABLE-host-secret"


@pytest.mark.parametrize(
    ("host", "shown"),
    [
        ("http://qbit.example:8080", "qbit.example:8080"),
        ("qbit.example", "qbit.example"),
        (f"https://someone:{_SECRET}@qbit.example:8080", "qbit.example:8080"),
        (f"someone:{_SECRET}@qbit.example:8080/sub", "qbit.example:8080"),
        (f"http://someone:p%40{_SECRET}@qbit.example", "qbit.example"),
        (f"http://qbit.example:8080/{_SECRET}", "qbit.example:8080"),
        (f"http://qbit.example?passkey={_SECRET}", "qbit.example"),
        (f"http://qbit.example#{_SECRET}", "qbit.example"),
        (f"http://qbit.example\\{_SECRET}", "qbit.example"),
        ("http://[::1]:8080", "[::1]:8080"),
        (f"http://{_SECRET}@[fe80::1%25eth0]:80", "[fe80::1%25eth0]:80"),
        # A "://" further in is not the end of a scheme.
        (f"127.0.0.1:1/auth://{_SECRET}", "127.0.0.1:1"),
        (f"127.0.0.1:1/?next=http://{_SECRET}", "127.0.0.1:1"),
        (f"someone:{_SECRET}@127.0.0.1:1/?t=x://{_SECRET}", "127.0.0.1:1"),
        (f"qbit.example#x://{_SECRET}", "qbit.example"),
        (f"qbit.example\\x://{_SECRET}", "qbit.example"),
        ("HTTP://qbit.example", "qbit.example"),
        # A host named like a scheme, behind a real one.
        ("http://http:8080", "http:8080"),
        # Forms that cannot be split safely name the setting instead.
        (f"127.0.0.1://{_SECRET}", None),
        (f"//someone:{_SECRET}@qbit.example", None),
        (f"http://someone%3A{_SECRET}%40qbit.example", None),
        (f"http://someone:{_SECRET}/x@qbit.example", None),
        (f"http://someone:12?{_SECRET}@qbit.example", None),
        (f"http://qbit.example/?user={_SECRET}@x", None),
        (f"http://someone {_SECRET}", None),
        (f"http://someone:{_SECRET}", None),
        # The library reads no other scheme: the word before "://" is the
        # host it would reach, not what follows.
        ("h.test://qbit.example", None),
        ("ftp://qbit.example", None),
        (f"someone://{_SECRET}@qbit.example", None),
        (f"https:someone:{_SECRET}@qbit.example", None),
        (f"http://someone:1/{_SECRET}\uff20qbit.example", None),
    ],
    # Ids built from the addresses would reach the test cache, where the
    # repository's secret scan reads one of them as a passkey.
    ids=[
        "plain",
        "no-scheme",
        "userinfo",
        "userinfo-no-scheme-with-path",
        "percent-in-password",
        "path",
        "query",
        "fragment",
        "backslash",
        "ipv6",
        "ipv6-zone-with-userinfo",
        "url-in-path",
        "url-in-query",
        "url-in-query-with-userinfo",
        "url-in-fragment",
        "url-after-backslash",
        "uppercase-scheme",
        "host-named-like-a-scheme",
        "url-after-address",
        "double-slash-with-userinfo",
        "encoded-userinfo",
        "slash-in-password",
        "question-mark-in-password",
        "at-sign-in-query",
        "space",
        "secret-as-port",
        "dotted-scheme",
        "ftp-scheme",
        "other-scheme-with-userinfo",
        "scheme-without-slashes",
        "fullwidth-at-after-slash",
    ],
)
def test_connection_error_names_the_host_tried_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch, host: str, shown: str | None
) -> None:
    class _RaisingClient(_FakeClient):
        def __init__(
            self, *, host: str, username: str, password: str, **_: Any
        ) -> None:
            super().__init__(host=host, username=username, password=password)

        def auth_log_in(self) -> None:
            # The library's own text copies the whole address.
            raise qbittorrentapi.APIConnectionError(f"failed: {self.host}")

    monkeypatch.setattr("qbittorrentapi.Client", _RaisingClient)

    with pytest.raises(QbitConnectionError) as raised:
        create_qbit_client(
            QbitConfig(host=host, username="someone", password="other")
        )

    message = str(raised.value)
    assert "UNMISTAKABLE" not in message
    assert "someone" not in message
    if shown is None:
        assert "QBIT_HOST" in message
        assert "qbit.example" not in message
    else:
        assert message.endswith(f" {shown}.")


@pytest.mark.parametrize("failure", ["ConnectTimeout", "ReadTimeout"])
def test_a_timeout_reads_differently_from_a_refusal(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    messages = []
    for name in ("ConnectionError", failure):
        error = getattr(requests.exceptions, name)

        def _request(*_: Any, error: type[Exception] = error, **__: Any) -> Any:
            raise error("no answer")

        monkeypatch.setattr("requests.Session.request", _request)
        with pytest.raises(QbitConnectionError) as raised:
            create_qbit_client(
                QbitConfig("http://127.0.0.1:1", "someone", "other")
            )
        messages.append(str(raised.value))

    refused, timed_out = messages
    assert refused != timed_out
    assert "127.0.0.1:1" in refused and "127.0.0.1:1" in timed_out


_DEFECTS = [TypeError, AttributeError, KeyError, RuntimeError, AssertionError]


@pytest.mark.parametrize("defect", _DEFECTS)
def test_a_programming_error_at_login_is_raised_as_itself(
    monkeypatch: pytest.MonkeyPatch, defect: type[Exception]
) -> None:
    class _RaisingClient(_FakeClient):
        def auth_log_in(self) -> None:
            raise defect("boom")

    monkeypatch.setattr("qbittorrentapi.Client", _RaisingClient)

    with pytest.raises(defect) as raised:
        create_qbit_client(_CONFIG)

    # `QbitConnectionError` is itself a `RuntimeError`.
    assert type(raised.value) is defect


@pytest.mark.parametrize("api_key", [None, "qbt_UNMISTAKABLEFAKEKEY0000000000"])
@pytest.mark.parametrize("defect", _DEFECTS)
def test_a_programming_error_under_a_request_is_not_a_connection_failure(
    monkeypatch: pytest.MonkeyPatch,
    defect: type[Exception],
    api_key: str | None,
) -> None:
    """The library reports it as a connection error: the client undoes it."""

    def _request(*_: Any, **__: Any) -> Any:
        raise defect("boom")

    monkeypatch.setattr("requests.Session.request", _request)

    with pytest.raises(defect) as raised:
        create_qbit_client(
            QbitConfig("http://127.0.0.1:1", "someone", "other", api_key or "")
        )

    assert type(raised.value) is defect


@pytest.mark.parametrize(
    "failure",
    [
        requests.exceptions.ConnectionError,
        requests.exceptions.ConnectTimeout,
        requests.exceptions.ReadTimeout,
        requests.exceptions.SSLError,
        requests.exceptions.ProxyError,
        requests.exceptions.TooManyRedirects,
        requests.exceptions.ChunkedEncodingError,
        OSError,
    ],
)
def test_a_transport_failure_under_a_request_is_a_connection_error(
    monkeypatch: pytest.MonkeyPatch, failure: type[Exception]
) -> None:
    def _request(*_: Any, **__: Any) -> Any:
        raise failure("boom")

    monkeypatch.setattr("requests.Session.request", _request)

    with pytest.raises(QbitConnectionError):
        create_qbit_client(QbitConfig("http://127.0.0.1:1", "someone", "other"))


@pytest.mark.parametrize(
    "failure",
    [
        qbittorrentapi.APIError,
        qbittorrentapi.HTTP500Error,
        qbittorrentapi.UnsupportedQbittorrentVersion,
        OSError,
    ],
)
def test_a_library_or_system_error_at_login_is_a_connection_error(
    monkeypatch: pytest.MonkeyPatch, failure: type[Exception]
) -> None:
    class _RaisingClient(_FakeClient):
        def auth_log_in(self) -> None:
            raise failure("boom")

    monkeypatch.setattr("qbittorrentapi.Client", _RaisingClient)

    with pytest.raises(QbitConnectionError):
        create_qbit_client(_CONFIG)


@pytest.mark.parametrize(
    "host",
    [
        "http://[",
        "[::1",
        "http://127.0.0.1:abc",
        "http://127.0.0.1:99999",
        "http://",
        "http://a b",
        "http://a..example",
        "http://::1:1",
        "http://.example.invalid",
        "http://*.invalid",
        "http://é..invalid",
        "http://" + "a" * 64 + ".invalid",
        "http:127.0.0.1:1",
        " http://127.0.0.1:1",
    ],
)
def test_a_malformed_address_asks_to_check_the_setting(host: str) -> None:
    with pytest.raises(
        QbitConnectionError, match="as the address of qBittorrent"
    ) as raised:
        create_qbit_client(
            QbitConfig(host, "someone", "other"), request_timeout=0.3
        )

    failure = classify_recoverable_qbit_failure(raised.value)
    assert failure is not None
    assert failure.code == "configuration_invalid"


_PROXY_VARIABLES = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")


def _set_proxy(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    for name in _PROXY_VARIABLES:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv(variable, value)


@pytest.mark.parametrize(
    "proxy",
    [
        "http://[",
        "http://127.0.0.1:abc",
        "http://",
        "ftp://127.0.0.1:1",
        "socks5://127.0.0.1:1",
        f"someone:{_SECRET}@",
        f"http://someone:{_SECRET}@",
        f"socks5://someone:{_SECRET}@",
        f"http://{_SECRET}@",
        "http://:@",
    ],
    ids=[
        "open-bracket",
        "bad-port",
        "no-host",
        "unknown-scheme",
        "socks-without-support",
        "userinfo-no-scheme",
        "userinfo-no-host",
        "socks-userinfo-no-host",
        "user-only-no-host",
        "empty-userinfo-no-host",
    ],
)
@pytest.mark.parametrize(
    ("variable", "host"),
    [
        ("HTTP_PROXY", "http://127.0.0.1:1"),
        ("HTTP_PROXY", "127.0.0.1:1"),
        ("HTTP_PROXY", "//127.0.0.1:1"),
        ("HTTPS_PROXY", "https://127.0.0.1:1"),
        ("ALL_PROXY", "https://127.0.0.1:1"),
    ],
    ids=["http", "no-scheme", "double-slash", "https", "all"],
)
def test_a_proxy_that_cannot_be_used_is_a_connection_failure(
    monkeypatch: pytest.MonkeyPatch, variable: str, host: str, proxy: str
) -> None:
    """The address reads: the failure is not the setting's."""
    _set_proxy(monkeypatch, variable, proxy)

    error = _refusal(QbitConfig(host, "someone", "other"))

    assert type(error) is QbitConnectionError
    # A `//` head is not split: the setting is named instead.
    shown = "the address in QBIT_HOST" if host[0] == "/" else "127.0.0.1:1"
    assert str(error) == f"Unable to connect to qBittorrent at {shown}."
    failure = classify_recoverable_qbit_failure(error)
    assert failure is not None
    assert failure.code == "qbittorrent_unavailable"
    trace = "".join(traceback.format_exception(error))
    assert "UNMISTAKABLE" not in trace


def test_a_programming_error_behind_a_working_proxy_stays_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_proxy(monkeypatch, "HTTP_PROXY", "http://someone:pw@127.0.0.1:2")

    def _request(*_: Any, **__: Any) -> Any:
        raise TypeError("boom")

    monkeypatch.setattr("requests.Session.request", _request)

    with pytest.raises(TypeError):
        create_qbit_client(QbitConfig("http://127.0.0.1:1", "someone", "x"))


@pytest.mark.parametrize("location", ["http://[", "http://127.0.0.1:abc"])
def test_an_unreadable_redirect_is_not_a_bad_address(
    login_server: _LoginServer, location: str
) -> None:
    login_server.status = 302
    login_server.location = location

    error = _refusal(login_server.config)

    assert type(error) is QbitConnectionError
    assert str(error) == (
        "qBittorrent answered with a redirect that cannot be read; it is "
        "refused. Check QBIT_HOST."
    )
    failure = classify_recoverable_qbit_failure(error)
    assert failure is not None
    assert failure.code == "qbittorrent_unavailable"


def test_importing_qbit_client_module_creates_no_client() -> None:
    """Importing the boundary module must never construct or connect a client.

    Runs in a fresh subprocess so no other test's import of
    `qbit_core.qbit.client` (already cached in this process's
    `sys.modules`) can hide a real side effect.
    """
    import subprocess
    import sys

    script = (
        "import qbittorrentapi\n"
        "calls = []\n"
        "qbittorrentapi.Client = lambda *a, **k: calls.append((a, k))\n"
        "import qbit_core.qbit.client\n"
        "assert calls == [], calls\n"
        "print('ok')\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True
    )

    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_create_qbit_client_makes_no_extra_api_call_beyond_auth_log_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Client construction performs exactly one call: `auth_log_in()`.
    No version/API-version request is made during construction."""
    calls: list[str] = []

    class _TrackingClient(_FakeClient):
        def auth_log_in(self) -> None:
            calls.append("auth_log_in")

        def __getattr__(self, name: str) -> Any:
            calls.append(name)
            raise AssertionError(f"unexpected call to {name!r}")

    monkeypatch.setattr("qbittorrentapi.Client", _TrackingClient)

    create_qbit_client(_CONFIG)

    assert calls == ["auth_log_in"]


# --- is_qbit_error: the boundary-owned predicate error_boundary delegates to


def test_is_qbit_error_true_for_api_error() -> None:
    assert is_qbit_error(qbittorrentapi.APIError("boom")) is True


def test_is_qbit_error_true_for_api_error_subclass() -> None:
    """`LoginFailed`/`APIConnectionError` are themselves `APIError`
    subclasses."""
    assert is_qbit_error(qbittorrentapi.LoginFailed("boom")) is True
    assert is_qbit_error(qbittorrentapi.APIConnectionError("boom")) is True


def test_is_qbit_error_false_for_unrelated_exceptions() -> None:
    """An internal programming defect must never be mistaken for a
    qBittorrent error."""
    assert is_qbit_error(RuntimeError("bug")) is False
    assert is_qbit_error(TypeError("bug")) is False
    assert is_qbit_error(ValueError("bug")) is False


def test_is_qbit_error_false_for_bare_os_error() -> None:
    """`OSError` is handled by its own `except` clause in `error_boundary`,
    not this predicate."""
    assert is_qbit_error(OSError("connection reset")) is False


def test_error_boundary_module_no_longer_imports_qbittorrentapi_directly() -> (
    None
):
    """`qbit_ops.cli.error_boundary` must not import `qbittorrentapi` at all --
    it reaches its exception type only indirectly, through
    `qbit_core.qbit.client.is_qbit_error`."""
    from pathlib import Path

    import qbit_ops.cli.error_boundary

    source = Path(qbit_ops.cli.error_boundary.__file__).read_text(
        encoding="utf-8"
    )
    imported_modules = all_imported_modules(source)

    assert not any(
        module == "qbittorrentapi" or module.startswith("qbittorrentapi.")
        for module in imported_modules
    )


def test_request_timeout_is_forwarded_as_requests_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[dict[str, Any]] = []

    def _fake_client(**kwargs: Any) -> _FakeClient:
        received.append(kwargs)
        return _FakeClient(
            host=kwargs["host"],
            username=kwargs["username"],
            password=kwargs["password"],
        )

    monkeypatch.setattr("qbittorrentapi.Client", _fake_client)

    create_qbit_client(_CONFIG, request_timeout=7.5)
    create_qbit_client(_CONFIG)

    assert received[0]["REQUESTS_ARGS"] == {"timeout": 7.5, **_GUARD_ARGS}
    assert received[1]["REQUESTS_ARGS"] == _GUARD_ARGS


@pytest.mark.parametrize(
    ("host", "expected_flags"),
    [
        ("https://qbit.example:8080", {"FORCE_SCHEME_FROM_HOST": True}),
        ("HTTPS://qbit.example:8080", {"FORCE_SCHEME_FROM_HOST": True}),
        ("http://qbit.example:8080", {}),
        ("qbit.example:8080", {}),
    ],
)
def test_https_host_is_forced_and_other_hosts_keep_detection(
    monkeypatch: pytest.MonkeyPatch, host: str, expected_flags: dict[str, bool]
) -> None:
    """An `https://` host stays on HTTPS; any other host lets the library
    detect the scheme, which may still upgrade it to HTTPS."""
    received: list[dict[str, Any]] = []

    def _fake_client(**kwargs: Any) -> _FakeClient:
        received.append(kwargs)
        return _FakeClient(
            host=kwargs["host"],
            username=kwargs["username"],
            password=kwargs["password"],
        )

    monkeypatch.setattr("qbittorrentapi.Client", _fake_client)

    create_qbit_client(
        QbitConfig(host=host, username="someone", password="s3cret")
    )

    assert received == [
        {
            "host": host,
            "username": "someone",
            "password": "s3cret",
            "REQUESTS_ARGS": _GUARD_ARGS,
            **expected_flags,
        }
    ]


@pytest.mark.parametrize("timeout", [0, -1.0])
def test_non_positive_request_timeout_is_rejected_before_connecting(
    monkeypatch: pytest.MonkeyPatch, timeout: float
) -> None:
    from qbit_core.errors import InvalidInputError

    def _must_not_connect(**_kwargs: Any) -> None:
        raise AssertionError("client built despite an invalid timeout")

    monkeypatch.setattr("qbittorrentapi.Client", _must_not_connect)

    with pytest.raises(InvalidInputError):
        create_qbit_client(_CONFIG, request_timeout=timeout)


# --- transport: an https host never falls back to plain HTTP


@dataclass
class _PlainHttpListener:
    """Where a plain-HTTP loopback listener runs, and what it understood."""

    port: int
    requests: list[tuple[str, bytes]] = field(default_factory=list)


@pytest.fixture
def plain_http_listener() -> Iterator[_PlainHttpListener]:
    """Answer in clear text on a free 127.0.0.1 port, accepting any login.

    Stands in for a cleartext service on the port a configuration names
    as `https://`: a client that falls back to HTTP logs in here, and
    every request it understands is recorded with its body.
    """
    listener = _PlainHttpListener(port=0)

    class _Handler(BaseHTTPRequestHandler):
        # A TLS ClientHello need not contain a newline, so `readline()`
        # could otherwise wait until the client itself gives up.
        timeout = 0.5

        def do_HEAD(self) -> None:
            self._record_and_answer(b"")

        do_GET = do_HEAD

        def do_POST(self) -> None:
            self._record_and_answer(b"Ok.")

        def _record_and_answer(self, body: bytes) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            listener.requests.append((self.command, self.rfile.read(length)))
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            """Keep per-request log lines out of the test output."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    listener.port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield listener
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_https_host_never_falls_back_to_plain_http_for_the_login(
    plain_http_listener: _PlainHttpListener,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A host configured as `https://` keeps that scheme for the login.

    The listener speaks plain HTTP only, so the TLS handshake fails. The
    client must report a connection error, never retry in clear text
    and put the credentials on the wire.
    """
    # Loopback only: an ambient proxy setting must not route this test,
    # and an API key from the environment must not change the login path.
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.delenv("QBITTORRENTAPI_API_KEY", raising=False)
    config = QbitConfig(
        host=f"https://127.0.0.1:{plain_http_listener.port}",
        username="fake-user",
        password="fake-password-never-sent",
    )

    error: Exception | None = None
    try:
        create_qbit_client(config, request_timeout=2.0)
    except (QbitAuthenticationError, QbitConnectionError) as raised:
        error = raised

    # Nothing reached the listener in clear text: no POST, no credentials.
    assert plain_http_listener.requests == []
    assert isinstance(error, QbitConnectionError)


# --- transport: an https answer never moves the client to plain HTTP

_LOGIN = "/api/v2/auth/login"
_REDIRECT_STATUSES = [301, 302, 303, 307, 308]


def _issue_test_certificates(directory: Path) -> tuple[Path, Path, Path]:
    """Make a CA and a `127.0.0.1` server certificate now.

    Returns the CA bundle, the server certificate and its key. Nothing
    here is stored in the repository: each run signs its own, short-lived.
    """
    now = datetime.datetime.now(datetime.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name(
        [x509.NameAttribute(NameOID.COMMON_NAME, "qbit-ops test CA")]
    )
    ca_certificate = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    server_key = ec.generate_private_key(ec.SECP256R1())
    server_certificate = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
        )
        .issuer_name(ca_name)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                    x509.DNSName("localhost"),
                ]
            ),
            False,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()),
            False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(
                ca_key.public_key()
            ),
            False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    ca_path = directory / "ca.pem"
    certificate_path = directory / "server.pem"
    key_path = directory / "server.key"
    ca_path.write_bytes(ca_certificate.public_bytes(pem))
    certificate_path.write_bytes(server_certificate.public_bytes(pem))
    key_path.write_bytes(
        server_key.private_bytes(
            pem,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return ca_path, certificate_path, key_path


class _FakeQbit:
    """A loopback qBittorrent stand-in that records and redirects on demand.

    Answers `Ok.` to any POST and a version string to any GET, unless
    `routes` maps `(method, path)` to `(status, location)`, in which case
    it answers that redirect. `requests` lists every `(method, path)` seen.
    """

    def __init__(self, context: ssl.SSLContext | None = None) -> None:
        self.routes: dict[tuple[str, str], tuple[int, str]] = {}
        self.requests: list[tuple[str, str]] = []
        self.seen: list[tuple[str, bytes, str | None]] = []
        """Every `(path, body, Cookie header)` received."""
        self.cut_short = 0
        """How many redirect answers stop before the end of their body."""
        self.received: list[tuple[str, str, dict[str, str]]] = []
        """Every `(method, path, lowercased headers)` received."""
        self.answers: dict[tuple[str, str], tuple[int, bytes]] = {}
        """`(method, path)` to the `(status, body)` it is answered with."""
        self.revoked = False
        """Once set, every request but the scheme probe is answered 403."""
        self.echo: int | None = None
        """Once set, a server that sends back what it received: every request
        but the scheme probe and the `echo_skip` paths is answered with this
        status, the received headers as body, as a header and as reason."""
        self.echo_skip: set[str] = set()
        self.forbid_gets = False
        """Once set, every `GET` is answered 403: the library signs in again."""
        self.echo_login: tuple[int, int] | None = None
        """`(status, answered_first)`: once `answered_first` logins went
        through, a login is answered with this status and what it sent, as
        body and as reason."""
        self.logins = 0
        self.cut_by_close = False
        """A cut answer ends by closing the connection, not by a silence."""
        self.broken: bytes | None = None
        """A request naming it is answered `broken_status`, and 403 without a
        session or a key."""
        self.broken_status = 500
        fake = self

        class _Handler(BaseHTTPRequestHandler):
            timeout = 2.0

            def _answer(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                fake.requests.append((self.command, self.path))
                fake.received.append(
                    (
                        self.command,
                        self.path,
                        {k.lower(): v for k, v in self.headers.items()},
                    )
                )
                fake.seen.append((self.path, body, self.headers.get("Cookie")))
                answered = fake._answer_to(
                    (self.command, self.path),
                    body,
                    self.headers.get("Cookie"),
                )
                if fake.revoked and self.command != "HEAD":
                    answered = (403, b"Forbidden")
                if fake.forbid_gets and self.command == "GET":
                    answered = (403, b"Forbidden")
                if self.command == "POST" and self.path == _LOGIN:
                    fake.logins += 1
                    if (
                        fake.echo_login is not None
                        and fake.logins > fake.echo_login[1]
                    ):
                        self.send_response(
                            fake.echo_login[0], body.decode().replace("\n", " ")
                        )
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                if (
                    fake.echo is not None
                    and self.command != "HEAD"
                    and self.path not in fake.echo_skip
                ):
                    sent = self.headers.get("Authorization") or ""
                    echoed = "\n".join(
                        f"{name}: {value}"
                        for name, value in self.headers.items()
                    ).encode()
                    self.send_response(fake.echo, sent.replace("\n", " "))
                    self.send_header("X-Echo", sent)
                    self.send_header("Content-Length", str(len(echoed)))
                    self.end_headers()
                    self.wfile.write(echoed)
                    return
                if answered is not None:
                    self.send_response(answered[0])
                    self.send_header("Content-Length", str(len(answered[1])))
                    self.end_headers()
                    self.wfile.write(answered[1])
                    return
                route = fake.routes.get((self.command, self.path))
                if route is not None:
                    self.send_response(route[0])
                    self.send_header("Location", route[1])
                    if fake.cut_short:
                        fake.cut_short -= 1
                        self.send_header("Content-Length", "50")
                        self.end_headers()
                        self.wfile.write(b"cut")
                        self.wfile.flush()
                        if not fake.cut_by_close:
                            time.sleep(1.0)  # past the client's read timeout
                        return
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                # `is_logged_in` reads the version with a POST.
                ok = self.command == "POST" and not self.path.endswith(
                    "/app/version"
                )
                body = b"Ok." if ok else b"v5.2.0"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                if self.path == _LOGIN:
                    self.send_header("Set-Cookie", "SID=fake-session; Path=/")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_GET = do_POST = do_HEAD = _answer

            def log_message(self, format: str, *args: object) -> None:
                """Keep per-request log lines out of the test output."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        if context is not None:
            self._server.socket = context.wrap_socket(
                self._server.socket, server_side=True
            )
        self.port = self._server.server_port
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.01},
            daemon=True,
        )
        self._thread.start()

    def url(self, scheme: str, path: str = _LOGIN) -> str:
        return f"{scheme}://127.0.0.1:{self.port}{path}"

    def _answer_to(
        self, request: tuple[str, str], body: bytes, cookie: str | None
    ) -> tuple[int, bytes] | None:
        if self.broken is None or self.broken not in body:
            return self.answers.get(request)
        known = cookie or "authorization" in self.received[-1][2]
        return (self.broken_status if known else 403, b"")

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()


@dataclass
class _Fakes:
    tls: _FakeQbit
    """An https qBittorrent whose certificate the client trusts."""
    plain_front: _FakeQbit
    """An http qBittorrent, to start from."""
    plain_target: _FakeQbit
    """An http listener only the scheme probe may reach, after a redirect."""
    tls_target: _FakeQbit
    """An https one, on another port."""


@pytest.fixture
def fakes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Fakes]:
    ca_path, certificate_path, key_path = _issue_test_certificates(tmp_path)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate_path, key_path)
    for variable in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "QBITTORRENTAPI_API_KEY",
        "QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE",
    ):
        monkeypatch.delenv(variable, raising=False)
        monkeypatch.delenv(variable.lower(), raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(ca_path))
    world = _Fakes(
        tls=_FakeQbit(context),
        plain_front=_FakeQbit(),
        plain_target=_FakeQbit(),
        tls_target=_FakeQbit(context),
    )
    try:
        yield world
    finally:
        for fake in vars(world).values():
            fake.close()


def _config(fake: _FakeQbit, scheme: str) -> QbitConfig:
    return QbitConfig(
        host=f"{scheme}://127.0.0.1:{fake.port}",
        username="fake-user",
        password="fake-password-never-sent",
    )


@pytest.mark.parametrize("status", _REDIRECT_STATUSES)
def test_login_redirected_from_https_to_http_is_refused(
    fakes: _Fakes, status: int
) -> None:
    """On 307 and 308 `requests` repeats the POST, body included, at the
    new address. The refusal comes before that second request, names the
    redirect and its target, and leaves the credentials out."""
    fakes.tls.routes[("POST", _LOGIN)] = (
        status,
        fakes.plain_target.url("http", f"{_LOGIN}?sid=secret").replace(
            "//127", "//evil:pw@127"
        ),
    )

    with pytest.raises(QbitConnectionError) as raised:
        create_qbit_client(_config(fakes.tls, "https"), request_timeout=5.0)

    message = str(raised.value)
    assert "redirect" in message
    assert f"plain HTTP at 127.0.0.1:{fakes.plain_target.port};" in message
    for leaked in ("evil", "pw", "secret", "fake-", _LOGIN, "?"):
        assert leaked not in message
    assert fakes.plain_target.requests == []
    # The library's retry must not replay it either: one login, then stop.
    assert fakes.tls.requests == [("POST", _LOGIN)]


def test_login_redirected_through_https_to_http_is_refused(
    fakes: _Fakes,
) -> None:
    """https to https to http: the second hop is the one that downgrades."""
    fakes.tls.routes[("POST", _LOGIN)] = (307, fakes.tls.url("https", "/hop"))
    fakes.tls.routes[("POST", "/hop")] = (
        308,
        fakes.plain_target.url("http"),
    )

    with pytest.raises(QbitConnectionError, match="redirect"):
        create_qbit_client(_config(fakes.tls, "https"), request_timeout=5.0)

    assert fakes.plain_target.requests == []


@pytest.mark.parametrize("status", _REDIRECT_STATUSES)
@pytest.mark.parametrize(
    ("method", "path", "call"),
    [
        ("GET", "/api/v2/app/version", lambda client: client.app_version()),
        ("POST", "/api/v2/auth/logout", lambda client: client.auth_log_out()),
    ],
)
def test_request_after_login_redirected_to_http_is_refused(
    fakes: _Fakes,
    capsys: pytest.CaptureFixture[str],
    status: int,
    method: str,
    path: str,
    call: Any,
) -> None:
    """The session cookie, and a body, must not follow a redirect to http
    either; the error leaves through the usual CLI path, with no trace."""
    from qbit_ops.cli.error_boundary import qbit_error_boundary

    client = create_qbit_client(
        _config(fakes.tls, "https"), request_timeout=5.0
    )
    fakes.tls.routes[(method, path)] = (status, fakes.plain_target.url("http"))

    with pytest.raises(qbittorrentapi.APIConnectionError, match="redirect"):
        call(client)
    with pytest.raises(typer.Exit), qbit_error_boundary():
        call(client)

    refused_at = fakes.plain_target.url("http").split("/")[2]
    assert refused_at in capsys.readouterr().err.replace("\n", "")
    assert fakes.plain_target.requests == []
    # Refused, not retried: once per call above, no replay inside the library.
    assert fakes.tls.requests.count((method, path)) == 2


@pytest.mark.parametrize(
    ("location", "shown"),
    [
        ("http://u:PART/WORD@h.example/", None),
        ("http://u:PART#WORD@h.example/", None),
        ("http://u:PART?WORD@h.example/", None),
        ("http://u%3APART%40h.example/", None),
        ("http://u:123/WORD%40h.example/", None),
        ("http://h.example\\PART", None),
        ("http://h.example;PART", None),
        ("http://h.example,PART", None),
        ("http://h.example PART", None),
        ("http://PART:/", None),
        ("http://u:PART@h.example/WORD", "h.example"),
        ("http://h.example:8080/WORD", "h.example:8080"),
        ("http://[2001:db8::1]:8080/WORD", "[2001:db8::1]:8080"),
        # An at sign after a dotted name or an IP address.
        ("https://h.example/login?email=PART%40WORD.example", "h.example"),
        ("https://h.example/login?next=/@PART", "h.example"),
        ("https://h.example:8443/@PART/login", "h.example:8443"),
        ("https://u:WORD@h.example/?to=%40PART", "h.example"),
        ("https://[2001:db8::1]/@PART", "[2001:db8::1]"),
        ("https://h.example;PART/@WORD", None),
    ],
)
def test_a_refused_redirect_names_only_a_host_read_back(
    location: str, shown: str | None
) -> None:
    """A `Location` whose credentials or path may have slid into the host
    names no address at all."""
    adapter, error = _post_through(location, guarded=True)

    assert isinstance(error, _RedirectRefused)
    assert len(adapter.sent) == 1
    message = str(error)
    for leaked in ("part", "word", "123"):
        assert leaked not in message.lower()
    assert ("example" in message or "db8" in message) == (shown is not None)
    if shown is not None:
        assert f" {shown};" in message


@pytest.mark.parametrize(
    "location",
    [
        "http://name:fake@[invalid/X?Q=1",  # malformed host
        "/caf\xe9/X?Q=1",  # not UTF-8 once the bytes are read
        "https://invalid:99999/X?Q=1",  # port out of range
        "https://invalid:name/X?Q=1",  # port that is not a number
        "ftp://invalid/X?Q=1",  # a scheme `requests` cannot send
    ],
)
def test_an_unreadable_redirect_target_from_https_is_refused_not_retried(
    fakes: _Fakes, location: str
) -> None:
    """A `Location` that `requests` cannot read could be a redirect to http,
    and its failure would be retried as an outage: it is refused the same
    way, once, without naming the target or the path the client was
    configured with."""
    login = f"/PRIVATE-SOURCE{_LOGIN}"
    fakes.tls.routes[("POST", login)] = (307, location)
    config = QbitConfig(
        host=f"https://127.0.0.1:{fakes.tls.port}/PRIVATE-SOURCE",
        username="fake-user",
        password="fake-password-never-sent",
    )

    with pytest.raises(QbitConnectionError) as raised:
        create_qbit_client(config, request_timeout=5.0)

    message = str(raised.value)
    assert "redirect" in message
    for leaked in ("PRIVATE", "invalid", "name", "fake", "Q=1", "/X"):
        assert leaked not in message
    assert fakes.tls.requests == [("POST", login)]


class _RecordingAdapter(BaseAdapter):
    """Answers the first request with a redirect to `location`, then 200,
    and records `(method, url, body)` of everything sent. `location` is
    written as it would reach `requests` from the wire."""

    def __init__(self, location: str) -> None:
        super().__init__()
        self.location = location.encode("utf-8", "surrogateescape").decode(
            "latin-1"
        )
        self.sent: list[tuple[str, str, bytes | None]] = []

    def send(self, request: Any, **_: Any) -> Response:  # type: ignore[override]
        try:
            # What the real adapter does first: an address urllib3 cannot
            # parse fails here, before anything is sent.
            parse_url(request.url)
        except LocationValueError as error:
            raise InvalidURL(error, request=request) from error
        self.sent.append((request.method, request.url, request.body))
        response = Response()
        response.url = request.url
        response.request = request
        response._content = b""
        response._content_consumed = True
        if len(self.sent) == 1:
            response.status_code = 307
            response.headers["Location"] = self.location
        else:
            response.status_code = 200
        return response

    def close(self) -> None:
        """Nothing to release."""


_SENT_TO = "127.0.0.1:1"
# (Location, followed by `requests` over https)
_REDIRECT_TARGETS = [
    (f"https://{_SENT_TO}/x", True),
    (f"HTTPS://{_SENT_TO}/x", True),
    (f"https://{_SENT_TO}/x#fragment", True),
    ("https://127.0.0.1\t:1/hop", True),
    (f"//{_SENT_TO}/x", True),
    ("/hop", True),
    ("hop", True),
    ("/hop#fragment", True),
    (f"http://{_SENT_TO}/x", False),
    (f"HTTP://{_SENT_TO}/x", False),
    (f"ht\ttp://{_SENT_TO}/x", False),
    (f"http\t://{_SENT_TO}/x", False),
    (f" http://{_SENT_TO}/x", False),
    ("http:/x", False),
    (f"ftp://{_SENT_TO}/x", False),
    ("/caf\udce9", False),  # a byte that is not UTF-8
    ("https://[::1]:99999/x", False),
    ("https://host\uff1a80/x", False),
]


def _post_through(
    location: str, *, guarded: bool, origin: str = f"https://{_SENT_TO}/login"
) -> tuple[_RecordingAdapter, Exception | None]:
    session = requests.Session()
    session.trust_env = False
    if guarded:
        session.hooks["response"].append(_RedirectGuard())
    adapter = _RecordingAdapter(location)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    try:
        session.post(origin, data=b"credentials")
    except Exception as error:
        return adapter, error
    return adapter, None


@pytest.mark.parametrize(("location", "followed"), _REDIRECT_TARGETS)
def test_the_guard_accepts_what_requests_sends_over_https_and_no_more(
    location: str, followed: bool
) -> None:
    """The guard judges the request `requests` prepares: what it lets
    through is exactly what the session then sends over https, and when
    it refuses, nothing more is sent, over http or otherwise."""
    unguarded, _ = _post_through(location, guarded=False)
    sends_over_https = len(unguarded.sent) == 2 and unguarded.sent[1][
        1
    ].lower().startswith("https://")
    assert sends_over_https is followed

    guarded, error = _post_through(location, guarded=True)

    if followed:
        assert error is None
        assert guarded.sent == unguarded.sent
        assert guarded.sent[1][2] == b"credentials"
    else:
        assert isinstance(error, _RedirectRefused)
        assert len(guarded.sent) == 1
        assert all(url.startswith("https://") for _, url, _ in guarded.sent)


def test_a_followed_redirect_keeps_the_body_cookies_and_history(
    fakes: _Fakes,
) -> None:
    """Asking `requests` for the next request must not spoil the real one:
    the body arrives intact on every hop, the session's cookies go along,
    and the history is that of the chain."""
    fakes.tls.routes[("POST", "/one")] = (307, fakes.tls.url("https", "/two"))
    fakes.tls.routes[("POST", "/two")] = (308, "/three")
    session = requests.Session()
    session.hooks["response"].append(_RedirectGuard())
    session.cookies.set("SID", "fake-session")

    response = session.post(
        fakes.tls.url("https", "/one"), data=b"fake-body", timeout=5
    )

    assert response.status_code == 200
    assert [r.status_code for r in response.history] == [307, 308]
    assert fakes.tls.seen == [
        ("/one", b"fake-body", "SID=fake-session"),
        ("/two", b"fake-body", "SID=fake-session"),
        ("/three", b"fake-body", "SID=fake-session"),
    ]


def test_a_redirect_whose_body_cannot_be_read_is_still_retried(
    fakes: _Fakes,
) -> None:
    """Reading the body of a 307 times out: the library retries the login,
    as it does without the guard, and the second answer is followed."""
    fakes.tls.routes[("POST", _LOGIN)] = (307, fakes.tls.url("https", "/hop"))
    fakes.tls.cut_short = 1

    create_qbit_client(_config(fakes.tls, "https"), request_timeout=0.5)

    assert fakes.tls.requests == [
        ("POST", _LOGIN),
        ("POST", _LOGIN),
        ("POST", "/hop"),
    ]


def test_a_redirect_whose_body_cannot_be_read_is_still_retried_with_a_key(
    fakes: _Fakes,
) -> None:
    """The masking hook reads the body before the library does: a read that
    fails there must reach the library's own handling, not stop it. The
    body is cut by a closed connection every time, so only a hook that
    steps aside lets the redirect be followed at the first answer."""
    fakes.tls.routes[_VERSION] = (307, fakes.tls.url("https", "/hop"))
    fakes.tls.cut_short = 99
    fakes.tls.cut_by_close = True
    config = _key_config(fakes.tls, f"https://127.0.0.1:{fakes.tls.port}")

    create_qbit_client(config, request_timeout=0.5)

    assert fakes.tls.requests == [("GET", _VERSION[1]), ("GET", "/hop")]


class _BodyThatMustNotBeRead:
    closed = False

    def stream(self, *_: Any, **__: Any) -> Any:
        raise AssertionError("the guard read the body")

    read = stream

    def close(self) -> None:
        self.closed = True

    release_conn = close


@pytest.mark.parametrize("location", ["/hop", "http://127.0.0.1:1/x"])
def test_the_guard_leaves_the_real_response_untouched(location: str) -> None:
    """Whatever the guard decides, the body is not read, the connection
    is not released and the history is the one the library built."""
    request = requests.Request(
        "POST", "https://127.0.0.1:1/login", data=b"credentials"
    ).prepare()
    response = Response()
    response.status_code = 307
    response.url = str(request.url)
    response.headers["Location"] = location
    response.request = request
    response.raw = _BodyThatMustNotBeRead()
    earlier = Response()
    response.history = [earlier]

    try:
        _RedirectGuard()(response)
    except _RedirectRefused:
        assert location.startswith("http://")

    assert response._content_consumed is False
    assert response.history == [earlier]
    assert response.raw.closed is False


def test_login_redirected_from_http_to_https_still_works(
    fakes: _Fakes,
) -> None:
    fakes.plain_front.routes[("POST", _LOGIN)] = (307, fakes.tls.url("https"))

    create_qbit_client(_config(fakes.plain_front, "http"), request_timeout=5.0)

    assert fakes.tls.requests == [("POST", _LOGIN)]


def test_login_redirected_from_https_to_https_still_works(
    fakes: _Fakes,
) -> None:
    fakes.tls.routes[("POST", _LOGIN)] = (307, fakes.tls.url("https", "/hop"))

    create_qbit_client(_config(fakes.tls, "https"), request_timeout=5.0)

    assert fakes.tls.requests == [("POST", _LOGIN), ("POST", "/hop")]


# --- a redirect stays on the configured server

# (asked, Location, followed)
_SAME_SERVER_OR_NOT = [
    # A default port, written or not.
    ("http://qbit.example/login", "http://qbit.example:80/x", True),
    ("http://qbit.example:80/login", "http://qbit.example/x", True),
    ("https://qbit.example/login", "https://qbit.example:443/x", True),
    ("https://qbit.example:443/login", "https://qbit.example/x", True),
    # The case of a host, and a bracketed address.
    ("http://qbit.example/login", "http://QBIT.Example/x", True),
    ("http://[2001:db8::a]:8080/login", "http://[2001:DB8::A]:8080/x", True),
    ("http://[2001:db8::a]/login", "https://[2001:db8::a]/x", True),
    # An IPv6 zone keeps its case, and reads "%25" or "%".
    ("http://[fe80::1%25eth0]/login", "http://[fe80::1%25eth0]/x", True),
    ("http://[fe80::1%25eth0]/login", "http://[fe80::1%25ETH0]/x", False),
    # A reverse proxy: another path, no scheme, no host.
    ("http://qbit.example:8080/sub/login", "/other/login", True),
    ("http://qbit.example:8080/sub", "sub/", True),
    ("http://qbit.example:8080/login", "//qbit.example:8080/x", True),
    # From HTTP to HTTPS on the same host, whatever the port.
    ("http://qbit.example/login", "https://qbit.example/x", True),
    ("http://qbit.example:8080/login", "https://qbit.example/x", True),
    ("http://qbit.example:8080/login", "https://qbit.example:8443/x", True),
    ("http://qbit.example/login", "http://qbit.example:8080/x", False),
    ("https://qbit.example/login", "https://qbit.example:80/x", False),
    ("http://qbit.example:443/login", "http://qbit.example/x", False),
    ("http://qbit.example/login", "http://qbit.example:0/x", False),
    ("http://qbit.example/login", "//other.example/x", False),
    ("https://qbit.example/login", "//other.example/x", False),
    ("http://qbit.example/login", "https://other.example/x", False),
    ("http://qbit.example/login", "http://www.qbit.example/x", False),
    ("http://qbit.example/login", "http://qbit.example./x", False),
    ("http://qbit.example/login", "http://qbit.example@other.example/", False),
    ("http://127.0.0.1/login", "http://localhost/x", False),
    ("http://[2001:db8::a]/login", "http://[2001:db8::b]/x", False),
    ("https://qbit.example/login", "http://qbit.example:443/x", False),
    ("http://qbit.example/login", "ftp://qbit.example/x", False),
]


@pytest.mark.parametrize(("asked", "location", "followed"), _SAME_SERVER_OR_NOT)
def test_a_redirect_is_followed_only_on_the_same_server(
    asked: str, location: str, followed: bool
) -> None:
    adapter, error = _post_through(location, guarded=True, origin=asked)

    if followed:
        assert error is None
        assert len(adapter.sent) == 2
    else:
        assert isinstance(error, _RedirectRefused)
        assert len(adapter.sent) == 1


# (configured scheme, scheme and host of the redirect, its fake)
_ELSEWHERE = [
    pytest.param("http", "http", "127.0.0.1", "plain_target", id="port"),
    pytest.param("http", "http", "localhost", "plain_target", id="host"),
    pytest.param("http", "https", "localhost", "tls_target", id="host-https"),
    pytest.param("https", "https", "127.0.0.1", "tls_target", id="tls-port"),
    pytest.param("https", "https", "localhost", "tls_target", id="tls-host"),
    pytest.param("https", "http", "localhost", "plain_target", id="tls-plain"),
]


@pytest.mark.parametrize(("configured", "scheme", "host", "to"), _ELSEWHERE)
@pytest.mark.parametrize("mode", ["password", "key"])
@pytest.mark.parametrize("status", _REDIRECT_STATUSES)
def test_connecting_stays_on_the_configured_server(
    fakes: _Fakes,
    status: int,
    mode: str,
    configured: str,
    scheme: str,
    host: str,
    to: str,
) -> None:
    """Nothing reaches the other server, and the error gives the scheme,
    host and port to configure, and no other part of the `Location`."""
    front = fakes.tls if configured == "https" else fakes.plain_front
    target: _FakeQbit = getattr(fakes, to)
    config = QbitConfig(
        host=f"{configured}://127.0.0.1:{front.port}",
        username="UNMISTAKABLE-user",
        password="UNMISTAKABLE-pass",
    )
    route = ("POST", _LOGIN)
    if mode == "key":
        config = _key_config(front, config.host)
        route = _VERSION
    front.routes[route] = (
        status,
        f"{scheme}://UNMISTAKABLE-name:UNMISTAKABLE-word@{host}:{target.port}"
        "/UNMISTAKABLE-path?UNMISTAKABLE=1",
    )

    with pytest.raises(QbitConnectionError) as raised:
        create_qbit_client(config, request_timeout=5.0)

    message = str(raised.value)
    assert target.received == []
    assert [r for r in front.requests if r[0] != "HEAD"] == [route]
    assert f" at {host}:{target.port};" in message
    if (configured, scheme) != ("https", "http"):
        assert f" {scheme.upper()} at " in message
        assert HOST_VARIABLE in message
    for absent in ("UNMISTAKABLE", "/", "?", "@"):
        assert absent not in message
    # The MCP server and the TUI mask addresses: this one stays readable.
    assert sanitize_tracker_text(message) == message


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
@pytest.mark.parametrize("mode", ["password", "key"])
@pytest.mark.parametrize("status", _REDIRECT_STATUSES)
def test_a_later_request_stays_on_the_configured_server(
    fakes: _Fakes, status: int, mode: str, host: str
) -> None:
    config = _config(fakes.plain_front, "http")
    if mode == "key":
        config = _key_config(fakes.plain_front, config.host)
    client = create_qbit_client(config, request_timeout=5.0)
    elsewhere = f"http://{host}:{fakes.plain_target.port}/x"
    for route in (
        ("GET", "/api/v2/app/version"),
        ("POST", "/api/v2/torrents/reannounce"),
    ):
        fakes.plain_front.routes[route] = (status, elsewhere)

    with pytest.raises(qbittorrentapi.APIConnectionError, match="redirect"):
        client.app_version()
    with pytest.raises(qbittorrentapi.APIConnectionError, match="redirect"):
        client.torrents_reannounce(torrent_hashes="UNMISTAKABLE-hash")

    assert fakes.plain_target.received == []


def _assert_bare_probes(server: _FakeQbit) -> None:
    """`server` got the scheme probe, with nothing that identifies."""
    probes = [
        headers for method, _, headers in server.received if method == "HEAD"
    ]
    assert probes
    for headers in probes:
        assert not {"authorization", "cookie"} & headers.keys()


def _assert_nothing_but_bare_probes(server: _FakeQbit) -> None:
    _assert_bare_probes(server)
    assert {method for method, _ in server.requests} == {"HEAD"}


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_the_scheme_probe_leaves_the_client_on_the_configured_server(
    fakes: _Fakes, host: str
) -> None:
    """Another server gets the probe that tells HTTP from HTTPS and nothing
    else: the client signs in where it is configured."""
    fakes.plain_front.routes[("HEAD", "/")] = (
        301,
        f"http://{host}:{fakes.plain_target.port}/",
    )

    create_qbit_client(_config(fakes.plain_front, "http"), request_timeout=5.0)

    _assert_nothing_but_bare_probes(fakes.plain_target)
    assert ("POST", _LOGIN) in fakes.plain_front.requests


@pytest.mark.parametrize("mode", ["password", "key"])
def test_a_server_that_redirects_everything_is_named_by_the_error(
    fakes: _Fakes, mode: str
) -> None:
    """A relay that redirects the probe as well as the request after it."""
    config = _config(fakes.plain_front, "http")
    route = ("POST", _LOGIN)
    if mode == "key":
        config = _key_config(fakes.plain_front, config.host)
        route = _VERSION
    elsewhere = fakes.plain_target.url("http", "/")
    fakes.plain_front.routes[("HEAD", "/")] = (301, elsewhere)
    fakes.plain_front.routes[route] = (301, elsewhere)

    with pytest.raises(QbitConnectionError) as raised:
        create_qbit_client(config, request_timeout=5.0)

    assert f"HTTP at 127.0.0.1:{fakes.plain_target.port};" in str(raised.value)
    _assert_nothing_but_bare_probes(fakes.plain_target)


@pytest.fixture
def default_ports(fakes: _Fakes, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ports 80 and 443 of the loopback lead to `plain_front` and `tls`, so
    an address written without a port names one server under both schemes."""
    connect = urllib3_connection.create_connection
    ports = {80: fakes.plain_front.port, 443: fakes.tls.port}

    def mapped(
        address: tuple[str, int], *args: Any, **kwargs: Any
    ) -> socket.socket:
        host, port = address
        if host == "127.0.0.1":
            port = ports.get(port, port)
        return connect((host, port), *args, **kwargs)

    monkeypatch.setattr(urllib3_connection, "create_connection", mapped)


def _probe_sent_to_another_https_server(
    fakes: _Fakes, host: str, mode: str
) -> tuple[QbitConfig, tuple[str, str], str]:
    """The configuration for `host`, the request that signs it in, and the
    address `plain_front` redirects the probe to."""
    elsewhere = f"https://localhost:{fakes.tls_target.port}/"
    fakes.plain_front.routes[("HEAD", "/")] = (301, elsewhere)
    if mode == "key":
        return _key_config(fakes.plain_front, host), _VERSION, elsewhere
    config = QbitConfig(
        host=host, username="UNMISTAKABLE-user", password="UNMISTAKABLE-pass"
    )
    return config, ("POST", _LOGIN), elsewhere


@pytest.mark.parametrize("written", ["http://", ""])
@pytest.mark.parametrize("mode", ["password", "key"])
@pytest.mark.parametrize("answer", ["served", "redirected"])
@pytest.mark.usefixtures("default_ports")
def test_a_probe_redirected_to_https_keeps_https_for_the_configured_server(
    fakes: _Fakes, answer: str, mode: str, written: str
) -> None:
    config, route, elsewhere = _probe_sent_to_another_https_server(
        fakes, f"{written}127.0.0.1", mode
    )

    if answer == "served":
        create_qbit_client(config, request_timeout=5.0)
    else:
        fakes.tls.routes[route] = (308, elsewhere)
        with pytest.raises(QbitConnectionError) as raised:
            create_qbit_client(config, request_timeout=5.0)
        named = f" HTTPS at localhost:{fakes.tls_target.port};"
        assert named in str(raised.value)

    assert route in fakes.tls.requests
    _assert_nothing_but_bare_probes(fakes.plain_front)
    _assert_nothing_but_bare_probes(fakes.tls_target)


@pytest.mark.parametrize("written", ["http://", ""])
@pytest.mark.parametrize("mode", ["password", "key"])
def test_a_probe_redirected_to_https_names_the_address_if_https_fails(
    fakes: _Fakes, mode: str, written: str
) -> None:
    """The configured port has no TLS: the error says where the probe was
    sent, not only that nothing answered."""
    config, _, _ = _probe_sent_to_another_https_server(
        fakes, f"{written}127.0.0.1:{fakes.plain_front.port}", mode
    )

    with pytest.raises(QbitConnectionError) as raised:
        create_qbit_client(config, request_timeout=5.0)

    named = f" HTTPS at localhost:{fakes.tls_target.port};"
    assert named in str(raised.value)
    _assert_nothing_but_bare_probes(fakes.plain_front)
    _assert_nothing_but_bare_probes(fakes.tls_target)


def _announces_https(fakes: _Fakes, host: str, mode: str) -> QbitConfig:
    """`plain_front` sends the probe to HTTPS on the same host."""
    fakes.plain_front.routes[("HEAD", "/")] = (301, "https://127.0.0.1/")
    if mode == "key":
        return _key_config(fakes.plain_front, host)
    return replace(_config(fakes.plain_front, "http"), host=host)


@pytest.mark.parametrize("written", ["http://", ""])
@pytest.mark.parametrize("mode", ["password", "key"])
@pytest.mark.usefixtures("default_ports")
def test_a_sign_in_stays_on_https_once_the_server_announced_it(
    fakes: _Fakes, mode: str, written: str
) -> None:
    config = _announces_https(fakes, f"{written}127.0.0.1", mode)
    fakes.tls.close()

    with pytest.raises(QbitConnectionError) as raised:
        create_qbit_client(config, request_timeout=5.0)

    _assert_nothing_but_bare_probes(fakes.plain_front)
    message = str(raised.value)
    assert f"Set {HOST_VARIABLE} to its https:// address." in message
    assert failure_motif(raised.value) == "no answer"
    # The MCP server and the TUI mask addresses: this one stays readable.
    assert sanitize_tracker_text(message) == message


@pytest.mark.parametrize("front", ["redirects", "answers", "never answered"])
@pytest.mark.parametrize("mode", ["password", "key"])
@pytest.mark.usefixtures("default_ports")
def test_an_open_session_stays_on_https_once_the_server_announced_it(
    fakes: _Fakes, mode: str, front: str
) -> None:
    config = _announces_https(fakes, "127.0.0.1", mode)
    if front == "never answered":
        # The probe over HTTP fails, the one over HTTPS is answered.
        fakes.plain_front.routes[("HEAD", "/")] = (301, "http://127.0.0.1/")
    client = create_qbit_client(config, request_timeout=5.0)
    fakes.tls.close()
    if front == "answers":
        fakes.plain_front.routes.clear()

    with pytest.raises(qbittorrentapi.APIConnectionError):
        client.app_version()

    _assert_nothing_but_bare_probes(fakes.plain_front)


@pytest.mark.parametrize("mode", ["password", "key"])
@pytest.mark.usefixtures("default_ports")
def test_a_server_that_never_announced_https_is_reached_over_http(
    fakes: _Fakes, mode: str
) -> None:
    """Even when the probe gets no answer."""
    config = _announces_https(fakes, "127.0.0.1", mode)
    fakes.plain_front.routes[("HEAD", "/")] = (301, "http://127.0.0.1/")
    fakes.tls.close()

    create_qbit_client(config, request_timeout=5.0)

    assert fakes.plain_front.requests[-1][0] != "HEAD"


def _to_https(fakes: _Fakes, port: int | None, *methods: str) -> str:
    """`plain_front` sends each request of `methods` for the API to HTTPS on
    the same host, never the one for `/`; the address to configure."""
    front = fakes.plain_front
    at = "127.0.0.1" if port is None else f"127.0.0.1:{port}"
    for method in methods:
        for path in ("/api/v2/", _LOGIN, _VERSION[1], "/api/v2/app/version"):
            front.routes[method, path] = (308, f"https://{at}{path}")
    return "127.0.0.1" if port is None else f"127.0.0.1:{front.port}"


def _signing_in(fakes: _Fakes, host: str, mode: str) -> QbitConfig:
    if mode == "key":
        return _key_config(fakes.plain_front, host)
    return replace(_config(fakes.plain_front, "http"), host=host)


@pytest.mark.parametrize("root", [200, 405])
@pytest.mark.parametrize("ports", ["default", "other"])
@pytest.mark.parametrize("written", ["http://", ""])
@pytest.mark.parametrize("mode", ["password", "key"])
@pytest.mark.usefixtures("default_ports")
def test_an_api_alone_sent_to_https_gets_no_credential_over_http(
    fakes: _Fakes, mode: str, written: str, ports: str, root: int
) -> None:
    fakes.plain_front.answers[("HEAD", "/")] = (root, b"")
    port = None if ports == "default" else fakes.tls.port
    host = _to_https(fakes, port, "HEAD", "GET", "POST")
    config = _signing_in(fakes, f"{written}{host}", mode)

    client = create_qbit_client(config, request_timeout=5.0)
    client.app_version()

    _assert_nothing_but_bare_probes(fakes.plain_front)
    signed_in = _VERSION if mode == "key" else ("POST", _LOGIN)
    assert [r for r in fakes.tls.requests if r[0] != "HEAD"] == [
        signed_in,
        ("GET", "/api/v2/app/version"),
    ]


@pytest.mark.parametrize("mode", ["password", "key"])
@pytest.mark.usefixtures("default_ports")
def test_one_redirect_to_https_moves_every_later_request_there(
    fakes: _Fakes, mode: str
) -> None:
    """When no probe is redirected, the first request alone goes over HTTP."""
    host = _to_https(fakes, None, "GET", "POST")
    config = _signing_in(fakes, host, mode)

    client = create_qbit_client(config, request_timeout=5.0)
    client.app_version()
    client.app_version()

    signed_in = _VERSION if mode == "key" else ("POST", _LOGIN)
    sent = [r for r in fakes.plain_front.requests if r[0] != "HEAD"]
    assert sent == [signed_in]


@pytest.mark.parametrize("mode", ["password", "key"])
def test_a_probe_redirected_nowhere_says_nothing_of_https(
    fakes: _Fakes, mode: str
) -> None:
    fakes.plain_front.routes[("HEAD", "/")] = (301, "")
    config = _signing_in(fakes, f"127.0.0.1:{fakes.plain_front.port}", mode)

    create_qbit_client(config, request_timeout=5.0)

    assert fakes.plain_front.requests[-1][0] != "HEAD"


@pytest.mark.parametrize("api_to", [None, "/?rd", "/login/api/v2/"])
@pytest.mark.parametrize("mode", ["password", "key"])
@pytest.mark.usefixtures("default_ports")
def test_a_portal_of_the_same_host_gets_no_credential(
    fakes: _Fakes, mode: str, api_to: str | None
) -> None:
    portal = fakes.tls_target
    front = fakes.plain_front
    front.routes[("HEAD", "/")] = (301, portal.url("https", "/"))
    if api_to:
        front.routes[("HEAD", "/api/v2/")] = (302, portal.url("https", api_to))
    config = _signing_in(fakes, "http://127.0.0.1", mode)

    create_qbit_client(config, request_timeout=5.0).app_version()

    _assert_nothing_but_bare_probes(front)
    _assert_nothing_but_bare_probes(portal)
    assert ("GET", "/api/v2/app/version") in fakes.tls.requests


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])
@pytest.mark.parametrize("mode", ["password", "key"])
def test_an_api_question_sent_to_a_page_leaves_it_on_http(
    fakes: _Fakes, mode: str, host: str
) -> None:
    elsewhere = f"https://{host}:{fakes.tls_target.port}/"
    fakes.plain_front.routes[("HEAD", "/api/v2/")] = (301, elsewhere)
    config = _signing_in(
        fakes, f"http://127.0.0.1:{fakes.plain_front.port}", mode
    )

    create_qbit_client(config, request_timeout=5.0)

    assert fakes.plain_front.requests[-1][0] != "HEAD"


def test_an_api_question_with_no_answer_is_not_waited_for_long(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    send, waited = HTTPAdapter.send, []

    def silent(self: Any, request: Any, **kwargs: Any) -> Any:
        if request.method == "HEAD" and request.path_url == "/api/v2/":
            waited.append(kwargs["timeout"])
            raise requests.exceptions.ReadTimeout
        return send(self, request, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", silent)

    create_qbit_client(_config(fakes.plain_front, "http"), request_timeout=30)

    assert waited
    assert max(waited) <= 1


@pytest.mark.parametrize("https", ["up", "down", "not TLS", "untrusted"])
@pytest.mark.parametrize("mode", ["password", "key"])
def test_https_on_another_port_is_used_and_named_when_it_fails(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, mode: str, https: str
) -> None:
    front, there = fakes.plain_front, fakes.tls
    if https == "not TLS":
        there = fakes.plain_target
    for path in ("/", "/api/v2/"):
        front.routes[("HEAD", path)] = (301, there.url("https", path))
    config = _signing_in(fakes, f"http://127.0.0.1:{front.port}", mode)
    if https == "up":
        create_qbit_client(config, request_timeout=5.0)
    else:
        if https == "down":
            there.close()
        if https == "untrusted":
            monkeypatch.delenv("REQUESTS_CA_BUNDLE")
        with pytest.raises(QbitConnectionError) as raised:
            create_qbit_client(config, request_timeout=5.0)
        said = f"Set {HOST_VARIABLE} to its https:// address."
        if https == "untrusted":
            said = "was not accepted"
        assert said in str(raised.value)

    _assert_nothing_but_bare_probes(front)


@pytest.mark.parametrize(
    ("scheme", "cause", "advised"),
    [
        ("http", requests.exceptions.ConnectTimeout, True),
        ("http", requests.exceptions.ReadTimeout, False),
        ("https", requests.exceptions.SSLError, False),
    ],
)
def test_the_https_address_is_advised_only_where_it_would_help(
    scheme: str, cause: type[Exception], advised: bool
) -> None:
    guard = _RedirectGuard(https_address="qbit.example")
    config = replace(_CONFIG, host=f"{scheme}://qbit.example")

    failure = _connection_failure(_unanswered(cause()), config, guard)

    assert ("to its https:// address" in str(failure)) is advised


@pytest.mark.parametrize("mode", ["password", "key"])
@pytest.mark.usefixtures("default_ports")
def test_https_announced_for_another_host_leaves_the_api_on_http(
    fakes: _Fakes, mode: str
) -> None:
    """Neither that host nor the configured one answers over HTTPS."""
    front = fakes.plain_front
    config, _, _ = _probe_sent_to_another_https_server(fakes, "127.0.0.1", mode)
    fakes.tls.close()
    fakes.tls_target.close()

    create_qbit_client(config, request_timeout=5.0)

    assert front.requests[-1][0] != "HEAD"


@pytest.mark.parametrize("written", ["http://", ""])
@pytest.mark.parametrize("mode", ["password", "key"])
@pytest.mark.parametrize("redirected", ["probe", "everything"])
@pytest.mark.usefixtures("default_ports")
def test_a_probe_through_another_server_keeps_the_scheme_it_ends_on(
    fakes: _Fakes, redirected: str, mode: str, written: str
) -> None:
    """Two hops, HTTP then HTTPS: HTTPS is used for the configured server."""
    config, route, elsewhere = _probe_sent_to_another_https_server(
        fakes, f"{written}127.0.0.1", mode
    )
    hop = f"http://localhost:{fakes.plain_target.port}/"
    fakes.plain_front.routes[("HEAD", "/")] = (301, hop)
    fakes.plain_target.routes[("HEAD", "/")] = (301, elsewhere)
    if redirected == "everything":
        fakes.plain_front.routes[route] = (308, hop)

    create_qbit_client(config, request_timeout=5.0)

    assert route in fakes.tls.requests
    for server in (fakes.plain_front, fakes.plain_target, fakes.tls_target):
        _assert_nothing_but_bare_probes(server)


@pytest.mark.parametrize("onward", ["http", "unreadable"])
@pytest.mark.parametrize("mode", ["password", "key"])
@pytest.mark.usefixtures("default_ports")
def test_a_probe_is_not_followed_off_https(
    fakes: _Fakes, mode: str, onward: str
) -> None:
    config, route, _ = _probe_sent_to_another_https_server(
        fakes, "127.0.0.1", mode
    )
    location = fakes.plain_target.url("http", "/")
    if onward == "unreadable":
        location = "https://["
    fakes.tls_target.routes[("HEAD", "/")] = (301, location)

    create_qbit_client(config, request_timeout=5.0)

    assert route in fakes.tls.requests
    assert fakes.plain_target.received == []


@pytest.mark.usefixtures("default_ports")
def test_the_probe_reads_the_scheme_of_the_address_it_reached(
    fakes: _Fakes,
) -> None:
    """A `Location` `requests` trims before reading it."""
    config, route, elsewhere = _probe_sent_to_another_https_server(
        fakes, "127.0.0.1", "password"
    )
    fakes.plain_front.routes[("HEAD", "/")] = (301, f"\x0b{elsewhere}")

    create_qbit_client(config, request_timeout=5.0)

    assert route in fakes.tls.requests
    _assert_nothing_but_bare_probes(fakes.plain_front)


@pytest.mark.parametrize("source", ["address", "netrc"])
@pytest.mark.parametrize("mode", ["password", "key"])
def test_the_probe_carries_no_credentials_found_elsewhere(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mode: str,
    source: str,
) -> None:
    """Neither those written in the address nor a `~/.netrc` entry."""
    authority = f"127.0.0.1:{fakes.plain_front.port}"
    if source == "netrc":
        netrc = tmp_path / ".netrc"
        netrc.write_text(
            "".join(
                f"machine {name} login UNMISTAKABLE-n password UNMISTAKABLE-w\n"
                for name in ("127.0.0.1", "localhost")
            )
        )
        netrc.chmod(0o600)
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("NETRC", raising=False)
    else:
        authority = f"UNMISTAKABLE-name:UNMISTAKABLE-word@{authority}"
    config = _config(fakes.plain_front, "http")
    if mode == "key":
        config = _key_config(fakes.plain_front)
    config = replace(config, host=f"http://{authority}")
    fakes.plain_front.routes[("HEAD", "/")] = (
        301,
        f"http://localhost:{fakes.plain_target.port}/",
    )

    create_qbit_client(config, request_timeout=5.0)

    _assert_bare_probes(fakes.plain_front)
    _assert_nothing_but_bare_probes(fakes.plain_target)


def test_the_probe_carries_no_cookie_when_a_request_is_sent_again(
    fakes: _Fakes,
) -> None:
    """The library builds a new session and probes again: the cookie goes
    with the request, not with the probe. A cookie follows the host to
    another port."""
    front, other = fakes.plain_front, fakes.plain_target
    front.routes[("HEAD", "/")] = (301, other.url("http", "/"))
    client = create_qbit_client(_config(front, "http"), request_timeout=5.0)
    front.answers[("GET", "/api/v2/app/version")] = (500, b"")
    probed = len(other.requests)

    with pytest.raises(qbittorrentapi.HTTP5XXError):
        client.app_version()

    assert len(other.requests) > probed
    assert "cookie" in front.received[-1][2]
    _assert_bare_probes(front)
    _assert_nothing_but_bare_probes(other)


def test_a_probe_caught_between_two_servers_is_given_up(
    fakes: _Fakes,
) -> None:
    """`requests` gives up, the library then tries HTTPS, and the error names
    the address."""
    fakes.plain_front.routes[("HEAD", "/")] = (
        301,
        fakes.plain_target.url("http", "/"),
    )
    fakes.plain_target.routes[("HEAD", "/")] = (
        301,
        fakes.plain_front.url("http", "/"),
    )

    with pytest.raises(QbitConnectionError) as raised:
        create_qbit_client(
            _config(fakes.plain_front, "http"), request_timeout=5.0
        )

    assert f"HTTP at 127.0.0.1:{fakes.plain_target.port};" in str(raised.value)
    _assert_nothing_but_bare_probes(fakes.plain_front)
    _assert_nothing_but_bare_probes(fakes.plain_target)


@pytest.mark.parametrize("first", ["same-server", "https"])
def test_a_redirect_chain_cannot_leave_the_server_later(
    fakes: _Fakes, first: str
) -> None:
    """Each hop is checked, after a followed one too."""
    second = fakes.plain_front
    location = "/hop"
    if first == "https":
        second = fakes.tls
        location = fakes.tls.url("https", "/hop")
    fakes.plain_front.routes[("POST", _LOGIN)] = (307, location)
    second.routes[("POST", "/hop")] = (308, fakes.plain_target.url("http"))

    with pytest.raises(QbitConnectionError, match="redirect"):
        create_qbit_client(
            _config(fakes.plain_front, "http"), request_timeout=5.0
        )

    assert ("POST", "/hop") in second.requests
    assert fakes.plain_target.received == []


@pytest.mark.parametrize("asked", [("HEAD", "/"), ("POST", _LOGIN)])
def test_a_redirect_loop_is_left_after_a_few_requests(
    fakes: _Fakes, asked: tuple[str, str]
) -> None:
    front = fakes.plain_front
    front.routes[asked] = (307, asked[1])

    with contextlib.suppress(QbitConnectionError):
        create_qbit_client(_config(front, "http"), request_timeout=5.0)

    # The first request and five redirects, each of the two times the
    # library asks.
    assert front.requests.count(asked) == 12


def test_redirects_that_end_well_are_followed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    with fake_web_api() as web:
        client = create_qbit_client(
            QbitConfig(host=web.host, username="o", password="p")
        )
        web.asked.clear()
        web.leads = {"app/version": "renew", "renew": "app/version"}
        web.failing = {"app/version": [307, 307], "renew": [307, 307]}

        assert client.app_version() == "v5.0.0"

    assert web.asked == ["app/version", "renew"] * 2 + ["app/version"]


# --- the proxy and the certificate check of one connection

_NETWORK = (
    *("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"),
    *("http_proxy", "https_proxy", "all_proxy", "no_proxy"),
    *("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"),
    "QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE",
    "PYTHON_QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE",
)
_PROXY = "http://proxy.example:3128"


def _network(**given: str) -> dict[str, str | None]:
    return {name: given.get(name) for name in _NETWORK}


@pytest.mark.parametrize(
    "given",
    [
        {},
        {"HTTP_PROXY": _PROXY},
        {"HTTPS_PROXY": _PROXY, "http_proxy": "http://lower.example:1"},
        {"HTTP_PROXY": _PROXY, "http_proxy": ""},
        {"ALL_PROXY": _PROXY, "HTTP_PROXY": "http://first.example:1"},
        {"HTTP_PROXY": _PROXY, "http_proxy": "", "all_proxy": _PROXY},
        {"ALL_PROXY": _PROXY, "NO_PROXY": "*"},
        {"ALL_PROXY": _PROXY, "NO_PROXY": "qbit.example, 10.0.0.0/8"},
        {"ALL_PROXY": _PROXY, "NO_PROXY": ".Example,10.1.2.3,::1"},
        {"ALL_PROXY": _PROXY, "NO_PROXY": "qbit.example:8080,10.1.2.3:8080"},
        {"ALL_PROXY": _PROXY, "NO_PROXY": "bit.example,10.1.2"},
        {"NO_PROXY": "qbit.example"},
        {"ALL_PROXY": _PROXY, "no_proxy": "", "NO_PROXY": "qbit.example"},
        {"ALL_PROXY": _PROXY, "no_proxy": "", "NO_PROXY": "10.1.2.3"},
        {"ALL_PROXY": _PROXY, "no_proxy": "", "NO_PROXY": "*"},
        {"ALL_PROXY": _PROXY, "NO_PROXY": "QBIT.EXAMPLE:8080"},
        {"ALL_PROXY": _PROXY, "NO_PROXY": "a.example,\tqbit.example\n"},
        {"CURL_CA_BUNDLE": "/curl.pem"},
        {"REQUESTS_CA_BUNDLE": "/ca.pem", "CURL_CA_BUNDLE": "/curl.pem"},
    ],
    ids=lambda given: ",".join(given) or "nothing",
)
@pytest.mark.parametrize(
    "url",
    [
        "http://qbit.example:8080/x",
        "https://qbit.example/x",
        "http://a.qbit.example/x",
        "http://10.1.2.3:8080/x",
        "https://192.168.1.2/x",
        "http://[::1]:8080/x",
    ],
)
def test_the_settings_of_a_connection_are_read_as_requests_reads_them(
    monkeypatch: pytest.MonkeyPatch, given: dict[str, str], url: str
) -> None:
    for name in _NETWORK:
        monkeypatch.delenv(name, raising=False)
    with monkeypatch.context() as patched:
        for name, value in given.items():
            patched.setenv(name, value)
        read = requests.Session().merge_environment_settings(
            url, {}, None, None, None
        )
        # `requests` reads the same by itself: nothing is set for it.
        assert _own_route(url, _network(**given)) == {}
    monkeypatch.setenv("ALL_PROXY", "http://other.example:1")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/other.pem")

    own = _own_route(url, _network(**given))

    proxies = read["proxies"]
    assert select_proxy(url, own["proxies"]) == select_proxy(url, proxies)
    assert own["verify"] == read["verify"]
    assert _own_route(url, None) == {}


@pytest.mark.parametrize("name", _NETWORK[-2:])
def test_a_connection_checks_the_certificate_as_its_own_settings_say(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    config = _config(fakes.tls, "https")
    bundle = os.environ["REQUESTS_CA_BUNDLE"]
    trusting = _network(REQUESTS_CA_BUNDLE=bundle)
    unchecked = _network(**{name: "1"})

    # The process trusts the server, then checks nothing.
    with pytest.raises(QbitConnectionError, match="certificate"):
        create_qbit_client(replace(config, network=_network()))
    monkeypatch.delenv("REQUESTS_CA_BUNDLE")
    monkeypatch.setenv(name, "1")
    with pytest.raises(QbitConnectionError, match="certificate"):
        create_qbit_client(replace(config, network=_network()))
    assert ("POST", _LOGIN) not in fakes.tls.requests

    monkeypatch.delenv(name)
    for network in (trusting, unchecked):
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            create_qbit_client(replace(config, network=network))
    assert fakes.tls.requests.count(("POST", _LOGIN)) == 2


_CHECK_KEPT = ("0", "false", "no", "off", "Off ", "")
_CHECK_OFF = ("1", "true", "yes", "on", " TRUE")


def _switched(
    source: str,
    name: str,
    value: str,
    config: QbitConfig,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> QbitConfig:
    """`config` with the certificate setting at `value`, as `source` has it."""
    for each in ("REQUESTS_CA_BUNDLE", *_NETWORK[-2:]):
        monkeypatch.setenv(each, "")
        monkeypatch.delenv(each)
    if source == "connection":
        return replace(config, network=_network(**{name: value}))
    for variable in (HOST_VARIABLE, USER_VARIABLE, PASSWORD_VARIABLE):
        monkeypatch.delenv(variable, raising=False)
    path = tmp_path / "settings"
    line = f"{name}={value}\n" if source == "file" else ""
    path.write_text(
        f"{HOST_VARIABLE}={config.host}\n{USER_VARIABLE}={config.username}\n"
        f"{PASSWORD_VARIABLE}={config.password}\n{line}"
    )
    monkeypatch.setenv("QBIT_OPS_ENV_FILE", str(path))
    if source == "shell":
        monkeypatch.setenv(name, value)
    try:
        return load_qbit_config()
    finally:
        _forget_project_env_history()


@pytest.mark.parametrize("source", ["shell", "file", "connection"])
@pytest.mark.parametrize("name", _NETWORK[-2:])
@pytest.mark.parametrize("value", [*_CHECK_KEPT, *_CHECK_OFF])
def test_the_certificate_is_checked_as_the_value_of_the_setting_says(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    source: str,
    name: str,
    value: str,
) -> None:
    config = _switched(
        source, name, value, _config(fakes.tls, "https"), monkeypatch, tmp_path
    )

    if value in _CHECK_OFF:
        create_qbit_client(config)
        assert ("POST", _LOGIN) in fakes.tls.requests
    else:
        with pytest.raises(QbitConnectionError, match="certificate"):
            create_qbit_client(config)
        assert fakes.tls.requests == []


@pytest.mark.parametrize("source", ["shell", "file", "connection"])
@pytest.mark.parametrize("value", ["UNMISTAKABLE", "2"])
def test_another_value_of_the_certificate_setting_is_refused(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    source: str,
    value: str,
) -> None:
    name = _NETWORK[-2]
    config = _config(fakes.tls, "https")
    refused = InvalidInputError if source == "connection" else ConfigError

    with pytest.raises(refused, match=f"{name} must be 1") as raised:
        create_qbit_client(
            _switched(source, name, value, config, monkeypatch, tmp_path)
        )

    assert "UNMISTAKABLE" not in str(raised.value)
    assert fakes.tls.requests == []


@pytest.mark.parametrize("mode", ["password", "key"])
def test_a_connection_uses_its_own_proxy_at_every_hop(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """Whatever the proxy of the process, whose login goes nowhere else."""
    front, other = fakes.plain_front, fakes.plain_target
    front.routes[("HEAD", "/")] = (301, front.url("http", "/hop"))
    monkeypatch.delenv("NO_PROXY")
    config = _config(front, "http")
    if mode == "key":
        config = _key_config(front, config.host)
    theirs = (
        f"http://UNMISTAKABLE-name:UNMISTAKABLE-word@127.0.0.1:{other.port}"
    )
    monkeypatch.setenv("HTTP_PROXY", theirs)

    create_qbit_client(replace(config, network=_network()))

    assert ("HEAD", "/hop") in front.requests
    assert not other.requests
    for _, _, headers in front.received:
        assert "proxy-authorization" not in headers

    monkeypatch.delenv("HTTP_PROXY")
    reached = len(front.requests)

    create_qbit_client(replace(config, network=_network(HTTP_PROXY=theirs)))

    assert len(front.requests) == reached
    for _, path, headers in other.received:
        assert path.startswith(front.url("http", "/"))
        assert "proxy-authorization" in headers


# --- a try that can be given up, through the probe and the redirects


def _until_asked(
    server: _FakeQbit, request: tuple[str, str]
) -> Callable[[], bool]:
    """Wanted until `server` got `request`."""
    return lambda: request not in server.requests


def test_a_try_given_up_at_the_probe_sends_nothing_more(
    fakes: _Fakes,
) -> None:
    probe = ("HEAD", "/")
    fakes.plain_front.routes[probe] = (
        301,
        fakes.plain_target.url("http", "/"),
    )

    with pytest.raises(QbitConnectionError):
        create_qbit_client(
            _config(fakes.plain_front, "http"),
            request_timeout=5.0,
            send_while=_until_asked(fakes.plain_front, probe),
        )

    assert fakes.plain_front.requests == [probe]
    assert fakes.plain_target.received == []


@pytest.mark.parametrize("mode", ["password", "key"])
def test_a_try_given_up_at_a_redirect_does_not_follow_it(
    fakes: _Fakes, mode: str
) -> None:
    front = fakes.plain_front
    config, route = _config(front, "http"), ("POST", _LOGIN)
    if mode == "key":
        config, route = _key_config(front), _VERSION
    front.routes[route] = (307, front.url("http", "/moved"))

    with pytest.raises(QbitConnectionError):
        create_qbit_client(
            config,
            request_timeout=5.0,
            send_while=_until_asked(front, route),
        )

    assert [r for r in front.requests if r[0] != "HEAD"] == [route]


@pytest.mark.parametrize("to", ["plain_front", "plain_target"])
@pytest.mark.parametrize("mode", ["password", "key"])
def test_a_wanted_try_takes_the_redirects_of_an_ordinary_connection(
    fakes: _Fakes, mode: str, to: str
) -> None:
    front = fakes.plain_front
    target: _FakeQbit = getattr(fakes, to)
    config, route = _config(front, "http"), ("POST", _LOGIN)
    if mode == "key":
        config, route = _key_config(front), _VERSION
    front.routes[route] = (307, target.url("http", "/moved"))
    outcomes = []

    for send_while in (None, lambda: True):
        front.requests.clear()
        said = ""
        try:
            create_qbit_client(
                config, request_timeout=5.0, send_while=send_while
            )
        except QbitConnectionError as error:
            said = str(error)
        outcomes.append((said, list(front.requests)))

    assert outcomes[0] == outcomes[1]
    assert fakes.plain_target.received == []
    assert ((route[0], "/moved") in front.requests) == (to == "plain_front")
    assert bool(outcomes[0][0]) == (to == "plain_target")


# --- a refused login: wrong credentials, a banned address, nobody there

# What qBittorrent answers a login from a banned address with.
_BAN_BODY = (
    b"Your IP address has been banned after too many failed "
    b"authentication attempts."
)
_REFUSALS = [
    pytest.param(403, _BAN_BODY, QbitBannedError, id="banned"),
    pytest.param(200, b"Fails.", QbitAuthenticationError, id="fails-text"),
    pytest.param(401, b"Unauthorized", QbitAuthenticationError, id="401"),
    # A page under a refusal status is still a refusal, not a proxy's page.
    pytest.param(
        401,
        b"<html><body>401 Authorization Required</body></html>",
        QbitAuthenticationError,
        id="401-page",
    ),
]
# Marks what a message or a trace must never carry.
_MARK = "ZQX"


@dataclass
class _LoginServer:
    port: int
    status: int = 200
    body: bytes = b"Ok."
    location: str | None = None
    # A lost session: every request but the login answers 403 until a login
    # is accepted.
    expired: bool = False
    # Every request but the login answers 403, a new login changing nothing.
    denied: bool = False
    login_delay: float = 0.0
    requests: list[tuple[str, str]] = field(default_factory=list)

    @property
    def config(self) -> QbitConfig:
        return QbitConfig(
            host=f"http://127.0.0.1:{self.port}",
            username=f"ident-{_MARK}",
            password=f"secret-{_MARK}",
        )


@pytest.fixture
def login_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_LoginServer]:
    """A loopback qBittorrent answering every request with one fixed
    status and body, a version in place of an accepted login's body, and
    listing the requests it received."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.delenv("QBITTORRENTAPI_API_KEY", raising=False)
    answer = _LoginServer(port=0)

    class _Handler(BaseHTTPRequestHandler):
        timeout = 2.0

        def _answer(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            answer.requests.append((self.command, self.path))
            status, body = answer.status, answer.body
            if self.path == _LOGIN:
                time.sleep(answer.login_delay)
                if body == b"Ok.":
                    answer.expired = False
            elif answer.expired or answer.denied:
                status, body = 403, b"Forbidden"
            elif self.path.endswith("/app/version") and body == b"Ok.":
                body = b"v5.2.0"
            self.send_response(status)
            if answer.location is not None:
                self.send_header("Location", answer.location)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _answer

        def log_message(self, format: str, *args: object) -> None:
            """Keep per-request log lines out of the test output."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    answer.port = server.server_port
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield answer
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _closed_port_config() -> QbitConfig:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return QbitConfig(
        host=f"http://127.0.0.1:{port}", username="someone", password="s3cret"
    )


def _refusal(config: QbitConfig) -> Exception:
    with pytest.raises(Exception) as raised:
        create_qbit_client(config, request_timeout=5.0)
    return raised.value


@pytest.mark.parametrize(("status", "body", "expected"), _REFUSALS)
def test_a_refused_login_is_classified_and_sent_once(
    login_server: _LoginServer, status: int, body: bytes, expected: type
) -> None:
    login_server.status, login_server.body = status, body

    error = _refusal(login_server.config)

    assert type(error) is expected
    assert login_server.requests == [("POST", _LOGIN)]


def test_a_ban_met_by_the_librarys_own_login_is_reported_as_one(
    login_server: _LoginServer,
) -> None:
    client = create_qbit_client(login_server.config, request_timeout=5.0)
    login_server.status, login_server.body = 403, _BAN_BODY

    # The library logs in again on this 403, and the login is what gets it.
    with pytest.raises(QbitBannedError) as raised:
        client.app_version()

    assert is_refused_login(raised.value)
    assert login_server.requests.count(("POST", _LOGIN)) == 2


def _at_once(count: int, call: Callable[[], object]) -> list[object]:
    """Run `call` on `count` threads released together: what each one got."""
    barrier = threading.Barrier(count)
    outcomes: list[object] = []

    def run() -> None:
        barrier.wait(timeout=10)
        try:
            outcomes.append(call())
        except Exception as error:
            outcomes.append(error)

    threads = [threading.Thread(target=run, daemon=True) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert len(outcomes) == count, "a call is still waiting"
    return outcomes


def test_calls_losing_the_session_together_send_one_refused_login(
    login_server: _LoginServer,
) -> None:
    client = create_qbit_client(login_server.config, request_timeout=5.0)
    login_server.expired, login_server.body = True, b"Fails."
    login_server.login_delay = 0.3

    outcomes = _at_once(5, client.app_version)

    assert [type(o) for o in outcomes] == [QbitAuthenticationError] * 5
    # the accepted login that built the client, then the refused one
    assert login_server.requests.count(("POST", _LOGIN)) == 2


def test_calls_losing_the_session_together_all_get_it_back(
    login_server: _LoginServer,
) -> None:
    client = create_qbit_client(login_server.config, request_timeout=5.0)
    login_server.expired, login_server.login_delay = True, 0.05

    assert _at_once(5, client.app_version) == ["v5.2.0"] * 5


def test_parallel_mcp_calls_losing_the_session_send_one_refused_login(
    login_server: _LoginServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mcp")
    from mcp import Client

    import qbit_ops.mcp.server as mcp_server

    config = login_server.config
    monkeypatch.setenv("QBIT_HOST", config.host)
    monkeypatch.setenv("QBIT_USER", config.username)
    monkeypatch.setenv("QBIT_PASSWORD", config.password)
    monkeypatch.delenv("QBIT_API_KEY", raising=False)
    monkeypatch.setattr(mcp_server, "_cached_client", None)
    mcp_server._client()  # the login is accepted and the client is cached
    login_server.expired, login_server.body = True, b"Fails."
    login_server.login_delay = 0.3

    async def five() -> list[Any]:
        async with Client(mcp_server.server) as client:
            calls = [client.call_tool("library_summary", {}) for _ in range(5)]
            return await asyncio.gather(*calls)

    results = asyncio.run(five())

    assert [result.is_error for result in results] == [True] * 5
    assert login_server.requests.count(("POST", _LOGIN)) == 2


def test_a_403_on_a_request_alone_is_not_a_refused_login() -> None:
    assert not is_refused_login(qbittorrentapi.Forbidden403Error())
    assert not is_refused_login(QbitAuthenticationError("session ended"))


def test_a_ban_is_an_authentication_failure_for_every_consumer() -> None:
    assert issubclass(QbitBannedError, QbitAuthenticationError)


def test_bad_credentials_a_ban_and_no_server_say_three_different_things(
    login_server: _LoginServer,
) -> None:
    messages = {}
    for name, status, body in (
        ("banned", 403, _BAN_BODY),
        ("credentials", 200, b"Fails."),
    ):
        login_server.status, login_server.body = status, body
        messages[name] = str(_refusal(login_server.config))
    unreachable = _refusal(_closed_port_config())
    messages["unreachable"] = str(unreachable)

    assert isinstance(unreachable, QbitConnectionError)
    assert len(set(messages.values())) == 3
    assert "banned" in messages["banned"]
    assert "one hour" in messages["banned"]
    assert "banned" not in messages["credentials"]
    assert "banned" not in messages["unreachable"]


@pytest.mark.parametrize(("status", "body", "expected"), _REFUSALS)
def test_a_refused_login_shows_nothing_of_the_server_or_the_credentials(
    login_server: _LoginServer, status: int, body: bytes, expected: type
) -> None:
    login_server.status = status
    login_server.body = body + f" body-{_MARK}".encode()

    error = _refusal(login_server.config)

    trace = "".join(traceback.format_exception(error))
    assert expected.__name__ in trace
    assert _MARK not in trace


@pytest.mark.parametrize("status", [400, 404, 500])
def test_a_login_that_fails_otherwise_keeps_the_server_body_out_of_the_trace(
    login_server: _LoginServer, status: int
) -> None:
    """The password is not masked in a response (a common word would damage
    valid data), so the cause that carries the received body is dropped."""
    login_server.status = status
    login_server.body = f"echo body-{_MARK}".encode()

    error = _refusal(login_server.config)

    assert isinstance(error, QbitConnectionError)
    assert _MARK not in "".join(traceback.format_exception(error))


@pytest.mark.parametrize(
    "location",
    [
        f"http://ident-{_MARK}:pw-{_MARK}@[bad/path-{_MARK}?query-{_MARK}=1",
        f"https://ident-{_MARK}@host:99999/path-{_MARK}?query-{_MARK}=1",
        f"/caf\xe9/path-{_MARK}?query-{_MARK}=1",
        f"ftp://ident-{_MARK}/path-{_MARK}?query-{_MARK}=1",
    ],
)
def test_an_unreadable_redirect_leaves_nothing_of_its_target_in_the_trace(
    fakes: _Fakes, location: str
) -> None:
    fakes.tls.routes[("POST", _LOGIN)] = (307, location)

    error = _refusal(_config(fakes.tls, "https"))

    assert isinstance(error, QbitConnectionError)
    trace = "".join(traceback.format_exception(error))
    assert _RedirectRefused.__name__ in trace
    assert _MARK not in trace


@pytest.mark.parametrize(
    "command",
    [
        ["doctor", "--format", "json"],
        ["status"],
        ["version"],
        ["connection", "check"],
        ["torrents", "list"],
    ],
    ids=lambda command: command[0],
)
@pytest.mark.parametrize(("status", "body", "_"), _REFUSALS)
def test_a_command_sends_one_login_when_it_is_refused(
    login_server: _LoginServer,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    command: list[str],
    status: int,
    body: bytes,
    _: type,
) -> None:
    login_server.status, login_server.body = status, body
    monkeypatch.setenv("QBIT_HOST", login_server.config.host)

    runner.invoke(app, command)

    assert login_server.requests == [("POST", _LOGIN)]


def test_a_ban_exits_like_bad_credentials_and_doctor_names_it(
    login_server: _LoginServer,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    monkeypatch.setenv("QBIT_HOST", login_server.config.host)
    outcomes = []
    for status, body in ((403, _BAN_BODY), (200, b"Fails.")):
        login_server.status, login_server.body = status, body
        listed = runner.invoke(app, ["torrents", "list"])
        failure = error_boundary.last_app_error
        assert failure is not None
        diagnosed = runner.invoke(app, ["doctor", "--format", "json"])
        check = {c["code"]: c for c in json.loads(diagnosed.stdout)["checks"]}[
            "CONN002"
        ]
        outcomes.append(
            (listed.exit_code, failure.category, diagnosed.exit_code, check)
        )

    banned, refused = outcomes
    assert banned[:3] == refused[:3]
    assert banned[1] is ErrorCategory.AUTHENTICATION
    assert banned[3]["status"] == refused[3]["status"] == "fail"
    assert "banned" in banned[3]["message"]
    assert banned[3]["remediation"] != refused[3]["remediation"]


# --- a login answered by something else, such as a proxy page

# A server that copies what it received: the password is in the page.
_PAGE = f"<html>body-{_MARK} secret-{_MARK}</html>".encode()


@pytest.mark.parametrize(
    "page",
    [_PAGE, b"\n  <!DOCTYPE html>" + _PAGE, b"\xef\xbb\xbf" + _PAGE],
    ids=["html", "blanks-first", "byte-order-mark"],
)
def test_a_page_answering_the_login_is_not_a_refusal_and_is_not_kept(
    login_server: _LoginServer, page: bytes
) -> None:
    client = create_qbit_client(login_server.config, request_timeout=5.0)
    login_server.expired, login_server.body = True, page

    for _ in range(2):
        with pytest.raises(QbitConnectionError) as raised:
            client.app_version()
        assert not is_refused_login(raised.value)
        assert "could not be read" in str(raised.value)
        trace = "".join(traceback.format_exception(raised.value))
        assert _MARK not in trace
    login_server.body = b"Ok."

    assert client.app_version() == "v5.2.0"
    assert login_server.requests.count(("POST", _LOGIN)) == 4


def test_a_login_redirected_to_a_page_is_not_a_refusal(
    fakes: _Fakes,
) -> None:
    fake = fakes.plain_front
    fake.routes[("POST", _LOGIN)] = (302, "/portal")
    fake.answers[("GET", "/portal")] = (200, _PAGE)

    error = _refusal(_config(fake, "http"))

    assert type(error) is QbitConnectionError
    assert not is_refused_login(error)
    assert _MARK not in "".join(traceback.format_exception(error))


@pytest.mark.parametrize(
    ("command", "exit_code", "said"),
    [
        (["doctor", "--format", "json"], DoctorExitCode.FAILURE, True),
        (["status"], StatusExitCode.UNAVAILABLE, True),
        # `version` reports an unreachable instance without a sentence.
        (["version"], ExitCode.SUCCESS, False),
        (["connection", "check"], ExitCode.ERROR, True),
        (["torrents", "list"], ExitCode.ERROR, True),
    ],
    ids=["doctor", "status", "version", "connection", "torrents"],
)
def test_a_command_reads_a_page_on_the_login_as_no_answer(
    login_server: _LoginServer,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    command: list[str],
    exit_code: int,
    said: bool,
) -> None:
    login_server.body = _PAGE
    monkeypatch.setenv("QBIT_HOST", login_server.config.host)

    result = runner.invoke(app, command)

    assert result.exit_code == exit_code
    assert ("could not be read" in result.output) is said
    assert _MARK not in result.output


# --- API key ---------------------------------------------------------------

# Built here, never written whole, so no scanner reads it as a real key.
_KEY = "qbt_" + "unit" + "-test-" + "marker"
_VERSION = ("GET", "/api/v2/app/webapiVersion")


def _key_config(fake: _FakeQbit, host: str | None = None) -> QbitConfig:
    return QbitConfig(
        host=host or f"http://127.0.0.1:{fake.port}", api_key=_KEY
    )


def _authorizations(fake: _FakeQbit) -> list[tuple[str, str | None]]:
    """`(method, Authorization)` of every request but the scheme probe."""
    return [
        (method, headers.get("authorization"))
        for method, _, headers in fake.received
        if method != "HEAD"
    ]


def _probe_authorizations(fake: _FakeQbit) -> list[str | None]:
    return [
        headers.get("authorization")
        for method, _, headers in fake.received
        if method == "HEAD"
    ]


def test_a_key_is_sent_as_a_bearer_and_never_logs_in(fakes: _Fakes) -> None:
    fake = fakes.plain_front
    fake.answers[_VERSION] = (200, b"2.14.1")

    client = create_qbit_client(_key_config(fake), request_timeout=5.0)
    client.app_version()
    client.auth_log_out()

    assert [(m, p) for m, p, _ in fake.received if m != "HEAD"] == [
        _VERSION,
        ("GET", "/api/v2/app/version"),
    ]
    assert {value for _, value in _authorizations(fake)} == {f"Bearer {_KEY}"}


def test_the_scheme_probe_never_carries_the_key(fakes: _Fakes) -> None:
    fake = fakes.plain_front
    fake.answers[_VERSION] = (200, b"2.14.1")

    create_qbit_client(
        _key_config(fake, host=f"127.0.0.1:{fake.port}"), request_timeout=5.0
    )

    assert set(_probe_authorizations(fake)) == {None}
    assert _authorizations(fake) == [("GET", f"Bearer {_KEY}")]


def test_the_library_environment_key_has_no_effect(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = "qbt_" + "from-the-library-environment"
    monkeypatch.setenv("QBITTORRENTAPI_API_KEY", other)
    fake = fakes.plain_front
    fake.answers[_VERSION] = (200, b"2.14.1")

    create_qbit_client(_key_config(fake), request_timeout=5.0)
    create_qbit_client(_config(fake, "http"), request_timeout=5.0)

    assert _authorizations(fake) == [
        ("GET", f"Bearer {_KEY}"),
        ("POST", None),
    ]
    assert _LOGIN in [path for _, path, _ in fake.received]


def test_a_netrc_entry_does_not_replace_the_key(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    netrc = tmp_path / ".netrc"
    netrc.write_text("machine 127.0.0.1 login someone password other\n")
    netrc.chmod(0o600)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("NETRC", raising=False)
    fake = fakes.plain_front
    fake.answers[_VERSION] = (200, b"2.14.1")

    create_qbit_client(_key_config(fake), request_timeout=5.0)

    assert _authorizations(fake) == [("GET", f"Bearer {_KEY}")]


@pytest.mark.parametrize(
    "bad", ["qbt_a\nb", "qbt_a\rb", "qbt_a\x00b", "qbt_a\x7fb", "qbt_\u4e2d"]
)
def test_a_key_that_cannot_be_a_header_is_refused_before_sending(
    fakes: _Fakes, bad: str
) -> None:
    with pytest.raises(InvalidInputError) as raised:
        create_qbit_client(
            QbitConfig(host=fakes.plain_front.url("http", ""), api_key=bad)
        )

    assert "qbt_" not in str(raised.value)
    assert fakes.plain_front.received == []


@pytest.mark.parametrize("bad", ["qbt_a\nb", "qbt_\u4e2dx"])
def test_a_key_that_cannot_be_sent_is_a_configuration_error_everywhere(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    caplog: pytest.LogCaptureFixture,
    bad: str,
) -> None:
    """Found at load, before anything is sent, and said as a configuration
    error by the commands, the TUI and the MCP server, never as an internal
    error, and without the key."""
    pytest.importorskip("mcp")
    import qbit_ops.mcp.server as mcp_server

    monkeypatch.setenv(
        "QBIT_HOST", f"http://127.0.0.1:{fakes.plain_front.port}"
    )
    monkeypatch.setenv("QBIT_API_KEY", bad)
    seen: list[str] = []

    for command in (["status"], ["torrents", "list"], ["doctor"]):
        result = runner.invoke(app, command)
        seen += [result.stdout, result.stderr, _chain(result.exception)]
        shown = result.stdout + result.stderr
        # A configuration error exits 4 everywhere but `doctor`, whose 2
        # says its report holds a critical finding.
        assert result.exit_code == {"doctor": 2}.get(command[0], 4)
        assert "QBIT_API_KEY" in shown
        assert "Internal error" not in shown

    controller = TuiController()
    controller.refresh()
    assert controller.state.connection is ConnectionState.CONFIG_FAILED
    seen.append(repr(controller.state.last_error))

    monkeypatch.setattr(mcp_server, "_cached_client", None)
    with pytest.raises(Exception, match="Error executing tool") as raised:
        asyncio.run(mcp_server.server.call_tool("library_summary", {}))
    seen += [_chain(raised.value), caplog.text]

    assert "QBIT_API_KEY" in "\n".join(seen)
    assert "qbt_" not in "\n".join(seen)
    assert fakes.plain_front.received == []


def test_a_redirect_to_http_never_gets_the_key(fakes: _Fakes) -> None:
    fakes.tls.routes[_VERSION] = (307, fakes.plain_target.url("http", "/hop"))

    with pytest.raises(QbitConnectionError, match="redirect"):
        create_qbit_client(
            _key_config(fakes.tls, f"https://127.0.0.1:{fakes.tls.port}"),
            request_timeout=5.0,
        )

    assert fakes.plain_target.received == []


def test_a_config_shows_neither_the_key_nor_the_password() -> None:
    shown = repr(
        QbitConfig(host="http://h", username="u", password="pw", api_key=_KEY)
    )

    assert _KEY not in shown
    assert "pw" not in shown


# --- the key is proved by one request, and a refusal names its cause --------

_AUTH_PATHS = ("/api/v2/auth/login", "/api/v2/auth/logout")


def _no_login(fake: _FakeQbit) -> bool:
    return not any(path in _AUTH_PATHS for _, path, _ in fake.received)


@pytest.mark.parametrize(
    ("status", "body"),
    [(401, b"Unauthorized"), (403, b"Forbidden")],
)
def test_a_refused_key_is_an_authentication_failure_not_a_ban(
    fakes: _Fakes, status: int, body: bytes
) -> None:
    fake = fakes.plain_front
    fake.answers[_VERSION] = (status, body)

    error = _refusal(_key_config(fake))

    assert type(error) is QbitAuthenticationError
    assert "API key" in str(error)
    assert "5.2" in str(error)
    assert _KEY not in str(error)
    assert [(m, p) for m, p, _ in fake.received if m != "HEAD"] == [_VERSION]
    assert _no_login(fake)


def test_a_pre_5_2_answer_names_the_version_and_points_to_the_password(
    fakes: _Fakes,
) -> None:
    """qBittorrent 5.1 ignores the bearer: when it dispenses the login, it
    answers the request with its own Web API version."""
    fake = fakes.plain_front
    fake.answers[_VERSION] = (200, b"2.11.4")

    error = _refusal(_key_config(fake))

    assert type(error) is QbitAuthenticationError
    assert "2.11.4" in str(error)
    assert "QBIT_USER" in str(error)
    assert "QBIT_PASSWORD" in str(error)
    assert [(m, p) for m, p, _ in fake.received if m != "HEAD"] == [_VERSION]
    assert _no_login(fake)


@pytest.mark.parametrize("version", [b"2.14.1", b"2.17", b"v2.17.0"])
def test_a_version_that_takes_a_key_is_accepted(
    fakes: _Fakes, version: bytes
) -> None:
    fake = fakes.plain_front
    fake.answers[_VERSION] = (200, version)

    create_qbit_client(_key_config(fake), request_timeout=5.0)

    assert [(m, p) for m, p, _ in fake.received if m != "HEAD"] == [_VERSION]


@pytest.mark.parametrize("version", [b" 2.14.1\n", b"\t2.17 "])
def test_a_version_with_whitespace_around_it_is_a_version(
    fakes: _Fakes, version: bytes
) -> None:
    fake = fakes.plain_front
    fake.answers[_VERSION] = (200, version)

    create_qbit_client(_key_config(fake), request_timeout=5.0)


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"   ",
        b"<html><body>Welcome to nginx 1.2</body></html>",
        b"nginx 1.2",
        b"2.14.1 and more",
        b"Ok.",
    ],
)
def test_an_answer_that_is_not_a_version_is_not_a_good_key(
    fakes: _Fakes, body: bytes
) -> None:
    """A proxy page or an empty answer proves nothing about the key, and a
    number inside a page is not the Web API version."""
    fake = fakes.plain_front
    fake.answers[_VERSION] = (200, body)

    error = _refusal(_key_config(fake))

    assert type(error) is QbitConnectionError
    assert "did not answer like qBittorrent" in str(error)
    assert "QBIT_HOST" in str(error)
    assert not any(word in str(error) for word in ("nginx", "html", "2.14.1"))
    assert _no_login(fake)


def test_a_client_library_without_the_key_attribute_fails_before_sending(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _WithoutKey(qbittorrentapi.Client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            del self._api_key

    monkeypatch.setattr(qbittorrentapi, "Client", _WithoutKey)

    error = _refusal(_key_config(fakes.plain_front))

    assert type(error) is QbitConnectionError
    assert "qbittorrent-api" in str(error)
    assert fakes.plain_front.received == []


def test_an_unreachable_server_is_a_connection_failure_with_a_key() -> None:
    config = _closed_port_config()
    config = QbitConfig(host=config.host, api_key=_KEY)

    error = _refusal(config)

    assert type(error) is QbitConnectionError
    assert "Unable to connect" in str(error)
    assert _KEY not in str(error)


def test_an_untrusted_certificate_is_named_apart_from_an_unreachable_host(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("REQUESTS_CA_BUNDLE")

    error = _refusal(
        _key_config(fakes.tls, f"https://127.0.0.1:{fakes.tls.port}")
    )

    assert type(error) is QbitConnectionError
    assert "certificate" in str(error)
    assert fakes.tls.received == []


def _tui_controller(config: QbitConfig) -> TuiController:
    return TuiController(
        client_factory=lambda: create_qbit_client(config, request_timeout=5.0)
    )


def _non_probe(fake: _FakeQbit) -> list[tuple[str, str]]:
    return [(m, p) for m, p, _ in fake.received if m != "HEAD"]


def test_the_tui_sends_a_refused_key_once_and_never_logs_in(
    fakes: _Fakes,
) -> None:
    fake = fakes.plain_front
    fake.answers[_VERSION] = (403, b"Forbidden")
    controller = _tui_controller(_key_config(fake))

    for _ in range(3):
        controller.refresh()
    with pytest.raises(QbitAuthenticationError):
        controller.collect_instance_lists()
    with pytest.raises(QbitAuthenticationError):
        controller.collect_transfer_rates()

    assert controller.state.connection is ConnectionState.AUTH_FAILED
    assert _non_probe(fake) == [_VERSION]


def test_a_key_revoked_on_an_open_session_is_checked_once_then_kept(
    fakes: _Fakes,
) -> None:
    fake = fakes.plain_front
    controller = _tui_controller(_key_config(fake))
    with controller._remote_operation():
        pass  # the key is accepted and the session is open
    fake.revoked = True
    fake.received.clear()

    for _ in range(4):
        controller.refresh()

    assert controller.state.connection is ConnectionState.AUTH_FAILED
    assert controller.state.last_error is not None
    assert controller.state.last_error.category is ErrorCategory.AUTHENTICATION
    # the request that finds the key revoked, then the one check that refuses
    # it again
    assert len(_non_probe(fake)) == 2
    assert _no_login(fake)


# --- the key leaves no trace, by cause and by surface -----------------------


_LEAK_CAUSES = ["401", "403", "pre-5.2", "unreachable", "certificate"]


def _leak_host(
    cause: str, fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> str:
    """Point at the server that fails for `cause`, and return its host. A
    server that answers is `plain_front`; the certificate cause is the https
    one, its authority no longer trusted."""
    if cause == "certificate":
        monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
        return f"https://127.0.0.1:{fakes.tls.port}"
    if cause == "unreachable":
        return _closed_port_config().host
    fakes.plain_front.answers[_VERSION] = {
        "401": (401, b"Unauthorized"),
        "403": (403, b"Forbidden"),
        "pre-5.2": (200, b"2.11.4"),
    }[cause]
    return f"http://127.0.0.1:{fakes.plain_front.port}"


def _chain(error: BaseException | None) -> str:
    """The error as a trace shows it, `__cause__` and `__context__` included."""
    if error is None:
        return ""
    return "".join(traceback.format_exception(error)) + repr(error)


@pytest.mark.parametrize("cause", _LEAK_CAUSES)
def test_the_key_is_in_no_output_whatever_refuses_it(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    cause: str,
) -> None:
    host = _leak_host(cause, fakes, monkeypatch)
    monkeypatch.setenv("QBIT_HOST", host)
    monkeypatch.setenv("QBIT_API_KEY", _KEY)
    seen: list[str] = []

    for command in (
        ["torrents", "list"],
        ["status"],
        ["connection", "check"],
        ["doctor"],
        ["doctor", "--format", "json"],
        ["doctor", "--format", "csv"],
    ):
        result = runner.invoke(app, command)
        seen += [result.stdout, result.stderr, _chain(result.exception)]
        seen.append(repr(error_boundary.last_app_error))
    seen.append(_chain(_refusal(QbitConfig(host=host, api_key=_KEY))))

    assert _KEY not in "\n".join(seen)
    stored = [
        path
        for path in Path(os.environ["HOME"]).rglob("*")
        if path.is_file() and _KEY.encode() in path.read_bytes()
    ]
    assert stored == [], "the key reached a cache or a state file"
    assert _no_login(fakes.plain_front) and _no_login(fakes.tls)


_ECHOES = [
    # (status, from the opening?) -- a server that sends back what it got.
    (200, True),
    (400, True),
    (401, True),
    (403, True),
    (404, True),
    (500, True),
    (200, False),
    (500, False),
]


@pytest.mark.parametrize(("status", "from_opening"), _ECHOES)
def test_a_server_that_echoes_what_it_received_gets_the_key_back_nowhere(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
    tmp_path: Path,
    status: int,
    from_opening: bool,
) -> None:
    """The key is masked where the response enters, so no text built from
    it (an error, a doctor report, the MCP server's log, the TUI) carries
    it, whether the server answers the opening or only what comes after."""
    pytest.importorskip("mcp")
    import qbit_ops.mcp.server as mcp_server

    fake = fakes.plain_front
    fake.echo = status
    if not from_opening:
        fake.echo_skip = {_VERSION[1]}
    monkeypatch.setenv("QBIT_HOST", f"http://127.0.0.1:{fake.port}")
    monkeypatch.setenv("QBIT_API_KEY", _KEY)
    seen: list[str] = []

    for command in (
        ["torrents", "list"],
        ["status"],
        ["status", "--format", "json"],
        ["backup", "export"],
        ["doctor"],
        ["doctor", "--format", "json"],
        ["doctor", "--format", "csv"],
    ):
        result = runner.invoke(app, command)
        seen += [result.stdout, result.stderr, _chain(result.exception)]
        seen.append(repr(error_boundary.last_app_error))

    monkeypatch.setattr(mcp_server, "_cached_client", None)
    with pytest.raises(Exception, match="Error executing tool") as raised:
        asyncio.run(mcp_server.server.call_tool("library_summary", {}))
    seen += [_chain(raised.value), caplog.text, capfd.readouterr().err]

    controller = _tui_controller(_key_config(fake))
    try:
        controller.refresh()
    except Exception as unclassified:  # noqa: BLE001
        seen.append(_chain(unclassified))
    seen.append(repr(controller.state))
    if from_opening:
        seen.append(_chain(_refusal(_key_config(fake))))
    else:
        client = create_qbit_client(_key_config(fake), request_timeout=5.0)
        with pytest.raises(Exception) as later:  # noqa: B017
            client.torrents_info()
        seen.append(_chain(later.value))

    assert "".join(seen) != ""
    assert _KEY not in "\n".join(seen)
    assert _no_login(fake)


@pytest.mark.parametrize(
    ("cause", "sent"),
    [("401", 1), ("403", 1), ("pre-5.2", 1), ("unreachable", 0)],
)
def test_a_refused_key_is_sent_once_by_a_command_and_by_the_mcp_server(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    caplog: pytest.LogCaptureFixture,
    cause: str,
    sent: int,
) -> None:
    pytest.importorskip("mcp")
    import qbit_ops.mcp.server as mcp_server

    fake = fakes.plain_front
    monkeypatch.setenv("QBIT_HOST", _leak_host(cause, fakes, monkeypatch))
    monkeypatch.setenv("QBIT_API_KEY", _KEY)

    runner.invoke(app, ["torrents", "list"])
    from_a_command = len(_non_probe(fake))
    fake.received.clear()
    monkeypatch.setattr(mcp_server, "_cached_client", None)
    with pytest.raises(Exception) as raised:
        asyncio.run(mcp_server.server.call_tool("library_summary", {}))

    assert from_a_command == sent
    assert len(_non_probe(fake)) == sent
    assert _no_login(fake)
    assert "Error executing tool library_summary" in str(raised.value)
    assert _KEY not in _chain(raised.value) + caplog.text


def test_doctor_names_the_method_and_the_variables_it_ignores(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, runner: CliRunner
) -> None:
    monkeypatch.setenv(
        "QBIT_HOST", f"http://127.0.0.1:{fakes.plain_front.port}"
    )
    monkeypatch.setenv("QBIT_API_KEY", _KEY)
    monkeypatch.setenv("QBIT_USER", "someone")
    monkeypatch.setenv("QBIT_PASSWORD", "s3cret")

    both = runner.invoke(app, ["doctor", "--format", "json"])
    monkeypatch.delenv("QBIT_USER")
    monkeypatch.delenv("QBIT_PASSWORD")
    alone = runner.invoke(app, ["doctor", "--format", "json"])

    def message(result: Any) -> str:
        checks = {c["code"]: c for c in json.loads(result.stdout)["checks"]}
        return checks["CFG004"]["message"]

    assert "API key" in message(both)
    assert "QBIT_USER and QBIT_PASSWORD are set and ignored" in message(both)
    assert "ignored" not in message(alone)


@pytest.mark.parametrize(("status", "body", "_"), _REFUSALS)
def test_a_refused_login_is_sent_once_by_the_mcp_server_and_by_watch(
    login_server: _LoginServer,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    body: bytes,
    _: type,
) -> None:
    pytest.importorskip("mcp")
    import qbit_ops.mcp.server as mcp_server
    from qbit_ops.cli.commands.status import (
        _collect_status_snapshot_for_watch,
        _WatchClient,
    )

    login_server.status, login_server.body = status, body
    monkeypatch.setenv("QBIT_HOST", login_server.config.host)
    monkeypatch.delenv("QBIT_API_KEY", raising=False)
    monkeypatch.setattr(mcp_server, "_cached_client", None)

    with pytest.raises(Exception, match="Error executing tool"):
        asyncio.run(mcp_server.server.call_tool("library_summary", {}))
    assert login_server.requests == [("POST", _LOGIN)]

    login_server.requests.clear()
    watched = _WatchClient(login_server.config.host)
    for _cycle in range(3):
        _collect_status_snapshot_for_watch(watched)
    assert login_server.requests == [("POST", _LOGIN)]


# --- a key revoked mid-way, a Web API too old, and the watch's memory -------


def test_a_key_revoked_mid_way_is_sent_once_more_by_watch_then_kept(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qbit_ops.cli.commands.status import (
        _collect_status_snapshot_for_watch,
        _WatchClient,
    )

    fake = fakes.plain_front
    monkeypatch.setenv("QBIT_HOST", f"http://127.0.0.1:{fake.port}")
    monkeypatch.setenv("QBIT_API_KEY", _KEY)
    watched = _WatchClient(f"http://127.0.0.1:{fake.port}")
    watched.get()  # the key is accepted and the session is open
    fake.revoked = True
    fake.received.clear()
    sent: list[int] = []

    for _cycle in range(4):
        _collect_status_snapshot_for_watch(watched)
        sent.append(len(_non_probe(fake)))

    # the request that finds the key revoked, then the one check that refuses
    # it again: the next cycles send nothing
    assert sent[0] > 0
    assert sent[1] == sent[0] + 1
    assert sent[2:] == [sent[1]] * 2
    assert _no_login(fake)


def test_a_key_revoked_mid_way_is_sent_once_more_by_the_mcp_server(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mcp")
    import qbit_ops.mcp.server as mcp_server

    fake = fakes.plain_front
    monkeypatch.setenv("QBIT_HOST", f"http://127.0.0.1:{fake.port}")
    monkeypatch.setenv("QBIT_API_KEY", _KEY)
    monkeypatch.setattr(mcp_server, "_cached_client", None)
    mcp_server._client()  # the key is accepted and the client is cached
    fake.revoked = True
    fake.received.clear()

    with pytest.raises(Exception, match="Error executing tool"):
        asyncio.run(mcp_server.server.call_tool("library_summary", {}))
    # the tool's own requests, then the one check that refuses the key again
    first = len(_non_probe(fake))
    assert _non_probe(fake)[-1] == _VERSION

    with pytest.raises(Exception, match="Error executing tool"):
        asyncio.run(mcp_server.server.call_tool("library_summary", {}))
    assert len(_non_probe(fake)) == first  # the refusal is kept
    assert _no_login(fake)


def test_the_watch_keeps_a_refusal_without_piling_up_its_traceback(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qbit_ops.cli.commands.status import _WatchClient

    fake = fakes.plain_front
    fake.answers[_VERSION] = (403, b"Forbidden")
    monkeypatch.setenv("QBIT_HOST", f"http://127.0.0.1:{fake.port}")
    monkeypatch.setenv("QBIT_API_KEY", _KEY)
    watched = _WatchClient(f"http://127.0.0.1:{fake.port}")
    depths: list[int] = []

    for _cycle in range(5):
        with pytest.raises(QbitAuthenticationError) as raised:
            watched.get()
        depths.append(len(traceback.extract_tb(raised.value.__traceback__)))

    assert depths[1:] == [depths[1]] * 4
    assert len(_non_probe(fake)) == 1


def test_the_watch_keeps_only_a_refusal_and_retries_a_failed_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qbit_ops.cli.commands.status import _WatchClient

    client = object()
    attempts: list[int] = []

    def create(**_: object) -> object:
        attempts.append(1)
        if len(attempts) == 1:
            raise QbitConnectionError("Unable to connect")
        return client

    monkeypatch.setattr(
        error_boundary, "load_qbit_config", lambda: QbitConfig("http://fake")
    )
    monkeypatch.setattr(error_boundary, "create_qbit_client", create)
    watched = _WatchClient("http://fake")

    with pytest.raises(QbitConnectionError):
        watched.get()

    assert watched.get() is client
    assert len(attempts) == 2


def test_a_web_api_just_below_the_minimum_is_refused(fakes: _Fakes) -> None:
    fake = fakes.plain_front
    fake.answers[_VERSION] = (200, b"2.14.0")

    error = _refusal(_key_config(fake))

    assert type(error) is QbitAuthenticationError
    assert "2.14.0" in str(error)
    assert "QBIT_USER" in str(error)
    assert "QBIT_PASSWORD" in str(error)
    assert len(_non_probe(fake)) == 1
    assert _no_login(fake)


# --- round 2: a login copied back, the order of the hooks, the library ------

_PASSWORD = "pw" + "-unit-" + "marker"


@pytest.mark.parametrize(
    ("status", "answered_first"), [(400, 1), (404, 1), (500, 1), (200, 0)]
)
def test_a_server_that_copies_the_login_back_returns_the_password_nowhere(
    fakes: _Fakes,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
    status: int,
    answered_first: int,
) -> None:
    """After a 403 the library signs in again by itself, and a server that
    puts the login it received into its error answer would hand the password
    to every text built from it."""
    pytest.importorskip("mcp")
    import qbit_ops.mcp.server as mcp_server

    fake = fakes.plain_front
    fake.forbid_gets = True
    fake.echo_login = (status, answered_first)
    host = f"http://127.0.0.1:{fake.port}"
    monkeypatch.setenv("QBIT_HOST", host)
    monkeypatch.setenv("QBIT_USER", "someone")
    monkeypatch.setenv("QBIT_PASSWORD", _PASSWORD)
    monkeypatch.delenv("QBIT_API_KEY", raising=False)
    seen: list[str] = []

    for command in (
        ["torrents", "list"],
        ["status"],
        ["status", "--format", "json"],
        ["doctor"],
        ["doctor", "--format", "json"],
    ):
        fake.logins = 0
        result = runner.invoke(app, command)
        seen += [result.stdout, result.stderr, _chain(result.exception)]
        seen.append(repr(error_boundary.last_app_error))

    fake.logins = 0
    config = QbitConfig(host=host, username="someone", password=_PASSWORD)
    try:
        client = create_qbit_client(config, request_timeout=5.0)
        client.torrents_info()
    except Exception as error:  # noqa: BLE001
        seen.append(_chain(error))

    fake.logins = 0
    monkeypatch.setattr(mcp_server, "_cached_client", None)
    with pytest.raises(Exception, match="Error executing tool") as raised:
        asyncio.run(mcp_server.server.call_tool("library_summary", {}))
    seen += [_chain(raised.value), caplog.text, capfd.readouterr().err]

    assert "".join(seen) != ""
    assert _PASSWORD not in "\n".join(seen)


def test_the_masking_hook_masks_headers_before_an_unreadable_body() -> None:
    class _Unreadable:
        def stream(self, *_: Any, **__: Any) -> Any:
            raise ProtocolError("cut")

        def close(self) -> None: ...

        release_conn = close

    def answer(status: int) -> Response:
        response = Response()
        response.status_code = status
        response.reason = f"echo {_KEY}"
        response.headers["Location"] = "/hop"
        response.headers["X-Echo"] = f"Bearer {_KEY}"
        response.raw = _Unreadable()
        return response

    hook = _masking_hook(_KEY)
    redirect = answer(307)
    assert hook(redirect) is redirect
    failing = answer(500)
    with pytest.raises(requests.exceptions.ChunkedEncodingError):
        hook(failing)

    for response in (redirect, failing):
        assert _KEY not in response.reason
        assert _KEY not in str(dict(response.headers))


def test_the_key_is_masked_before_the_redirect_guard_looks_at_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[dict[str, Any]] = []

    class _KeyClient(_FakeClient):
        _api_key = None

        def app_web_api_version(self) -> str:
            return "v5.2.0"

    def _fake_client(**kwargs: Any) -> _KeyClient:
        received.append(kwargs)
        return _KeyClient(host=kwargs["host"], username="", password="")

    monkeypatch.setattr("qbittorrentapi.Client", _fake_client)

    create_qbit_client(QbitConfig(host="http://qbit.example", api_key=_KEY))

    hooks = received[0]["REQUESTS_ARGS"]["hooks"]["response"]
    assert len(hooks) == 3
    assert hooks[1:] == [_RedirectGuard(), _refuse_unreadable_answer]


def test_a_library_environment_key_it_cannot_ignore_is_refused_before_sending(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _WithoutKey(qbittorrentapi.Client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            del self._api_key

    monkeypatch.setattr(qbittorrentapi, "Client", _WithoutKey)
    monkeypatch.setenv("QBITTORRENTAPI_API_KEY", "env" + "-unit-" + "marker")

    error = _refusal(_config(fakes.plain_front, "http"))

    assert type(error) is QbitConnectionError
    assert "QBITTORRENTAPI_API_KEY" in str(error)
    assert fakes.plain_front.received == []


def test_a_library_without_the_key_attribute_still_takes_a_password(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _WithoutKey(qbittorrentapi.Client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            del self._api_key

    monkeypatch.setattr(qbittorrentapi, "Client", _WithoutKey)

    create_qbit_client(_config(fakes.plain_front, "http"), request_timeout=5.0)

    assert ("POST", _LOGIN) in fakes.plain_front.requests


def test_a_tls_failure_that_is_not_a_refused_certificate_is_not_named_so(
    fakes: _Fakes,
) -> None:
    """An http server reached over https fails the handshake: that is no
    certificate, so the message does not say one was refused."""
    fake = fakes.plain_front

    error = _refusal(_key_config(fake, f"https://127.0.0.1:{fake.port}"))

    assert type(error) is QbitConnectionError
    assert "Unable to connect" in str(error)
    assert "certificate" not in str(error)


def test_a_tls_error_on_an_http_host_is_a_failure_to_connect() -> None:
    try:
        try:
            raise requests.exceptions.SSLError("handshake")
        except requests.exceptions.SSLError:
            raise qbittorrentapi.APIConnectionError("failed") from None
    except qbittorrentapi.APIConnectionError as error:
        failure = _connection_failure(error, _CONFIG)

    assert "Unable to connect" in str(failure)
    assert "certificate" not in str(failure)


async def test_a_programming_error_at_login_is_internal_on_every_surface(
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    import qbit_ops.mcp.server as mcp_server

    def _request(*_: Any, **__: Any) -> Any:
        raise TypeError("boom")

    monkeypatch.setattr("requests.Session.request", _request)
    monkeypatch.setenv("QBIT_HOST", "http://127.0.0.1:1")
    monkeypatch.setenv("QBIT_USER", "someone")
    monkeypatch.setenv("QBIT_PASSWORD", "other")

    listed = await asyncio.to_thread(runner.invoke, app, ["torrents", "list"])
    assert listed.exit_code == ExitCode.INTERNAL

    monkeypatch.setattr(mcp_server, "_cached_client", None)
    with pytest.raises(Exception, match="Error executing tool") as raised:
        await mcp_server.server.call_tool("library_summary", {})
    assert isinstance(raised.value.__cause__, TypeError)


@pytest.mark.parametrize("address", ["127.0.0.1:1", "[::1]:1"])
async def test_the_host_tried_stays_readable_on_the_terminal(
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    address: str,
) -> None:
    monkeypatch.setenv(
        "QBIT_HOST",
        f"http://someone:{_SECRET}@{address}/{_SECRET}?passkey={_SECRET}",
    )
    monkeypatch.setenv("QBIT_USER", "someone")
    monkeypatch.setenv("QBIT_PASSWORD", "other")

    listed = await asyncio.to_thread(runner.invoke, app, ["torrents", "list"])
    assert listed.exit_code == ExitCode.ERROR
    assert address in listed.stderr
    assert "UNMISTAKABLE" not in listed.stdout + listed.stderr


# --- a login refused once a session has ended ----------------------------

_REFUSED_LATER = [
    (401, QbitAuthenticationError),
    (200, QbitAuthenticationError),
    (403, QbitBannedError),
]


def _ends_the_session_then_refuses(
    fake: _FakeQbit, status: int, *, logins_accepted: int = 1
) -> QbitConfig:
    fake.forbid_gets = True
    fake.echo_login = (status, logins_accepted)
    return QbitConfig(f"http://127.0.0.1:{fake.port}", "someone", _PASSWORD)


@pytest.mark.parametrize(("status", "refusal"), _REFUSED_LATER)
def test_a_login_refused_on_an_open_session_is_sent_once(
    fakes: _Fakes, status: int, refusal: type[QbitAuthenticationError]
) -> None:
    fake = fakes.plain_front
    config = _ends_the_session_then_refuses(fake, status)
    client = create_qbit_client(config, request_timeout=5.0)

    for _ in range(4):
        with pytest.raises(QbitAuthenticationError) as raised:
            client.app_version()
        assert type(raised.value) is refusal
        assert _PASSWORD not in _chain(raised.value)

    assert fake.logins == 2  # the one that opened the session, the refused one


@pytest.mark.parametrize(("status", "refusal"), _REFUSED_LATER)
def test_the_tui_stops_at_a_login_refused_on_an_open_session(
    fakes: _Fakes, status: int, refusal: type[QbitAuthenticationError]
) -> None:
    fake = fakes.plain_front
    controller = _tui_controller(_ends_the_session_then_refuses(fake, status))

    controller.refresh()

    assert controller.state.connection is ConnectionState.AUTH_FAILED
    with pytest.raises(refusal):
        controller.collect_refresh()
    assert fake.logins == 2


@pytest.mark.parametrize("logins_accepted", [0, 1], ids=["at-start", "later"])
def test_the_mcp_server_stops_at_the_first_refused_login(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, logins_accepted: int
) -> None:
    pytest.importorskip("mcp")
    import qbit_ops.mcp.server as mcp_server

    config = _ends_the_session_then_refuses(
        fakes.plain_front, 401, logins_accepted=logins_accepted
    )
    monkeypatch.setenv("QBIT_HOST", config.host)
    monkeypatch.setenv("QBIT_USER", config.username)
    monkeypatch.setenv("QBIT_PASSWORD", config.password)
    monkeypatch.setattr(mcp_server, "_cached_client", None)

    requests_sent = []
    for _ in range(4):
        with pytest.raises(Exception, match="Error executing tool"):
            asyncio.run(mcp_server.server.call_tool("library_summary", {}))
        requests_sent.append(len(fakes.plain_front.requests))

    assert fakes.plain_front.logins == logins_accepted + 1
    assert requests_sent == [requests_sent[0]] * 4


_KEY = f"key-{_MARK}"


def _in_the_mode(server: _LoginServer, mode: str) -> QbitConfig:
    if mode == "key":
        server.body = b"2.14.1"
        return QbitConfig(host=server.config.host, api_key=_KEY)
    return server.config


def test_a_version_the_library_cannot_parse_is_an_unreadable_answer() -> None:
    assert is_unreadable_answer(InvalidVersion("<html>"))
    assert not is_unreadable_answer(ValueError("<html>"))


@pytest.mark.parametrize("mode", ["password", "key"])
def test_a_401_names_the_host_check_as_well_as_the_credential(
    login_server: _LoginServer, mode: str
) -> None:
    config = _in_the_mode(login_server, mode)
    login_server.status, login_server.body = 401, b"Unauthorized"

    error = _refusal(config)

    assert type(error) is QbitAuthenticationError
    assert "QBIT_HOST" in str(error)
    assert ("QBIT_API_KEY" if mode == "key" else "QBIT_PASSWORD") in str(error)


def test_a_login_answered_fails_does_not_blame_the_address(
    login_server: _LoginServer,
) -> None:
    login_server.body = b"Fails."

    error = _refusal(login_server.config)

    assert type(error) is QbitAuthenticationError
    assert "QBIT_HOST" not in str(error)


@pytest.mark.parametrize(
    ("mode", "named", "unnamed"),
    [
        ("password", ["QBIT_USER", "QBIT_PASSWORD"], ["QBIT_API_KEY"]),
        ("key", ["QBIT_API_KEY"], ["QBIT_USER", "QBIT_PASSWORD"]),
    ],
)
def test_a_request_refused_mid_run_names_only_the_credential_in_use(
    login_server: _LoginServer,
    mode: str,
    named: list[str],
    unnamed: list[str],
) -> None:
    client = create_qbit_client(
        _in_the_mode(login_server, mode), request_timeout=5.0
    )
    login_server.denied = True

    with pytest.raises(qbittorrentapi.Forbidden403Error) as raised:
        client.torrents_info()
    failure = classify_recoverable_qbit_failure(raised.value)

    assert failure is not None
    assert failure.code == "authentication_failed"
    assert all(name in failure.message for name in named)
    assert not any(name in failure.message for name in unnamed)


@pytest.mark.parametrize("mode", ["password", "key"])
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("location", [None, ""])
def test_a_redirect_that_leads_nowhere_is_not_an_answer(
    login_server: _LoginServer, mode: str, status: int, location: str | None
) -> None:
    config = _in_the_mode(login_server, mode)
    login_server.status = status
    login_server.location = location

    error = _refusal(config)

    assert type(error) is QbitConnectionError
    assert str(status) in str(error) and "QBIT_HOST" in str(error)
    assert len(login_server.requests) == 1


@pytest.mark.parametrize("mode", ["password", "key"])
def test_a_request_redirected_nowhere_is_not_an_answer(
    login_server: _LoginServer, mode: str
) -> None:
    client = create_qbit_client(
        _in_the_mode(login_server, mode), request_timeout=5.0
    )
    login_server.status = 307

    with pytest.raises(qbittorrentapi.APIConnectionError) as raised:
        client.torrents_info()

    assert "QBIT_HOST" in failure_text(raised.value)


@contextlib.contextmanager
def _echoing_login(
    monkeypatch: pytest.MonkeyPatch, status: int, redirect: int | None
) -> Iterator[QbitConfig]:
    """A server that puts the login it received in an error answer, after
    sending it elsewhere when `redirect` is given."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.delenv("QBITTORRENTAPI_API_KEY", raising=False)
    password = f"secret-{_MARK}"

    class _Handler(BaseHTTPRequestHandler):
        timeout = 2.0

        def do_POST(self) -> None:
            sent = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if redirect is not None and self.path == _LOGIN:
                self.send_response(redirect)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(status, password)
            self.send_header("Content-Length", str(len(sent)))
            self.end_headers()
            self.wfile.write(sent)

        def log_message(self, format: str, *args: object) -> None:
            """Keep per-request log lines out of the test output."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield QbitConfig(
            host=f"http://127.0.0.1:{server.server_port}",
            username="someone",
            password=password,
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _raised_chain(error: BaseException | None) -> Iterator[BaseException]:
    seen: set[int] = set()
    pending = [error]
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending += [current.__cause__, current.__context__]


@pytest.mark.parametrize("status", [401, 403, 500])
@pytest.mark.parametrize("redirect", [None, 307, 308])
def test_a_failed_login_keeps_no_password_in_what_it_raises(
    monkeypatch: pytest.MonkeyPatch, status: int, redirect: int | None
) -> None:
    with _echoing_login(monkeypatch, status, redirect) as config:
        error = _refusal(config)

    shown = [str(error), repr(error), *traceback.format_exception(error)]
    for chained in _raised_chain(error):
        shown += [str(chained), repr(chained)]
        response = getattr(chained, "response", None)
        if response is not None:
            shown += [str(response.reason), response.text]
    assert not [part for part in shown if config.password in part]


# What a 200 answer can hold in place of a list of objects.
_PAGE = b"<html><body>UNMISTAKABLE-PROXY-PAGE</body></html>"
_NOT_A_LIST = [_PAGE, b"", b"{}", b'{"a": 1}', b'["a"]', b"5", b"null"]
_ONE_TORRENT = b'[{"hash": "' + b"a" * 40 + b'", "name": "x"}]'


@pytest.mark.parametrize(
    "write",
    [
        lambda client: client.torrents_create_category(name="x\udcff"),
        lambda client: client.torrents_add_tags(
            torrent_hashes="a" * 40, tags=["x\udcff"]
        ),
    ],
    ids=["category", "tag"],
)
def test_a_value_the_library_cannot_encode_is_not_called_unreachable(
    reading: _FakeQbit, write: Callable[[Any], object]
) -> None:
    client = create_qbit_client(_config(reading, "http"))
    received = len(reading.received)

    with pytest.raises(qbittorrentapi.APIConnectionError) as raised:
        write(client)

    assert failure_text(raised.value) == UNENCODABLE_VALUE_MESSAGE
    assert not [
        path for _, path, _ in reading.received[received:] if "torrents" in path
    ]


def _answer_200(fake: _FakeQbit, endpoint: str, body: bytes) -> None:
    for method in ("GET", "POST"):
        fake.answers[(method, f"/api/v2/{endpoint}")] = (200, body)


@pytest.fixture
def reading(monkeypatch: pytest.MonkeyPatch) -> Iterator[_FakeQbit]:
    """A loopback instance, configured, whose answers a test replaces."""
    fake = _FakeQbit()
    monkeypatch.delenv("QBIT_API_KEY", raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("QBIT_HOST", f"http://127.0.0.1:{fake.port}")
    monkeypatch.setenv("QBIT_USER", "fake-user")
    monkeypatch.setenv("QBIT_PASSWORD", "fake-password-never-sent")
    _answer_200(fake, "app/webapiVersion", b"2.11.4")
    _answer_200(
        fake, "transfer/info", b'{"dl_info_speed": 0, "up_info_speed": 0}'
    )
    _answer_200(fake, "torrents/info", _ONE_TORRENT)
    _answer_200(fake, "torrents/trackers", b"[]")
    try:
        yield fake
    finally:
        fake.close()


@pytest.mark.parametrize("body", _NOT_A_LIST)
@pytest.mark.parametrize(
    ("argv", "code"),
    [
        (["torrents", "list"], ExitCode.ERROR),
        (["status"], StatusExitCode.UNAVAILABLE),
    ],
    ids=["list", "status"],
)
def test_an_unreadable_torrent_list_is_a_failed_read(
    reading: _FakeQbit,
    runner: CliRunner,
    argv: list[str],
    code: int,
    body: bytes,
) -> None:
    _answer_200(reading, "torrents/info", body)

    result = runner.invoke(app, argv)

    assert result.exit_code == code, result.output
    assert UNREADABLE_ANSWER_MESSAGE in result.output
    assert "UNMISTAKABLE" not in result.output


@pytest.mark.parametrize("body", _NOT_A_LIST)
def test_an_unreadable_tracker_list_lets_nothing_through_an_exclusion(
    reading: _FakeQbit, runner: CliRunner, body: bytes
) -> None:
    _answer_200(reading, "torrents/trackers", body)

    result = runner.invoke(
        app,
        [
            "torrents",
            "pause",
            "--exclude-tracker",
            "tracker.invalid",
            "--no-dry-run",
            "--yes",
        ],
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert UNREADABLE_ANSWER_MESSAGE in result.output
    assert "UNMISTAKABLE" not in result.output
    assert not [p for _, p in reading.requests if p.endswith("/stop")]


@pytest.mark.parametrize(
    "body", [b"{}", b"[]", b'{"a": 1}', b'[{"rid": 1}]', b"null", _PAGE]
)
def test_an_answer_that_is_no_library_is_never_an_empty_one_to_watch(
    reading: _FakeQbit,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    body: bytes,
) -> None:
    def stop(_: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("qbit_ops.cli.commands.status.time.sleep", stop)
    _answer_200(reading, "app/version", b"v5.0.1")
    watch = ["status", "--watch", "--format", "jsonl"]
    _answer_200(reading, "sync/maindata", b'{"rid": 1, "full_update": true}')
    read = json.loads(runner.invoke(app, watch).stdout)
    _answer_200(reading, "sync/maindata", body)

    failed = json.loads(runner.invoke(app, watch).stdout)

    assert (read["health"], read["transfers"]["total"]) == ("healthy", 0)
    assert (failed["health"], failed["transfers"]["total"]) == (
        "unavailable",
        None,
    )


@pytest.mark.parametrize(
    "body",
    [
        b"{}",
        b"[]",
        b'{"a": 1}',
        b'{"dl_info_speed": 0}',
        b'{"up_info_speed": 0}',
        b'{"dl_info_speed": null, "up_info_speed": 0}',
    ],
)
def test_a_rate_that_was_not_answered_is_unknown(
    reading: _FakeQbit, runner: CliRunner, body: bytes
) -> None:
    _answer_200(reading, "transfer/info", body)

    result = runner.invoke(app, ["status", "--format", "json"])

    assert result.exit_code == StatusExitCode.UNAVAILABLE, result.output
    assert set(json.loads(result.stdout)["rates"].values()) == {None}


@pytest.mark.parametrize(
    ("body", "read"),
    [
        (
            b'{"full_update":true,"peers":{},"rid":1,"show_flags":false}',
            True,
        ),
        (b"{}", False),
        (b"[]", False),
        (b'{"peers": {}}', False),
        (b"null", False),
        (_PAGE, False),
    ],
)
def test_an_answer_that_is_no_peer_list_is_never_an_empty_one(
    reading: _FakeQbit, runner: CliRunner, body: bytes, read: bool
) -> None:
    _answer_200(reading, "app/version", b"v5.0.1")
    _answer_200(
        reading,
        "torrents/info",
        b'[{"hash": "' + b"a" * 40 + b'", "upspeed": 1}]',
    )
    _answer_200(reading, "sync/torrentPeers", body)

    result = runner.invoke(app, ["peers", "--format", "json"])

    if read:
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["torrents"]["read"] == 1
    else:
        assert result.exit_code != 0, result.output
        assert result.stdout == ""


def test_a_peer_list_that_fails_on_the_server_leaves_the_others_read(
    reading: _FakeQbit, runner: CliRunner
) -> None:
    _answer_200(reading, "app/version", b"v5.0.1")
    _answer_200(
        reading,
        "torrents/info",
        b'[{"hash": "' + b"a" * 40 + b'", "upspeed": 2},'
        b' {"hash": "' + b"b" * 40 + b'", "upspeed": 1}]',
    )
    _answer_200(reading, "sync/torrentPeers", b'{"peers": {}, "rid": 1}')
    reading.broken = b"a" * 40

    result = runner.invoke(app, ["peers", "--format", "json"])

    assert result.exit_code == 0, result.output
    torrents = json.loads(result.stdout)["torrents"]
    assert (torrents["read"], torrents["failed"]) == (1, 1)


@pytest.mark.parametrize("credential", ["password", "key"])
@pytest.mark.parametrize("status", [401, 403, 404, 409, 500, 502, 503, 504])
def test_the_peer_reading_stops_when_the_reads_left_would_fail_too(
    reading: _FakeQbit,
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    status: int,
    credential: str,
) -> None:
    if credential == "key":
        monkeypatch.delenv("QBIT_USER")
        monkeypatch.delenv("QBIT_PASSWORD")
        monkeypatch.setenv("QBIT_API_KEY", "qbt_" + "a" * 28)
        _answer_200(reading, "app/webapiVersion", b"2.16.0")
    _answer_200(reading, "app/version", b"v5.0.1")
    _answer_200(
        reading,
        "torrents/info",
        b'[{"hash": "' + b"a" * 40 + b'", "upspeed": 2},'
        b' {"hash": "' + b"b" * 40 + b'", "upspeed": 1}]',
    )
    _answer_200(reading, "sync/torrentPeers", b'{"peers": {}, "rid": 1}')
    reading.broken = b"a" * 40
    reading.broken_status = status

    result = runner.invoke(app, ["peers", "--format", "json"])

    stops = status in (502, 503, 504) or (
        credential == "key" and status in (401, 403)
    )
    asked_next = any(b"b" * 40 in body for _, body, _ in reading.seen)
    assert (result.exit_code != 0, asked_next) == (
        stops,
        not stops,
    ), result.output


@pytest.mark.parametrize(
    ("body", "version"),
    [
        (b"v5.0.0", "v5.0.0"),
        (b"v4.6.0.10", "v4.6.0.10"),
        (b"v5.1.0beta1\n", "v5.1.0beta1\n"),
        (b"2.11.4", "2.11.4"),
        (b"{}", None),
        (b'{"error": "UNMISTAKABLE"}', None),
        (b"Bad gateway UNMISTAKABLE", None),
        (b"", None),
        (b"5", None),
    ],
)
def test_only_an_answer_shaped_as_a_version_is_shown_as_one(
    reading: _FakeQbit, runner: CliRunner, body: bytes, version: str | None
) -> None:
    _answer_200(reading, "app/version", body)

    result = runner.invoke(app, ["version", "--format", "json"])

    assert json.loads(result.stdout)["qbittorrent"] == version, result.output
    assert "UNMISTAKABLE" not in result.output


@pytest.mark.parametrize(
    "body", [_PAGE, b"\xef\xbb\xbf\r\n " + _PAGE], ids=[0, 1]
)
def test_a_page_in_place_of_a_version_leaves_the_version_unavailable(
    reading: _FakeQbit, runner: CliRunner, body: bytes
) -> None:
    _answer_200(reading, "app/version", body)
    _answer_200(reading, "app/webapiVersion", body)

    status = runner.invoke(app, ["status", "--format", "json"])
    version = runner.invoke(app, ["version", "--format", "json"])
    doctor = runner.invoke(app, ["doctor", "--format", "json"])

    for result in (status, version, doctor):
        assert "UNMISTAKABLE" not in result.output
    status_data = json.loads(status.stdout)["connection"]
    assert status_data["qbittorrent_version"] is None
    assert status_data["api_version"] is None
    version_data = json.loads(version.stdout)
    assert version_data["qbittorrent"] is None
    assert version_data["web_api"] is None
    checks = {
        check["code"]: check["status"]
        for check in json.loads(doctor.stdout)["checks"]
    }
    assert (checks["CONN003"], checks["CONN004"]) == ("fail", "fail")


@pytest.mark.parametrize("endpoint", ["app/version", "app/webapiVersion"])
def test_a_page_in_place_of_a_version_is_a_failed_read_for_the_tui(
    reading: _FakeQbit, endpoint: str
) -> None:
    # The refresh reads everything else: only the page can fail it.
    read = collect_tui_refresh(_tui_client(reading))
    assert read.status.qbittorrent_version == "v5.0.1"
    # Another client: that one knows the version of the API by now.
    client = _tui_client(reading)
    _answer_200(reading, endpoint, _PAGE)

    with pytest.raises(Exception) as raised:
        collect_tui_refresh(client)

    failure = classify_recoverable_qbit_failure(raised.value)
    assert failure is not None
    assert failure.message == UNREADABLE_ANSWER_MESSAGE
    assert "UNMISTAKABLE" not in _chain(raised.value)


def _tui_client(fake: _FakeQbit) -> Any:
    _answer_200(fake, "app/version", b"v5.0.1")
    _answer_200(fake, "sync/maindata", b'{"rid": 1, "full_update": true}')
    return create_qbit_client(
        QbitConfig(
            host=f"http://127.0.0.1:{fake.port}",
            username="fake-user",
            password="fake-password-never-sent",
        )
    )


@pytest.mark.parametrize(
    "text", [b"v5.0.0 (git)", b"Ok.", b""], ids=["suffixed", "ok", "empty"]
)
@pytest.mark.parametrize(
    ("endpoint", "read"),
    [
        ("app/version", (None, "2.11.4")),
        ("app/webapiVersion", ("v5.0.1", None)),
    ],
    ids=["version", "web-api"],
)
def test_an_unexpected_version_text_is_an_unknown_version_for_the_tui(
    reading: _FakeQbit,
    endpoint: str,
    read: tuple[str | None, str | None],
    text: bytes,
) -> None:
    client = _tui_client(reading)
    _answer_200(reading, endpoint, text)

    status = collect_tui_refresh(client).status

    assert (status.qbittorrent_version, status.api_version) == read


@pytest.mark.parametrize("code", [403, 500])
def test_a_refused_version_read_still_fails_the_tui_refresh(
    reading: _FakeQbit, code: int
) -> None:
    client = _tui_client(reading)
    for method in ("GET", "POST"):
        reading.answers[(method, "/api/v2/app/version")] = (code, b"")

    with pytest.raises(qbittorrentapi.APIError):
        collect_tui_refresh(client)


def test_an_unknown_web_api_version_lets_no_action_through(
    reading: _FakeQbit,
) -> None:
    client = _tui_client(reading)
    _answer_200(reading, "app/webapiVersion", b"Ok.")
    collect_tui_refresh(client)

    with pytest.raises(qbittorrentapi.APIError):
        client.torrents_pause(torrent_hashes="a" * 40)

    assert not [
        path
        for _, path in reading.requests
        if path.endswith(("/torrents/stop", "/torrents/pause"))
    ]


def test_an_unreadable_answer_is_not_retried_by_the_mcp_server(
    reading: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mcp")
    import qbit_ops.mcp.server as mcp_server

    monkeypatch.setattr(mcp_server, "_cached_client", None)
    _answer_200(reading, "torrents/info", _PAGE)

    with pytest.raises(Exception) as raised:
        asyncio.run(mcp_server.server.call_tool("library_summary", {}))

    assert reading.requests.count(("POST", _LOGIN)) == 1
    assert "UNMISTAKABLE" not in _chain(raised.value)


# What a 200 answer can hold in place of the RSS rules. The library reads
# the first five as no rule at all.
_NOT_RULES = [b"null", b"[]", b"false", b"0", b'""']
_NOT_RULES += [b"true", b"5", b'{"e": "no"}', _PAGE, b""]
_ONE_RULE = {"torrents": [], "rss_rules": {"mine": {"enabled": True}}}


def _answer_for_backups(fake: _FakeQbit, rules: bytes) -> None:
    _answer_200(fake, "app/version", b"v5.0.1")
    _answer_200(fake, "torrents/categories", b"{}")
    _answer_200(fake, "rss/setRule", b"")
    _answer_200(fake, "rss/rules", rules)


def _rule_writes_received(fake: _FakeQbit) -> int:
    return sum(path.endswith("/rss/setRule") for _, path in fake.requests)


@pytest.mark.parametrize("body", _NOT_RULES)
def test_rules_not_read_are_unknown_to_an_export(
    reading: _FakeQbit, runner: CliRunner, tmp_path: Path, body: bytes
) -> None:
    _answer_for_backups(reading, body)
    output = tmp_path / "export.json"

    result = runner.invoke(app, ["backup", "export", "--output", str(output)])

    assert result.exit_code == ExitCode.SUCCESS, result.output
    state = json.loads(output.read_text(encoding="utf-8"))
    assert (state["rss_rules"], state["summary"]["rss_rules"]) == (None, None)
    assert "UNMISTAKABLE" not in result.output


@pytest.mark.parametrize("body", _NOT_RULES)
def test_a_restore_writes_nothing_when_the_rules_are_not_read(
    reading: _FakeQbit, runner: CliRunner, tmp_path: Path, body: bytes
) -> None:
    _answer_for_backups(reading, body)
    export_file = tmp_path / "rules.json"
    export_file.write_text(json.dumps(_ONE_RULE), encoding="utf-8")

    result = runner.invoke(
        app, ["backup", "restore", str(export_file), "--no-dry-run", "--yes"]
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert _rule_writes_received(reading) == 0


@pytest.mark.parametrize("body", _NOT_RULES)
def test_no_rule_is_written_when_the_read_before_it_fails(
    reading: _FakeQbit, body: bytes
) -> None:
    _answer_for_backups(reading, b"{}")
    client = create_qbit_client(_config(reading, "http"))
    plan = plan_backup_restore(client, _ONE_RULE)
    _answer_200(reading, "rss/rules", body)

    result = apply_backup_restore(client, plan)

    assert [failure.name for failure in result.failures] == ["mine"]
    assert _rule_writes_received(reading) == 0


@pytest.mark.parametrize(
    ("body", "written"),
    [(b"{}", 1), (b'{"kept": {}}', 1), (b'{"mine": {}}', 0)],
)
def test_an_object_of_rules_is_read(
    reading: _FakeQbit,
    runner: CliRunner,
    tmp_path: Path,
    body: bytes,
    written: int,
) -> None:
    _answer_for_backups(reading, body)
    export_file = tmp_path / "rules.json"
    export_file.write_text(json.dumps(_ONE_RULE), encoding="utf-8")

    result = runner.invoke(
        app, ["backup", "restore", str(export_file), "--no-dry-run", "--yes"]
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert _rule_writes_received(reading) == written


@pytest.mark.parametrize("code", [401, 500])
def test_an_export_names_why_the_rules_were_not_read(
    reading: _FakeQbit, runner: CliRunner, tmp_path: Path, code: int
) -> None:
    _answer_for_backups(reading, b"{}")
    for method in ("GET", "POST"):
        reading.answers[(method, "/api/v2/rss/rules")] = (code, _PAGE)
    output = tmp_path / "export.json"

    result = runner.invoke(app, ["backup", "export", "--output", str(output)])

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert str(code) in result.stderr.replace(str(tmp_path), "")
    assert "UNMISTAKABLE" not in result.output


def _chained[E: BaseException](error: E, cause: BaseException) -> E:
    """`error` as raised while `cause` was being handled."""
    error.__context__ = cause
    return error


def _unanswered(cause: BaseException) -> qbittorrentapi.APIConnectionError:
    """As the library wraps what `requests` raised."""
    return _chained(qbittorrentapi.APIConnectionError("Failed."), cause)


def _gateway() -> qbittorrentapi.HTTP5XXError:
    error = qbittorrentapi.HTTP5XXError("Bad gateway.")
    error.http_status_code = 502
    return error


@pytest.mark.parametrize(
    "error, motif",
    [
        (qbittorrentapi.Forbidden403Error("no"), "access refused"),
        (qbittorrentapi.Unauthorized401Error("no"), "access refused"),
        (qbittorrentapi.LoginFailed("no"), "login refused"),
        (QbitAuthenticationError("no"), "login refused"),
        (QbitBannedError("no"), "login refused"),
        (_unanswered(requests.exceptions.ConnectTimeout()), "no answer"),
        (_unanswered(requests.exceptions.ReadTimeout()), "no answer"),
        (_unanswered(requests.ConnectionError()), "no answer"),
        (_gateway(), "no answer"),
        (
            _unanswered(
                _chained(
                    requests.exceptions.SSLError(),
                    ssl.SSLCertVerificationError(),
                )
            ),
            "could not be read",
        ),
        (_RedirectRefused("Redirected."), "could not be read"),
        (qbittorrentapi.InternalServerError500Error("no"), "could not be read"),
        (qbittorrentapi.APIError("Unreadable."), "could not be read"),
        (QbitConnectionError("Not qBittorrent."), "could not be read"),
        (RuntimeError("Forbidden"), "could not be read"),
    ],
)
def test_why_a_read_failed_comes_from_the_type_of_the_error(
    error: Exception, motif: str
) -> None:
    assert failure_motif(error) == motif


def _motif_at_sign_in(config: QbitConfig, request_timeout: float = 5.0) -> str:
    with pytest.raises(QbitConnectionError) as raised:
        create_qbit_client(config, request_timeout=request_timeout)
    return failure_motif(raised.value)


@pytest.mark.parametrize("api_key", ["", "qbt_UNMISTAKABLEFAKEKEY0000000000"])
def test_a_closed_port_at_sign_in_is_no_answer(
    monkeypatch: pytest.MonkeyPatch, api_key: str
) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with socket.socket() as freed:
        freed.bind(("127.0.0.1", 0))
        port = freed.getsockname()[1]
    config = QbitConfig(f"http://127.0.0.1:{port}", "someone", "other", api_key)

    assert _motif_at_sign_in(config) == "no answer"


def test_no_answer_in_time_at_sign_in_is_no_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with socket.socket() as silent:
        # It takes a connection and never answers.
        silent.bind(("127.0.0.1", 0))
        silent.listen()
        config = QbitConfig(
            f"http://127.0.0.1:{silent.getsockname()[1]}", "someone", "other"
        )

        assert _motif_at_sign_in(config, 0.2) == "no answer"


@pytest.mark.parametrize("status", [502, 503, 504, 520, 522, 524])
def test_a_gateway_at_sign_in_is_no_answer(fakes: _Fakes, status: int) -> None:
    fakes.plain_front.answers[("POST", _LOGIN)] = (status, b"")

    assert _motif_at_sign_in(_config(fakes.plain_front, "http")) == "no answer"


@pytest.mark.parametrize("refusal", ["answer", "certificate", "redirect"])
def test_what_was_answered_or_refused_at_sign_in_could_not_be_read(
    fakes: _Fakes, monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    config = _config(fakes.tls, "https")
    if refusal == "answer":
        fakes.tls.answers[("POST", _LOGIN)] = (500, b"")
    elif refusal == "certificate":
        monkeypatch.delenv("REQUESTS_CA_BUNDLE")
    else:
        fakes.tls.routes[("POST", _LOGIN)] = (
            307,
            fakes.plain_target.url("http"),
        )

    assert _motif_at_sign_in(config) == "could not be read"


def test_an_address_which_cannot_be_read_is_not_said_unanswered() -> None:
    config = QbitConfig("http://[", "someone", "other")

    assert _motif_at_sign_in(config) == "could not be read"

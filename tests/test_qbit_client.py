"""Characterize `qbit_core.qbit.client.create_qbit_client`, the single place
that constructs a `qbittorrentapi.Client` and classifies its login
exceptions. It takes an explicit `QbitConfig`; loading configuration
from the environment is `qbit_ops.app_services.create_qbit_client`'s job
(see `tests/test_app_services.py`), never this boundary's.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest
import qbittorrentapi

from qbit_core.config import QbitConfig
from qbit_core.errors import QbitAuthenticationError, QbitConnectionError
from qbit_core.qbit.client import create_qbit_client, is_qbit_error

_CONFIG = QbitConfig(
    host="http://qbit.example:8080", username="someone", password="s3cret"
)


class _FakeClient:
    """Minimal stand-in for `qbittorrentapi.Client` construction only."""

    def __init__(self, *, host: str, username: str, password: str) -> None:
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

    def _fake_client(*, host: str, username: str, password: str) -> _FakeClient:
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


@pytest.mark.parametrize(
    ("host", "shown"),
    [
        (
            "https://someone:s3cret@qbit.example:8080",
            "https://qbit.example:8080",
        ),
        ("someone:s3cret@qbit.example:8080/sub", "qbit.example:8080/sub"),
        ("http://qbit.example:8080", "http://qbit.example:8080"),
    ],
)
def test_connection_error_message_never_shows_credentials_in_the_host(
    monkeypatch: pytest.MonkeyPatch, host: str, shown: str
) -> None:
    """A host that carries `user:password@` is shown without it."""

    class _RaisingClient(_FakeClient):
        def __init__(
            self, *, host: str, username: str, password: str, **_: Any
        ) -> None:
            super().__init__(host=host, username=username, password=password)

        def auth_log_in(self) -> None:
            raise qbittorrentapi.APIConnectionError("unreachable")

    monkeypatch.setattr("qbittorrentapi.Client", _RaisingClient)

    with pytest.raises(QbitConnectionError) as raised:
        create_qbit_client(
            QbitConfig(host=host, username="someone", password="other")
        )

    assert str(raised.value) == f"Unable to connect to qBittorrent at {shown}."
    assert "s3cret" not in str(raised.value)


def test_create_qbit_client_classifies_unexpected_exception_as_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Any other login-time exception still degrades to `QbitConnectionError`,
    never left unclassified or reraised as-is."""

    class _RaisingClient(_FakeClient):
        def auth_log_in(self) -> None:
            raise RuntimeError("something else went wrong")

    monkeypatch.setattr("qbittorrentapi.Client", _RaisingClient)

    with pytest.raises(QbitConnectionError):
        create_qbit_client(_CONFIG)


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
    import ast
    from pathlib import Path

    import qbit_ops.cli.error_boundary

    source = Path(qbit_ops.cli.error_boundary.__file__).read_text(
        encoding="utf-8"
    )
    tree = ast.parse(source)
    imported_modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.add(node.module)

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

    assert received[0]["REQUESTS_ARGS"] == {"timeout": 7.5}
    assert "REQUESTS_ARGS" not in received[1]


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

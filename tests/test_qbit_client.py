"""Characterize `qbit_core.qbit.client.create_qbit_client`, the single place
that constructs a `qbittorrentapi.Client` and classifies its login
exceptions. It takes an explicit `QbitConfig`; loading configuration
from the environment is `qbit_ops.app_services.create_qbit_client`'s job
(see `tests/test_app_services.py`), never this boundary's.
"""

from __future__ import annotations

import datetime
import ipaddress
import ssl
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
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
from requests.adapters import BaseAdapter
from requests.exceptions import InvalidURL
from requests.models import Response
from urllib3.exceptions import LocationValueError
from urllib3.util import parse_url

from qbit_core.config import QbitConfig
from qbit_core.errors import QbitAuthenticationError, QbitConnectionError
from qbit_core.qbit.client import (
    _DowngradeRedirectRefused,
    _refuse_downgrade_redirect,
    create_qbit_client,
    is_qbit_error,
)

_CONFIG = QbitConfig(
    host="http://qbit.example:8080", username="someone", password="s3cret"
)
# What every client is built with, besides the timeout: the whole of it,
# so a stray `verify=False` added next to the hook is seen.
_GUARD_ARGS = {"hooks": {"response": [_refuse_downgrade_redirect]}}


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
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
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
        fake = self

        class _Handler(BaseHTTPRequestHandler):
            timeout = 2.0

            def _answer(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                fake.requests.append((self.command, self.path))
                fake.seen.append((self.path, body, self.headers.get("Cookie")))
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
                        time.sleep(1.0)  # past the client's read timeout
                        return
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b"Ok." if self.command == "POST" else b"v5.2.0"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                if self.path == _LOGIN:
                    self.send_header("Set-Cookie", "SID=fake-session; Path=/")
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = _answer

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
    """An http listener nothing may ever reach, after a redirect."""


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
    )
    try:
        yield world
    finally:
        for fake in (world.tls, world.plain_front, world.plain_target):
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
    assert f"http://127.0.0.1:{fakes.plain_target.port}" in message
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
    fakes: _Fakes, status: int, method: str, path: str, call: Any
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

    assert fakes.plain_target.requests == []
    # Refused, not retried: once per call above, no replay inside the library.
    assert fakes.tls.requests.count((method, path)) == 2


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
    ("https://[::1]\t:443/hop", True),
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
    location: str, *, guarded: bool
) -> tuple[_RecordingAdapter, Exception | None]:
    session = requests.Session()
    session.trust_env = False
    if guarded:
        session.hooks["response"].append(_refuse_downgrade_redirect)
    adapter = _RecordingAdapter(location)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    try:
        session.post(f"https://{_SENT_TO}/login", data=b"credentials")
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
        assert isinstance(error, _DowngradeRedirectRefused)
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
    session.hooks["response"].append(_refuse_downgrade_redirect)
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
        _refuse_downgrade_redirect(response)
    except _DowngradeRedirectRefused:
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

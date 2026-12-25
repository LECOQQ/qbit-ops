"""Client caching, session recovery and derived vocabulary of the MCP server.

Separate from `tests/test_mcp_tools.py`, which runs on a normal install:
everything here imports `qbit_ops.mcp.server`, so the whole module skips
when the `mcp` extra is absent.
"""

from __future__ import annotations

import asyncio
import logging
import re
import signal
import socket
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import qbittorrentapi
from mcp import Client
from mcp.types import TextContent

pytest.importorskip("mcp")

import qbit_ops.app_services as app_services
import qbit_ops.mcp.server as server
from qbit_core.config import QbitConfig
from qbit_core.errors import (
    QbitAuthenticationError,
    QbitBannedError,
    QbitConnectionError,
)
from qbit_core.qbit.client import create_qbit_client
from qbit_core.shared.selection import STATE_FILTER_VALUES
from qbit_ops import __version__
from qbit_ops.config import (
    APP_ENV_FILE_VARIABLE,
    CONNECTION_VARIABLES,
    ConfigError,
    describe_config_error,
)
from qbit_ops.mcp import tools
from tests.support import FakeQbitClient, make_torrent


@pytest.fixture(autouse=True)
def _reset_cached_client():
    """The client cache and a refused login are module-level globals by
    design (they must outlive one tool call); reset them around every test
    so none leaks into the next."""
    server._cached_client = server._refused_login = None
    yield
    server._cached_client = server._refused_login = None


def _counting_client_factory():
    """Return a factory that hands out a distinct object each call, and
    the list it appends to -- so a test can tell "reused" from "rebuilt"
    by identity, and count logins by length."""
    created: list[object] = []

    def _factory():
        client = object()
        created.append(client)
        return client

    return _factory, created


# --- caching -----------------------------------------------------------


def test_client_is_built_once_and_reused_across_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory, created = _counting_client_factory()
    monkeypatch.setattr(app_services, "create_qbit_client", factory)

    first = server._client()
    second = server._client()
    third = server._client()

    assert first is second is third
    assert len(created) == 1, "one login must serve every tool call"


def test_find_torrents_reuses_the_client_across_two_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The end-to-end path a tool call actually takes, not just `_client()`
    in isolation: the login this measures is the one the audit priced at
    87-97% of a tool call's time.
    """
    login_count = 0
    fake_client = FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, name="A", state="uploading")]
    )

    def _factory():
        nonlocal login_count
        login_count += 1
        return fake_client

    monkeypatch.setattr(app_services, "create_qbit_client", _factory)

    server.find_torrents()
    server.find_torrents()

    assert login_count == 1


# --- session recovery ----------------------------------------------------


@pytest.mark.parametrize(
    "failure",
    [QbitConnectionError("session lost"), qbittorrentapi.HTTP403Error()],
    ids=["outage", "refused-request"],
)
def test_call_retries_once_after_a_dropped_session(
    monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    """A cached client can outlive its qBittorrent session. The first
    failure classified as recoverable drops the cache and retries with a
    fresh login; the tool call itself still succeeds.
    """
    factory, created = _counting_client_factory()
    monkeypatch.setattr(app_services, "create_qbit_client", factory)

    attempts: list[object] = []

    def _flaky_tool(client: object) -> str:
        attempts.append(client)
        if len(attempts) == 1:
            raise failure
        return "ok"

    result = server._call(_flaky_tool)

    assert result == "ok"
    assert len(created) == 2, "exactly one relogin after the drop"
    assert attempts == created, "the retry must use the freshly built client"


def test_call_retries_a_network_outage_met_while_building_the_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a refused login is final; an outage at login still gets the
    one retry it always had."""
    attempts = 0

    def _flaky_factory():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise QbitConnectionError("Unable to connect to qBittorrent.")
        return object()

    monkeypatch.setattr(app_services, "create_qbit_client", _flaky_factory)

    assert server._call(lambda client: "ok") == "ok"
    assert attempts == 2


def test_call_sends_a_refused_login_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0

    def _refusing_factory():
        nonlocal attempts
        attempts += 1
        raise QbitAuthenticationError("refused")

    monkeypatch.setattr(app_services, "create_qbit_client", _refusing_factory)

    with pytest.raises(QbitAuthenticationError):
        server._call(lambda client: "unreached")

    assert attempts == 1


@pytest.mark.parametrize(
    "refusal",
    [QbitAuthenticationError("refused"), QbitBannedError("banned")],
    ids=["refused", "banned"],
)
def test_call_does_not_retry_a_login_refused_on_an_open_session(
    monkeypatch: pytest.MonkeyPatch, refusal: QbitAuthenticationError
) -> None:
    factory, created = _counting_client_factory()
    monkeypatch.setattr(app_services, "create_qbit_client", factory)

    def _tool(client: object) -> None:
        raise refusal

    with pytest.raises(type(refusal)):
        server._call(_tool)

    assert len(created) == 1


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1:abc", "http://[", ""],
    ids=["bad-port", "unclosed-bracket", "absent"],
)
def test_call_does_not_retry_a_configuration_that_cannot_be_used(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    builds = 0

    def _factory():
        nonlocal builds
        builds += 1
        if not host:
            raise ConfigError("QBIT_HOST is not set.")
        return create_qbit_client(
            QbitConfig(host=host, username="user", password="password")
        )

    monkeypatch.setattr(app_services, "create_qbit_client", _factory)

    with pytest.raises((ConfigError, QbitConnectionError)):
        server._call(lambda client: "unreached")

    assert builds == 1


def test_the_ignored_variables_warning_goes_to_stderr_never_stdout(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The protocol runs on stdout: a stray line there breaks the host."""
    monkeypatch.setenv("QBIT_API_KEY", "qbt_" + "stderr" + "-test")
    monkeypatch.setattr(app_services, "create_qbit_client", object)
    monkeypatch.setattr(
        "qbit_ops.config.take_ignored_connection_warning",
        lambda: "QBIT_USER is ignored.",
    )

    server._client()

    captured = capsys.readouterr()
    assert "QBIT_USER is ignored." in captured.err
    assert captured.out == ""


def test_call_does_not_retry_a_non_recoverable_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An unrecognized exception is a programming error, not an expired
    session: propagate it unchanged and leave the cache alone, rather
    than silently retrying (and paying a second login) for something a
    retry can never fix.
    """
    factory, created = _counting_client_factory()
    monkeypatch.setattr(app_services, "create_qbit_client", factory)

    def _broken_tool(client: object) -> None:
        raise ValueError("not a session problem")

    with pytest.raises(ValueError, match="not a session problem"):
        server._call(_broken_tool)

    assert (
        len(created) == 1
    ), "a non-recoverable error must not trigger a relogin"
    assert server._cached_client is created[0], "the cache must survive"


def test_the_server_introduces_itself_with_the_installed_version() -> None:
    async def greeting() -> str | None:
        async with Client(server.server) as client:
            return client.server_info and client.server_info.version

    assert asyncio.run(greeting()) == __version__


@pytest.fixture
def sigterm() -> Iterator[None]:
    """The default disposition of `SIGTERM` for one test, then the one the
    process had."""
    previous = signal.signal(signal.SIGTERM, signal.SIG_DFL)
    yield
    signal.signal(signal.SIGTERM, previous)


@pytest.fixture
def not_serving(monkeypatch: pytest.MonkeyPatch, sigterm: None) -> None:
    """`main` without the server it would run."""
    monkeypatch.setattr(asyncio, "run", lambda _coroutine: None)
    monkeypatch.setattr(server.server, "run_stdio_async", lambda: None)


@pytest.mark.usefixtures("not_serving")
def test_the_server_handles_sigterm_once_it_runs() -> None:
    server.main()

    assert callable(signal.getsignal(signal.SIGTERM))


@pytest.mark.usefixtures("not_serving")
def test_the_server_leaves_an_ignored_sigterm_ignored() -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)

    server.main()

    assert signal.getsignal(signal.SIGTERM) == signal.SIG_IGN


@pytest.mark.usefixtures("not_serving")
def test_the_server_starts_off_the_main_thread() -> None:
    with ThreadPoolExecutor(1) as pool:
        pool.submit(server.main).result()

    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


@pytest.mark.usefixtures("not_serving")
def test_the_server_keeps_the_http_library_from_logging_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """urllib3 logs addresses and headers at DEBUG; the host's log is not
    the place for them."""
    http_log = logging.getLogger("urllib3")
    monkeypatch.setattr(http_log, "level", logging.NOTSET)

    server.main()

    assert http_log.level == logging.ERROR


# --- errors carry their reason ---------------------------------------------


_SECRET = "UNMISTAKABLE-mcp-secret"


def _ask(name: str, arguments: dict[str, object]) -> tuple[bool, str, object]:
    """One call as an MCP client makes it, protocol included."""

    async def call():
        async with Client(server.server) as client:
            return await client.call_tool(name, arguments)

    result = asyncio.run(call())
    text = " ".join(
        part.text for part in result.content if isinstance(part, TextContent)
    )
    return result.is_error, text, result.structured_content


def _serve(monkeypatch: pytest.MonkeyPatch, client: object) -> None:
    monkeypatch.setattr(app_services, "create_qbit_client", lambda: client)


@pytest.mark.parametrize("blank", ["", "\u00a0 "])
@pytest.mark.parametrize(
    ("name", "parameter"),
    [
        ("find_torrents", "category"),
        ("find_torrents", "name_contains"),
        ("aggregate_stats", "category"),
    ],
)
def test_a_blank_text_filter_is_refused_not_dropped(
    monkeypatch: pytest.MonkeyPatch, name: str, parameter: str, blank: str
) -> None:
    client = FakeQbitClient()
    _serve(monkeypatch, client)

    is_error, text, _ = _ask(name, {parameter: blank})

    assert is_error
    assert f"The {parameter} parameter was given an empty text" in text
    assert server._cached_client is None, "refused before any login"


@pytest.mark.parametrize("name", ["find_torrents", "aggregate_stats"])
def test_an_unknown_state_group_is_answered_with_its_reason(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    client = FakeQbitClient()
    _serve(monkeypatch, client)

    is_error, text, _ = _ask(name, {"state_group": "nope"})

    assert is_error
    assert "nope" in text
    assert all(token in text for token in STATE_FILTER_VALUES)
    assert "Traceback" not in text
    assert server._cached_client is None, "refused before any login"


@pytest.mark.parametrize("name", ["inspect_torrent", "explain_torrent"])
def test_a_truncated_hash_and_an_unknown_one_are_told_apart(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    client = FakeQbitClient(torrents=[make_torrent(hash="a" * 40)])
    _serve(monkeypatch, client)
    answers = {}
    for torrent_hash in ("abc123", "a" * 39, "z" * 40, ""):
        is_error, answers[torrent_hash], _ = _ask(
            name, {"torrent_hash": torrent_hash}
        )
        assert is_error, torrent_hash
    assert server._cached_client is None, "a malformed hash is never looked up"

    is_error, unknown, _ = _ask(name, {"torrent_hash": "b" * 40})

    assert is_error
    assert len(set(answers.values())) == 1
    assert "40" in answers["abc123"]
    assert unknown != answers["abc123"]
    assert unknown != f"Error executing tool {name}"


@pytest.mark.parametrize("name", ["find_torrents", "aggregate_stats"])
@pytest.mark.parametrize(
    "extra",
    [
        {"tracker": "/x"},
        {"tracker": " "},
        {"tracker": f"http://{_SECRET}@host:abc/announce"},
        {"tracker": "t.example"},
        {"tracker": None},
        {_SECRET: 1},
    ],
)
def test_a_filter_the_tool_does_not_take_is_refused_not_ignored(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    extra: dict[str, object],
) -> None:
    client = FakeQbitClient(torrents=[make_torrent()])
    _serve(monkeypatch, client)

    is_error, text, content = _ask(name, {"category": None, **extra})

    assert is_error
    assert content is None
    assert "state_group, category" in text
    assert _SECRET not in text
    assert server._cached_client is None, "refused before any login"


@pytest.mark.parametrize(
    ("name", "arguments", "takes"),
    [
        ("library_summary", {"category": "nope"}, "takes no argument"),
        ("library_summary", {"category": None}, "takes no argument"),
        ("inspect_torrent", {"category": "nope"}, "only takes torrent_hash"),
        ("explain_torrent", {_SECRET: 1}, "only takes torrent_hash"),
    ],
)
def test_no_tool_ignores_an_argument_it_does_not_take(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    arguments: dict[str, object],
    takes: str,
) -> None:
    client = FakeQbitClient(torrents=[make_torrent(hash="a" * 40)])
    _serve(monkeypatch, client)
    if name != "library_summary":
        arguments = {"torrent_hash": "a" * 40, **arguments}

    is_error, text, content = _ask(name, arguments)

    assert is_error
    assert content is None
    assert takes in text
    assert _SECRET not in text
    assert server._cached_client is None, "refused before any login"


def test_every_registered_tool_refuses_an_unknown_argument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve(monkeypatch, FakeQbitClient())

    async def names() -> list[str]:
        return [tool.name for tool in await server.server.list_tools()]

    for name in asyncio.run(names()):
        is_error, text, _ = _ask(name, {"zzz_unknown": 1})
        assert is_error and "never ignored" in text, name


@pytest.mark.parametrize(
    ("name", "body"),
    [("inspect_torrent", "inspect_torrent"), ("explain_torrent", "explain")],
)
def test_a_known_hash_is_answered_as_before(
    monkeypatch: pytest.MonkeyPatch, name: str, body: str
) -> None:
    client = FakeQbitClient(torrents=[make_torrent(hash="a" * 40)])
    _serve(monkeypatch, client)

    is_error, _, content = _ask(name, {"torrent_hash": f" {'A' * 40} "})

    assert not is_error
    assert content == {"result": getattr(tools, body)(client, "a" * 40)}


def _failing_with(error: Exception) -> FakeQbitClient:
    class _Failing(FakeQbitClient):
        def torrents_info(self, *args: object, **kwargs: object):
            raise error

    return _Failing()


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        pytest.param(
            QbitAuthenticationError("Check QBIT_USER."),
            "QBIT_USER",
            id="refused-login",
        ),
        pytest.param(
            ConfigError("Missing required variable(s): QBIT_HOST."),
            "QBIT_HOST",
            id="configuration",
        ),
        pytest.param(
            qbittorrentapi.Forbidden403Error(f"Forbidden {_SECRET}"),
            "QBIT_API_KEY",
            id="refused-request",
        ),
        pytest.param(
            qbittorrentapi.APIConnectionError(
                f"Failed: http://someone:{_SECRET}@127.0.0.1/api?k={_SECRET}"
            ),
            "request to qBittorrent failed",
            id="library-outage",
        ),
        pytest.param(
            OSError(f"proxy {_SECRET} unreachable"),
            "request to qBittorrent failed",
            id="os-error",
        ),
        pytest.param(
            QbitConnectionError(f"Down: http://someone:{_SECRET}@127.0.0.1/"),
            "<redacted-url>",
            id="address-in-our-own-message",
        ),
    ],
)
def test_a_recognised_failure_is_answered_with_its_reason_and_no_secret(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    error: Exception,
    expected: str,
) -> None:
    _serve(monkeypatch, _failing_with(error))

    with caplog.at_level(logging.DEBUG):
        is_error, text, _ = _ask("library_summary", {})

    assert is_error
    assert expected in text
    assert _SECRET not in text
    assert _SECRET not in caplog.text
    assert "Traceback" not in text + caplog.text


@pytest.mark.parametrize(
    "env_file", [None, "", b"\xff"], ids=["absent", "unreadable", "not-utf-8"]
)
def test_a_configuration_failure_shows_no_local_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env_file: bytes | str | None,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv(APP_ENV_FILE_VARIABLE, raising=False)
    for variable in CONNECTION_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.chdir(tmp_path)
    if env_file is not None:
        named = tmp_path / "named.env"
        # A directory stands for a file that cannot be read.
        if isinstance(env_file, bytes):
            named.write_bytes(env_file)
        else:
            named.mkdir()
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(named))

    is_error, text, _ = _ask("library_summary", {})

    assert is_error
    assert str(tmp_path) not in text
    # Named a configuration error as on the other surfaces.
    assert describe_config_error(ConfigError("")) in text
    for named_in_text in ("QBIT_HOST", "QBIT_API_KEY", "qbit-ops init"):
        assert named_in_text in text


def test_a_connection_failure_names_the_host_to_the_mcp_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    config = QbitConfig(
        host=f"http://someone:{_SECRET}@127.0.0.1:{port}",
        username="someone",
        password=_SECRET,
    )
    monkeypatch.setattr(
        app_services,
        "create_qbit_client",
        lambda: create_qbit_client(config, request_timeout=5.0),
    )

    is_error, text, _ = _ask("library_summary", {})

    assert is_error
    assert f"127.0.0.1:{port}" in text
    assert _SECRET not in text


def test_an_unexpected_failure_keeps_its_text_out_of_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve(monkeypatch, _failing_with(TypeError(f"boom {_SECRET}")))

    is_error, text, _ = _ask("library_summary", {})

    assert is_error
    assert "boom" not in text
    assert _SECRET not in text


# --- vocabulary, derived not copied --------------------------------------


def test_find_torrents_description_derives_its_state_vocabulary() -> None:
    """`stopped` doesn't exist as a `state_group`: qBittorrent folds a
    stopped torrent back into `downloading`/`seeding`, and a hand-copied
    list once claimed otherwise. Deriving the advertised vocabulary from
    `STATE_FILTER_VALUES` instead of a literal makes that drift
    structurally impossible.
    """
    tool = next(
        tool
        for tool in asyncio.run(server.server.list_tools())
        if tool.name == "find_torrents"
    )

    match = re.search(r"canonical groups \(([^)]*)\)", tool.description or "")
    assert match is not None, "description must name the vocabulary"

    listed = {token.strip("` ") for token in match.group(1).split(",")}
    assert listed == set(STATE_FILTER_VALUES)

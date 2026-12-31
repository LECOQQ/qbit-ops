"""Behaviour of `qbit-ops init` at the CLI boundary.

Prompts, the TTY check and the connection attempt are patched at the
same seams every other command test uses, so nothing here reads a real
terminal or reaches a real instance.
"""

from __future__ import annotations

import io
import os
import re
import stat
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.config import CONNECTION_VARIABLES, QbitConfig
from qbit_core.errors import InvalidInputError, QbitConnectionError
from qbit_core.features.connection_setup import (
    ENV_FILE_MODE,
    write_connection_env_file,
)
from qbit_ops import REPOSITORY_NOTICE, REPOSITORY_URL
from qbit_ops.app_services import create_qbit_client
from qbit_ops.cli import rendering
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import EXIT_CODE_TABLE, ExitCode
from qbit_ops.config import (
    APP_ENV_FILE_VARIABLE,
    PROJECT_ENV_FILE,
    get_user_env_file,
    load_qbit_config,
    select_instance,
)
from tests.support import make_interactive, use_windows_os

HOST = "http://qbit.example:8080"
USER = "operator"
PASSWORD = "s3cr3t"


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.fixture
def isolated_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """Point every configuration source at a private, empty tree."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv(APP_ENV_FILE_VARIABLE, raising=False)
    for variable in CONNECTION_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    working_directory = tmp_path / "cwd"
    working_directory.mkdir()
    monkeypatch.chdir(working_directory)
    make_interactive(monkeypatch)
    yield get_user_env_file()


def _answer_prompts(
    monkeypatch: pytest.MonkeyPatch,
    *,
    hosts: list[str] | None = None,
    users: list[str] | None = None,
    passwords: list[str] | None = None,
    keys: list[str] | None = None,
) -> None:
    queues = {
        "line": list(hosts or [HOST]),
        "user": list(users or [USER]),
        "password": list(passwords or [PASSWORD]),
        "key": list(keys or [""] * 10),
    }

    def _prompt_line(label: str, *, default: str | None = None) -> str:
        queue = queues["line"] if label == "Host" else queues["user"]
        return queue.pop(0)

    def _prompt_secret(label: str) -> str:
        if label.startswith("API key"):
            return queues["key"].pop(0)
        return queues["password"].pop(0)

    monkeypatch.setattr("qbit_ops.cli.rendering.prompt_line", _prompt_line)
    monkeypatch.setattr("qbit_ops.cli.rendering.prompt_secret", _prompt_secret)


def _connection(
    monkeypatch: pytest.MonkeyPatch, *, error: Exception | None = None
) -> list[QbitConfig]:
    attempts: list[QbitConfig] = []

    def _factory(config: QbitConfig) -> Any:
        attempts.append(config)
        if error is not None:
            raise error
        return object()

    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client", _factory
    )
    return attempts


def _fail_if_prompted(monkeypatch: pytest.MonkeyPatch) -> None:
    def _never(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("init must not prompt here")

    monkeypatch.setattr("qbit_ops.cli.rendering.prompt_line", _never)
    monkeypatch.setattr("qbit_ops.cli.rendering.prompt_secret", _never)


# --- registration --------------------------------------------------------


def test_init_is_registered_in_the_exit_code_table() -> None:
    assert EXIT_CODE_TABLE["init"] is ExitCode


def test_init_offers_no_way_to_pass_a_secret_on_the_command_line(
    runner: CliRunner,
) -> None:
    """A `--password` would land the secret in shell history and in any
    command collector; the scriptable path stays the environment."""
    result = runner.invoke(app, ["init", "--help"])

    assert result.exit_code == 0
    for option in ("--password", "--user", "--host"):
        assert option not in result.output


# --- refusals before any input -------------------------------------------


def test_init_refuses_without_a_terminal_and_names_the_variables(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "qbit_ops.cli.rendering.is_interactive_terminal", lambda: False
    )
    _fail_if_prompted(monkeypatch)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.ERROR
    assert "terminal" in result.stderr
    for variable in CONNECTION_VARIABLES:
        assert variable in result.stderr
    assert not isolated_target.exists()
    assert REPOSITORY_URL not in result.stdout
    assert REPOSITORY_URL not in result.stderr


def test_init_refuses_an_existing_file_and_names_force(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated_target.parent.mkdir(parents=True)
    isolated_target.write_text("QBIT_HOST=old\n", encoding="utf-8")
    _fail_if_prompted(monkeypatch)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.ERROR
    assert "--force" in result.stderr
    assert str(isolated_target) in result.stderr
    assert isolated_target.read_text(encoding="utf-8") == "QBIT_HOST=old\n"
    assert REPOSITORY_URL not in result.stdout
    assert REPOSITORY_URL not in result.stderr


def test_a_write_failure_exits_with_error_and_omits_repository_notice(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)

    def _fail_write(*args: Any, **kwargs: Any) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr(
        "qbit_ops.cli.commands.init.write_connection_env_file",
        _fail_write,
    )

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.ERROR
    assert "Could not write" in result.stderr
    assert not isolated_target.exists()
    assert REPOSITORY_URL not in result.stdout
    assert REPOSITORY_URL not in result.stderr


def test_force_overwrites_an_existing_file(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated_target.parent.mkdir(parents=True)
    isolated_target.write_text("QBIT_HOST=old\n", encoding="utf-8")
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)

    result = runner.invoke(app, ["init", "--force"])

    assert result.exit_code == ExitCode.SUCCESS
    assert load_qbit_config() == QbitConfig(
        host=HOST, username=USER, password=PASSWORD
    )
    assert REPOSITORY_URL in result.stdout


_OTHER_LINES = (
    "# how this machine reaches it\n",
    "NO_PROXY=127.0.0.1\n",
    'REQUESTS_CA_BUNDLE="/etc/first\nsecond"\n',
)


@pytest.mark.parametrize("linked", [False, True], ids=["file", "symlink"])
@pytest.mark.parametrize(
    ("host_line", "kept"),
    [
        (f"QBIT_HOST={HOST}\n", True),
        (f'export QBIT_HOST="{HOST}/"\n', True),
        ("", True),
        ("QBIT_HOST=http://other.example:8080\n", False),
        ("QBIT_HOST=\n", False),
        (f"set QBIT_HOST {HOST}\n", False),
    ],
    ids=["same", "same-spelled", "none", "another", "empty", "unread"],
)
def test_force_keeps_the_other_lines_of_a_file_for_the_same_instance(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    linked: bool,
    host_line: str,
    kept: bool,
) -> None:
    for name in ("NO_PROXY", "REQUESTS_CA_BUNDLE"):
        monkeypatch.setenv(name, "unset below, restored after")
        monkeypatch.delenv(name)
    isolated_target.parent.mkdir(parents=True)
    written = tmp_path / "elsewhere.env" if linked else isolated_target
    before = "".join(
        [
            _OTHER_LINES[0],
            host_line,
            "QBIT_API_KEY=UNMISTAKABLE-old-key\n",
            'QBIT_PASSWORD="UNMISTAKABLE-old\nover two lines"\n',
            *_OTHER_LINES[1:],
            'QBIT_USER="never closed\n',
        ]
    )
    written.write_text(before, encoding="utf-8")
    if linked:
        isolated_target.symlink_to(written)
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)

    result = runner.invoke(app, ["init", "--force"])

    assert result.exit_code == ExitCode.SUCCESS
    assert isolated_target.is_symlink() is linked
    text = written.read_text(encoding="utf-8")
    assert [line in text for line in _OTHER_LINES] == [kept] * 3
    assert "UNMISTAKABLE-old" not in text
    assert load_qbit_config() == QbitConfig(
        host=HOST, username=USER, password=PASSWORD
    )


@contextmanager
def _listener() -> Iterator[tuple[int, list[str]]]:
    """A local server that records the path of every request."""
    seen: list[str] = []

    class _Recorder(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen.append(self.path)
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.send_header("Content-Length", "3")
            self.end_headers()
            self.wfile.write(b"Ok.")

        do_GET = do_POST

        def log_message(self, format: str, *args: object) -> None:
            """Keep the test output quiet."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port, seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_the_login_after_saving_again_does_not_go_through_the_shell_proxy(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("NO_PROXY", "no_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(name, "unset below, restored after")
        monkeypatch.delenv(name)
    with _listener() as (port, reached), _listener() as (proxy, proxied):
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy}")
        host = f"http://127.0.0.1:{port}"
        isolated_target.parent.mkdir(parents=True)
        isolated_target.write_text(
            f"QBIT_HOST={host}\nNO_PROXY=127.0.0.1\n", encoding="utf-8"
        )
        _answer_prompts(monkeypatch, hosts=[host])
        _connection(monkeypatch)
        assert runner.invoke(app, ["init", "--force"]).exit_code == 0

        create_qbit_client()

    assert (proxied, bool(reached)) == ([], True)


def test_the_try_of_init_uses_the_settings_of_the_file_of_that_instance(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("NO_PROXY", "no_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(name, "unset below, restored after")
        monkeypatch.delenv(name)
    with _listener() as (port, reached), _listener() as (proxy, proxied):
        monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{proxy}")
        host = f"http://127.0.0.1:{port}"
        isolated_target.parent.mkdir(parents=True)
        isolated_target.write_text(
            f"QBIT_HOST={host}\nNO_PROXY=127.0.0.1\n", encoding="utf-8"
        )
        _answer_prompts(monkeypatch, hosts=[host])

        result = runner.invoke(app, ["init", "--force"], input="n\n")

    assert result.exit_code == ExitCode.SUCCESS
    assert (proxied, bool(reached)) == ([], True)
    assert os.environ.get("NO_PROXY") is None


_ANOTHER = "http://another.example:8080"


@pytest.mark.parametrize(
    ("host_line", "folder_host", "through_the_proxy"),
    [
        pytest.param(f"QBIT_HOST={_ANOTHER}\n", "{host}", False, id="another"),
        pytest.param("QBIT_HOST=\n", None, False, id="empty"),
        pytest.param(f'QBIT_HOST="{_ANOTHER}\n', None, False, id="unread"),
        pytest.param("QBIT_HOST={host}\n", None, True, id="its-own"),
        pytest.param("", None, True, id="no-host-line"),
        pytest.param("", _ANOTHER, True, id="no-host-line-beside-a-folder"),
    ],
)
def test_the_try_of_init_takes_the_settings_the_save_would_keep(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_line: str,
    folder_host: str | None,
    through_the_proxy: bool,
) -> None:
    for name in ("NO_PROXY", "no_proxy", "HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(name, "unset below, restored after")
        monkeypatch.delenv(name)
    with _listener() as (port, reached), _listener() as (proxy, proxied):
        host = f"http://127.0.0.1:{port}"
        isolated_target.parent.mkdir(parents=True)
        isolated_target.write_text(
            f"{host_line.format(host=host)}"
            f"HTTP_PROXY=http://127.0.0.1:{proxy}\n",
            encoding="utf-8",
        )
        if folder_host is not None:
            Path(PROJECT_ENV_FILE).write_text(
                f"QBIT_HOST={folder_host.format(host=host)}\n"
                "QBIT_USER=someone\nQBIT_PASSWORD=UNMISTAKABLE-folder\n",
                encoding="utf-8",
            )
        _answer_prompts(monkeypatch, hosts=[host])

        result = runner.invoke(app, ["init", "--force"], input="n\n")

    assert result.exit_code == ExitCode.SUCCESS
    assert (bool(proxied), bool(reached)) == (
        through_the_proxy,
        not through_the_proxy,
    )


# --- a host the shell contradicts ----------------------------------------


@pytest.mark.parametrize("arguments", [["init"], ["init", "--force"]])
@pytest.mark.parametrize(
    "exported",
    [
        "http://other.example:8080",
        "http://qbit.example:9090",
        "https://qbit.example:8080",
        "http://qbit.example:8080/sub",
    ],
)
def test_init_refuses_a_host_the_shell_contradicts_before_any_test_or_write(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    exported: str,
) -> None:
    before = None
    if "--force" in arguments:
        isolated_target.parent.mkdir(parents=True)
        isolated_target.write_text("QBIT_HOST=old\n", encoding="utf-8")
        before = isolated_target.read_bytes()
    _answer_prompts(monkeypatch)
    attempts = _connection(monkeypatch)
    monkeypatch.setenv("QBIT_HOST", exported)

    result = runner.invoke(app, arguments)

    assert result.exit_code == ExitCode.ERROR
    assert "QBIT_HOST" in result.stderr
    assert PASSWORD not in result.output
    assert attempts == []
    if before is None:
        assert not isolated_target.exists()
    else:
        assert isolated_target.read_bytes() == before


@pytest.mark.parametrize("exported", ["", "  ", "HTTP://QBIT.example:8080/"])
def test_init_accepts_a_shell_host_that_contradicts_nothing(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: str,
) -> None:
    _answer_prompts(monkeypatch)
    attempts = _connection(monkeypatch)
    monkeypatch.setenv("QBIT_HOST", exported)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert len(attempts) == 1
    assert isolated_target.is_file()


# --- the happy path ------------------------------------------------------


def test_init_writes_the_three_answers_at_the_user_config_path(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(monkeypatch)
    attempts = _connection(monkeypatch)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert attempts == [QbitConfig(host=HOST, username=USER, password=PASSWORD)]
    assert load_qbit_config() == QbitConfig(
        host=HOST, username=USER, password=PASSWORD
    )
    assert str(isolated_target) in result.stdout
    assert REPOSITORY_NOTICE in result.stdout


@pytest.mark.parametrize(("windows", "note"), [(False, " (0600)"), (True, "")])
def test_init_promises_a_mode_only_where_it_means_something(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    windows: bool,
    note: str,
) -> None:
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)
    if windows:
        use_windows_os(monkeypatch)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert f"Wrote {isolated_target}{note}\n" in result.stdout
    assert load_qbit_config().host == HOST


_KEY = "qbt_" + "init" + "-test-" + "marker"


def test_init_with_a_key_asks_for_no_user_and_writes_only_the_key(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(monkeypatch, keys=[_KEY], users=[], passwords=[])
    attempts = _connection(monkeypatch)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert attempts == [QbitConfig(host=HOST, api_key=_KEY)]
    assert load_qbit_config() == QbitConfig(host=HOST, api_key=_KEY)
    assert stat.S_IMODE(isolated_target.stat().st_mode) == ENV_FILE_MODE
    assert _KEY not in result.stdout + result.stderr


def test_switching_to_a_password_with_force_drops_the_old_key(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(monkeypatch, keys=[_KEY])
    _connection(monkeypatch)
    runner.invoke(app, ["init"])
    _answer_prompts(monkeypatch)

    result = runner.invoke(app, ["init", "--force"])

    assert result.exit_code == ExitCode.SUCCESS
    assert _KEY not in isolated_target.read_text()
    assert load_qbit_config() == QbitConfig(
        host=HOST, username=USER, password=PASSWORD
    )


def test_a_key_that_cannot_be_a_header_is_asked_again(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(
        monkeypatch,
        hosts=[HOST, HOST],
        keys=["qbt_a\u4e2db", _KEY],
        users=[],
        passwords=[],
    )
    attempts = _connection(monkeypatch)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert attempts == [QbitConfig(host=HOST, api_key=_KEY)]
    assert "qbt_a" not in result.stdout + result.stderr


def test_an_exported_key_is_named_as_beating_the_saved_password(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)
    monkeypatch.setenv("QBIT_API_KEY", _KEY)

    result = runner.invoke(app, ["init"])

    assert "QBIT_API_KEY" in result.stderr
    assert _KEY not in result.stdout + result.stderr


@pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="needs a mode that refuses entry",
)
@pytest.mark.parametrize("args", [["init"], ["init", "--force"]])
def test_a_folder_that_cannot_be_entered_is_a_refused_write(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
) -> None:
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)
    folder = isolated_target.parent
    folder.mkdir(parents=True)
    folder.chmod(0o600)

    try:
        result = runner.invoke(app, args)
    finally:
        folder.chmod(0o700)

    assert result.exit_code == ExitCode.ERROR
    assert "Could not write" in result.stderr
    # The way out, not the bare system error.
    assert "QBIT_HOST" in result.stderr
    assert "Errno" not in result.stderr


@pytest.mark.skipif(os.name == "nt", reason="the folder cannot be removed")
def test_init_saves_from_a_directory_that_was_deleted(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)
    os.rmdir(Path.cwd())

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert isolated_target.is_file()


def test_the_written_file_is_owner_only(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)

    runner.invoke(app, ["init"])

    assert stat.S_IMODE(isolated_target.stat().st_mode) == ENV_FILE_MODE


def test_a_locally_invalid_answer_is_asked_again(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(
        monkeypatch,
        hosts=[HOST, HOST],
        users=[USER, USER],
        passwords=["   ", PASSWORD],
    )
    _connection(monkeypatch)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert load_qbit_config().password == PASSWORD


# --- a failed connection informs, it does not cancel ---------------------


@pytest.mark.parametrize(
    "error",
    [
        QbitConnectionError("Connection refused."),
        InvalidInputError("A setting of the file cannot be read."),
    ],
    ids=["refused", "setting"],
)
def test_a_failed_connection_offers_the_write_instead_of_cancelling_it(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    _answer_prompts(monkeypatch)
    _connection(monkeypatch, error=error)
    asked: list[str] = []

    def _confirm(prompt: str) -> bool:
        asked.append(prompt)
        return True

    monkeypatch.setattr("qbit_ops.cli.rendering.confirm", _confirm)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert asked, "a failed test must offer the write, not skip it"
    assert isolated_target.is_file()
    assert REPOSITORY_URL in result.stdout


def test_declining_after_a_failed_connection_writes_nothing(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(monkeypatch)
    _connection(monkeypatch, error=QbitConnectionError("Connection refused."))
    monkeypatch.setattr("qbit_ops.cli.rendering.confirm", lambda prompt: False)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert not isolated_target.exists()
    assert REPOSITORY_URL not in result.stdout
    assert REPOSITORY_URL not in result.stderr


def test_a_successful_connection_never_asks_for_confirmation(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)

    def _never(prompt: str) -> bool:
        raise AssertionError("a successful test must not ask anything")

    monkeypatch.setattr("qbit_ops.cli.rendering.confirm", _never)

    assert runner.invoke(app, ["init"]).exit_code == ExitCode.SUCCESS


@pytest.mark.parametrize(
    "error", [None, QbitConnectionError("Connection refused.")]
)
def test_the_tested_address_is_shown_without_its_credentials(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception | None,
) -> None:
    _answer_prompts(
        monkeypatch,
        hosts=["http://urluser:UNMISTAKABLE-pw@qbit.example:8080"],
    )
    _connection(monkeypatch, error=error)
    monkeypatch.setattr("qbit_ops.cli.rendering.confirm", lambda prompt: False)
    spinners: list[str] = []

    @contextmanager
    def _spinner(message: str, *, enabled: bool) -> Iterator[None]:
        spinners.append(message)
        yield

    monkeypatch.setattr("qbit_ops.cli.rendering.transient_spinner", _spinner)

    result = runner.invoke(app, ["init"])

    shown = [*spinners, result.stdout, result.stderr]
    assert spinners
    assert "qbit.example:8080" in result.stdout
    assert not [text for text in shown if "UNMISTAKABLE-pw" in text]
    assert not [text for text in shown if "urluser" in text]


# --- the precedence warning ----------------------------------------------


def test_no_warning_when_the_written_file_is_the_only_source(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)

    result = runner.invoke(app, ["init"])

    assert "takes precedence" not in result.stderr


def test_an_exported_variable_is_named_as_taking_precedence(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)
    monkeypatch.setenv("QBIT_HOST", HOST)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert isolated_target.is_file()
    assert "QBIT_HOST" in result.stderr
    assert "takes precedence" in result.stderr


def test_a_bracketed_path_survives_in_the_warning(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Rich reads `[...]` as markup: an unescaped path would lose the
    very segment the warning exists to name."""
    folder = tmp_path / "[old]"
    folder.mkdir()
    monkeypatch.chdir(folder)
    project_env_file = folder / PROJECT_ENV_FILE
    project_env_file.write_text("QBIT_HOST=http://local:1\n", encoding="utf-8")
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert str(project_env_file) in result.stderr


def test_a_project_env_file_is_named_as_taking_precedence(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    project_env_file = tmp_path / "cwd" / PROJECT_ENV_FILE
    project_env_file.write_text("QBIT_HOST=http://local:1\n", encoding="utf-8")
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert str(project_env_file) in result.stderr
    assert "takes precedence" in result.stderr


def test_a_project_env_with_literal_values_is_named_as_taking_precedence(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The loading keeps `${NAME}` of the project `.env` literal, so a file
    made of such values still takes precedence over the one `init` writes."""
    project_env_file = tmp_path / "cwd" / PROJECT_ENV_FILE
    project_env_file.write_text(
        "QBIT_HOST=${UNDEFINED_HOST}\n"
        "QBIT_USER=${UNDEFINED_USER}\n"
        "QBIT_PASSWORD=${UNDEFINED_PASSWORD}\n",
        encoding="utf-8",
    )
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert str(project_env_file) in result.stderr
    assert "takes precedence" in result.stderr


def test_the_repository_notice_is_printed_last_after_any_warning(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)
    monkeypatch.setenv("QBIT_HOST", HOST)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == ExitCode.SUCCESS
    assert isolated_target.is_file()
    assert (
        result.output.index("Wrote")
        < result.output.index("takes precedence")
        < result.output.index(REPOSITORY_URL)
    )


def test_the_spinner_keeps_the_brackets_of_an_ipv6_host(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spinner = io.StringIO()
    monkeypatch.setattr(
        rendering,
        "err_console",
        rendering._SafeConsole(file=spinner, force_terminal=True, width=200),
    )
    _answer_prompts(monkeypatch, hosts=["http://[fd00::1]:8080"])
    _connection(monkeypatch)

    result = runner.invoke(app, ["init"])

    assert result.exit_code == 0, result.output
    shown = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", spinner.getvalue())
    assert "Testing http://[fd00::1]:8080..." in shown


# --- what the file held --------------------------------------------------


def _latin_1(path: Path) -> None:
    path.write_bytes(f"# caf\xe9\nQBIT_HOST={HOST}\n".encode("latin-1"))


def _no_read_right(path: Path) -> None:
    if not hasattr(os, "geteuid") or os.geteuid() == 0:
        pytest.skip("this user reads any file")
    path.write_text(f"QBIT_HOST={HOST}\nOTHER=kept\n", encoding="utf-8")
    path.chmod(0)


def _a_folder(path: Path) -> None:
    path.mkdir()


def _a_pipe(path: Path) -> None:
    if not hasattr(os, "mkfifo"):
        pytest.skip("no named pipe here")
    os.mkfifo(path)


def _unread_instance_list(path: Path) -> None:
    path.write_text(f'QBIT_INSTANCES=a,"\nQBIT_HOST={HOST}\n', "utf-8")


def _held(path: Path) -> object:
    mode = path.lstat().st_mode
    if not stat.S_ISREG(mode):
        return mode
    path.chmod(0o600)
    content = path.read_bytes()
    path.chmod(mode)
    return mode, content


@pytest.mark.parametrize(
    ("make", "code"),
    [
        (_latin_1, ExitCode.ERROR),
        (_no_read_right, ExitCode.ERROR),
        (_a_folder, ExitCode.ERROR),
        (_a_pipe, ExitCode.ERROR),
        (_unread_instance_list, ExitCode.INVALID_USAGE),
    ],
)
def test_init_force_refuses_a_file_it_cannot_keep_before_any_question(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    make: Any,
    code: ExitCode,
) -> None:
    isolated_target.parent.mkdir(parents=True)
    make(isolated_target)
    before = _held(isolated_target)
    _fail_if_prompted(monkeypatch)
    attempts = _connection(monkeypatch)

    result = runner.invoke(app, ["init", "--force"])

    assert result.exit_code == code, result.output
    assert attempts == []
    assert _held(isolated_target) == before


@pytest.mark.parametrize("make", [_latin_1, _no_read_right, _a_pipe])
def test_a_save_over_a_file_it_cannot_keep_leaves_it(
    tmp_path: Path, make: Any
) -> None:
    """The write refuses by itself: the file may change after the check."""
    target = tmp_path / ".env"
    make(target)
    before = _held(target)

    with pytest.raises(OSError, match="not replaced"):
        write_connection_env_file(
            target,
            QbitConfig(host=HOST, username=USER, password=PASSWORD),
            force=True,
            merge=lambda existing, connection: connection,
        )

    assert _held(target) == before


def test_init_writes_the_file_the_commands_read(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    named = tmp_path / "named.env"
    named.write_text("OTHER=kept\n", encoding="utf-8")
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(named))
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)

    result = runner.invoke(app, ["init", "--force"])

    assert result.exit_code == 0, result.output
    assert not isolated_target.exists()
    assert "OTHER=kept\n" in named.read_text(encoding="utf-8")
    assert load_qbit_config(apply_settings=False).password == PASSWORD


@pytest.mark.parametrize(
    "body",
    [
        'alias a="b"\nif x; then y\nfi\n',
        f"QBIT_HOST={HOST}\nQBIT_USER=u\nnot a setting\n",
        f"QBIT_INSTANCES=main,box\nQBIT_MAIN_HOST={HOST}\nnot a setting\n",
    ],
    ids=["script", "one-line", "instances"],
)
def test_init_force_refuses_a_named_file_with_a_line_it_cannot_read(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    body: str,
) -> None:
    named = tmp_path / "named.env"
    named.write_text(body, encoding="utf-8")
    named.chmod(0o644)
    before = _held(named)
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(named))
    _fail_if_prompted(monkeypatch)
    attempts = _connection(monkeypatch)

    result = runner.invoke(app, ["init", "--force"])

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert attempts == []
    assert _held(named) == before


def test_a_save_refuses_a_named_file_that_got_an_unread_line(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The write refuses by itself: the file may change after the check."""
    named = tmp_path / "named.env"
    named.write_text("OTHER=kept\n", encoding="utf-8")
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(named))
    _answer_prompts(monkeypatch)
    changed = b"OTHER=kept\nnot a setting\n"

    def _factory(config: QbitConfig) -> Any:
        named.write_bytes(changed)
        return object()

    monkeypatch.setattr(
        "qbit_core.features.connection_setup.create_qbit_client", _factory
    )

    result = runner.invoke(app, ["init", "--force"])

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert named.read_bytes() == changed


@pytest.mark.parametrize("named", [False, True], ids=["user-file", "env-file"])
@pytest.mark.parametrize(
    ("rest", "told"),
    [
        ("HTTP_PROXY=http://proxy.invalid:2\n", "1 other line was"),
        (
            "# mine\nQBIT_PASSWORD=old\n\nHTTP_PROXY=http://proxy.invalid:2\n"
            'NOTE="a\nb"\n',
            "4 other lines were",
        ),
        ("QBIT_PASSWORD=old\n\n", ""),
    ],
    ids=["one", "several", "connection-only"],
)
def test_init_force_says_how_many_lines_another_host_takes_with_it(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    named: bool,
    rest: str,
    told: str,
) -> None:
    target = isolated_target
    if named:
        target = tmp_path / "named.env"
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "QBIT_HOST=http://other.invalid:1\n" + rest, encoding="utf-8"
    )
    monkeypatch.setenv("COLUMNS", "300")
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)

    result = runner.invoke(app, ["init", "--force"])

    assert result.exit_code == 0, result.output
    shown = " ".join(result.output.split())
    if told:
        assert told in shown
    else:
        assert "removed from the file" not in shown
    assert "http://proxy.invalid:2" not in shown


def test_init_force_keeps_line_endings_foreign_lines_and_mode(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    isolated_target.parent.mkdir(parents=True)
    isolated_target.write_bytes(
        f"# mine\r\nQBIT_HOST={HOST}\r\nQBIT_PASSWORD=old\r\n"
        'OTHER="a b"\r\n'.encode()
    )
    isolated_target.chmod(ENV_FILE_MODE)
    _answer_prompts(monkeypatch)
    _connection(monkeypatch)

    result = runner.invoke(app, ["init", "--force"])

    assert result.exit_code == 0, result.output
    written = isolated_target.read_bytes()
    assert written.startswith(b"# mine\r\n")
    assert b'OTHER="a b"\r\n' in written
    assert written.count(b"\n") == written.count(b"\r\n") == 5
    assert b"\r\r" not in written
    if os.name != "nt":
        assert stat.S_IMODE(isolated_target.stat().st_mode) == ENV_FILE_MODE
    assert load_qbit_config(apply_settings=False).password == PASSWORD


@pytest.mark.parametrize("instance", [None, "seedbox"])
@pytest.mark.parametrize(
    "password",
    [
        "a$b",
        "a${X}b",
        "${HOME}",
        "${X:-y}",
        "$${X}",
        "${",
        "${:-$}{",
        "open ${ and } close",
        "\"double\" and 'single'",
        "x # y",
        "#leading",
        "two  spaces",
        "back\\slash",
        "ends with\\",
        "\\n is not a line break",
        '\\"',
        "\\${X}",
        "a\u2028b\x0cc",
    ],
)
def test_a_typed_password_is_read_back_by_the_commands(
    runner: CliRunner,
    isolated_target: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    password: str,
    instance: str | None,
) -> None:
    # The selection holds for the whole process.
    request.addfinalizer(lambda: select_instance(None))
    monkeypatch.setenv("X", "expanded")
    isolated_target.parent.mkdir(parents=True)
    # A quoted line after the password's: a value left open would take it.
    isolated_target.write_text(
        f'QBIT_HOST={HOST}\nQBIT_PASSWORD=old\nOTHER="quoted"\n', "utf-8"
    )
    _answer_prompts(monkeypatch, passwords=[password])
    attempts = _connection(monkeypatch)
    chosen = [] if instance is None else ["--instance", instance]

    result = runner.invoke(app, ["init", "--force", *chosen])

    assert result.exit_code == 0, result.output
    assert attempts[0].password == password
    select_instance(instance)
    assert load_qbit_config(apply_settings=False).password == password
    assert 'OTHER="quoted"\n' in isolated_target.read_text(encoding="utf-8")

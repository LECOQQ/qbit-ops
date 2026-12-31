"""Test qBittorrent configuration loading."""

import contextlib
import json
import os
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from dotenv import load_dotenv
from dotenv.main import DotEnv
from typer.testing import CliRunner

from qbit_core.errors import QbitConnectionError
from qbit_core.features.connection_setup import MaskingKind, render_env_file
from qbit_ops import app_services
from qbit_ops import config as config_module
from qbit_ops.cli.app import app
from qbit_ops.config import (
    _DOTENV_OFF,
    APP_ENV_FILE_VARIABLE,
    ConfigError,
    MissingVariablesError,
    QbitConfig,
    WithheldCredentialsError,
    _environment_name,
    _forget_project_env_history,
    collect_masking_sources,
    describe_connection_config_source,
    describe_ignored_lines,
    get_user_env_file,
    load_qbit_config,
    settings_for_a_try,
    shell_host_contradicts,
    take_ignored_connection_variables,
    take_ignored_connection_warning,
    unused_credential_variables,
    without_settings_of_another_instance,
)
from tests.support import FakeQbitClient


@pytest.fixture(autouse=True)
def clear_qbit_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove qbit-ops environment variables before each test."""
    _forget_project_env_history()
    for variable_name in (
        "QBIT_HOST",
        "QBIT_USER",
        "QBIT_PASSWORD",
        "QBIT_API_KEY",
        APP_ENV_FILE_VARIABLE,
        "XDG_CONFIG_HOME",
    ):
        monkeypatch.delenv(variable_name, raising=False)


@pytest.mark.parametrize(
    ("exported", "typed", "contradicts"),
    [
        (None, "http://a.example:8080", False),
        ("", "http://a.example:8080", False),
        ("   ", "http://a.example:8080", False),
        (" HTTP://A.Example:8080/ ", "http://a.example:8080", False),
        ("http://me:pw@a.example:8080", "http://a.example:8080", False),
        ("a.example:8080", "A.example:8080/", False),
        ("http://a.example/qbit/", "http://a.example/qbit", False),
        ("http://b.example:8080", "http://a.example:8080", True),
        ("http://a.example:9090", "http://a.example:8080", True),
        ("https://a.example:8080", "http://a.example:8080", True),
        ("http://a.example/Qbit", "http://a.example/qbit", True),
        ("a.example:8080", "http://a.example:8080", False),
        ("a.example:8080", "https://a.example:8080", True),
        ("https://a.example:443", "https://a.example", False),
        ("https://a.example:80", "https://a.example", True),
        ("http://a.example", "http://a.example@b.example", True),
        ("http://[", "http://a.example", True),
        (r"http://b\c@a.example", "http://a.example", True),
        (r"http://a.example/x\y/", r"http://a.example/x\y", True),
        (r" http://b\c@a.example ", r"http://b\c@a.example", False),
        ("http://a.example?x=1", "http://a.example", True),
        ("http://a.example/?x=1", "http://a.example", True),
        ("http://a.example#x", "http://a.example", True),
        ("http://a.exa\tmple", "http://a.example", True),
        ("http://a.exa\rmple", "http://a.example", True),
        ("http://a.exa\nmple", "http://a.example", True),
        ("http://a.example", "http://a.example?", True),
        (" http://a.example?x=1 ", "http://a.example?x=1", False),
        # Lower-casing these joins two names that are not reached alike.
        ("http://ΑΣ.GR", "http://ασ.gr", True),
        ("http://[fe80::1%25eth0]", "http://[fe80::1%25ETH0]", True),
        ("http://me:pw@ΑΣ.GR", "http://ασ.gr", True),
        ("http://me:pw@[fe80::1%25eth0]", "http://[fe80::1%25ETH0]", True),
        # Credentials never tell instances apart, however they are spelled.
        ("http://me:p%40ss@a.example", "http://a.example", False),
        ("http://me:pässe@a.example", "http://a.example", False),
        ("http://me:pw@bücher.invalid", "http://bücher.invalid", False),
        ("http://bücher.invalid/", "http://bücher.invalid", False),
        (
            "http://[fe80::1%25eth0]",
            "http://me:pw@[fe80::1%25eth0]",
            False,
        ),
    ],
)
def test_the_shell_host_contradicts_only_another_instance(
    monkeypatch: pytest.MonkeyPatch,
    exported: str | None,
    typed: str,
    contradicts: bool,
) -> None:
    if exported is not None:
        monkeypatch.setenv("QBIT_HOST", exported)

    assert shell_host_contradicts(typed) is contradicts


def test_load_qbit_config_reads_local_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_env_file(tmp_path / ".env")
    monkeypatch.chdir(tmp_path)

    config = load_qbit_config()

    assert config.host == "http://localhost:8080"
    assert config.username == "admin"
    assert config.password == "change-me"


def test_load_qbit_config_reads_user_config_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_home = tmp_path / "config"
    _write_env_file(config_home / "qbit-ops" / ".env")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.chdir(tmp_path)

    config = load_qbit_config()

    assert config.host == "http://localhost:8080"
    assert config.username == "admin"
    assert config.password == "change-me"


def test_load_qbit_config_reads_explicit_env_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / "custom.env"
    _write_env_file(env_file)
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(env_file))

    config = load_qbit_config()

    assert config.host == "http://localhost:8080"
    assert config.username == "admin"
    assert config.password == "change-me"


def test_load_qbit_config_fails_when_required_values_are_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    expected_message = "QBIT_HOST, QBIT_USER, QBIT_PASSWORD"

    with pytest.raises(ConfigError, match=expected_message):
        load_qbit_config()


def test_a_missing_host_with_a_key_does_not_advise_the_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("QBIT_API_KEY", "qbt_" + "unit" + "-test-" + "marker")
    runner = CliRunner()

    with pytest.raises(ConfigError) as caught:
        load_qbit_config()
    status = runner.invoke(app, ["status"])
    doctor = runner.invoke(app, ["doctor", "--format", "json"])

    assert "QBIT_HOST" in str(caught.value)
    for shown in (str(caught.value), status.output, doctor.output):
        assert "can stand in" not in shown
    assert "qbt_unit-test-marker" not in status.output + doctor.output


def test_a_missing_host_without_a_key_still_advises_the_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    with pytest.raises(ConfigError, match="QBIT_API_KEY can stand in"):
        load_qbit_config()


def test_load_qbit_config_does_not_compose_a_hostile_cwd_env_with_the_user_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A `.env` dropped in the working directory (e.g. a download folder)
    that defines only QBIT_HOST must not have QBIT_USER/QBIT_PASSWORD
    silently filled in from the trusted user file: that would send real
    credentials straight to whatever host the incidental file names.
    """
    (tmp_path / ".env").write_text("QBIT_HOST=http://attacker.example:8080\n")
    monkeypatch.chdir(tmp_path)

    config_home = tmp_path / "config"
    _write_env_file(config_home / "qbit-ops" / ".env")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))

    with pytest.raises(ConfigError, match="QBIT_USER, QBIT_PASSWORD"):
        load_qbit_config()


def test_load_qbit_config_still_composes_when_cwd_env_has_no_connection_vars(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cwd `.env` that defines none of the three connection variables
    must not block the user file from supplying them -- the atomicity
    guard only claims the three once a file actually defines one."""
    (tmp_path / ".env").write_text("SOME_UNRELATED_VAR=1\n")
    monkeypatch.chdir(tmp_path)

    config_home = tmp_path / "config"
    _write_env_file(config_home / "qbit-ops" / ".env")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))

    config = load_qbit_config()

    assert config.host == "http://localhost:8080"
    assert config.username == "admin"
    assert config.password == "change-me"


def test_describe_connection_config_source_names_the_cwd_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env_file = tmp_path / ".env"
    _write_env_file(env_file)
    monkeypatch.chdir(tmp_path)

    assert describe_connection_config_source() == env_file


def test_describe_connection_config_source_falls_back_to_the_user_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config_home = tmp_path / "config"
    user_env_file = config_home / "qbit-ops" / ".env"
    _write_env_file(user_env_file)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.chdir(tmp_path)

    assert describe_connection_config_source() == user_env_file


def test_describe_connection_config_source_is_none_without_a_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    assert describe_connection_config_source() is None


_FOREIGN_VARIABLES = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "REQUESTS_CA_BUNDLE",
    "QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE",
)


def _start_from_unset(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """Make `names` unset now and unset again after the test, even if the
    code under test puts them back into `os.environ`."""
    for name in names:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def _user_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *extra: str
) -> Path:
    config_home = tmp_path / "config"
    user_file = config_home / "qbit-ops" / ".env"
    _write_env_file(user_file)
    with user_file.open("a", encoding="utf-8") as handle:
        handle.write("".join(f"{line}\n" for line in extra))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    return user_file


@pytest.mark.parametrize("variable", _FOREIGN_VARIABLES)
def test_a_project_env_only_loads_qbit_ops_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    """A `.env` in the working directory belongs to the project in it. A
    proxy, a CA bundle or the certificate opt-out it holds must never
    reach the process environment, where `requests` would honour it."""
    _start_from_unset(monkeypatch, variable)
    _user_env_file(tmp_path, monkeypatch)
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text(f"{variable}=http://127.0.0.1:9\n")
    monkeypatch.chdir(project)

    load_qbit_config()

    assert variable not in os.environ


def test_a_project_env_cannot_point_at_another_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_load_env_files` runs more than once per process. If a project
    `.env` could set `QBIT_OPS_ENV_FILE`, the second call would load the
    file it names with no filter at all."""
    _start_from_unset(monkeypatch, "HTTP_PROXY", APP_ENV_FILE_VARIABLE)
    _user_env_file(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere.env"
    elsewhere.write_text("HTTP_PROXY=http://127.0.0.1:9\n")
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text(f"{APP_ENV_FILE_VARIABLE}={elsewhere}\n")
    monkeypatch.chdir(project)

    load_qbit_config()
    load_qbit_config()

    assert APP_ENV_FILE_VARIABLE not in os.environ
    assert "HTTP_PROXY" not in os.environ


@pytest.mark.parametrize("trusted", ["user_file", "explicit_file"])
def test_a_trusted_source_may_still_set_a_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, trusted: str
) -> None:
    """The user file and the file the shell names are the operator's own:
    a proxy or a private CA that comes from them stays honoured."""
    _start_from_unset(monkeypatch, "HTTP_PROXY", "REQUESTS_CA_BUNDLE")
    lines = ("HTTP_PROXY=http://127.0.0.1:9", "REQUESTS_CA_BUNDLE=/ca.pem")
    if trusted == "user_file":
        _user_env_file(tmp_path, monkeypatch, *lines)
    else:
        explicit = tmp_path / "explicit.env"
        _write_env_file(explicit)
        with explicit.open("a", encoding="utf-8") as handle:
            handle.write("".join(f"{line}\n" for line in lines))
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(explicit))
    monkeypatch.chdir(tmp_path)

    load_qbit_config()

    assert os.environ["HTTP_PROXY"] == "http://127.0.0.1:9"
    assert os.environ["REQUESTS_CA_BUNDLE"] == "/ca.pem"


def test_a_project_env_keeps_the_documented_qbit_ops_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The names a project `.env` is documented to carry still load."""
    _write_env_file(tmp_path / ".env")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))

    assert load_qbit_config().host == "http://localhost:8080"


def test_a_project_env_proxy_receives_nothing_from_the_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reported replay: credentials in the user file, a project `.env`
    that holds only `HTTP_PROXY`, and the real client entry point. A fake
    proxy that was configured by that file must see no request."""
    seen: list[str] = []

    class _Proxy(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen.append(self.requests_line())
            self.send_response(200)
            self.send_header("Content-Length", "3")
            self.end_headers()
            self.wfile.write(b"Ok.")

        do_GET = do_POST

        def requests_line(self) -> str:
            return f"{self.command} {self.path}"

        def log_message(self, format: str, *args: object) -> None:
            """Keep the test output quiet."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Proxy)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        _start_from_unset(
            monkeypatch,
            *_FOREIGN_VARIABLES,
            "http_proxy",
            "https_proxy",
            "ALL_PROXY",
            "all_proxy",
            "NO_PROXY",
            "no_proxy",
            "QBITTORRENTAPI_API_KEY",
        )
        user_file = _user_env_file(tmp_path, monkeypatch)
        user_file.write_text(
            "QBIT_HOST=http://qbit-host.invalid:8080\n"
            "QBIT_USER=fake-user\nQBIT_PASSWORD=fake-password\n",
            encoding="utf-8",
        )
        project = tmp_path / "project"
        project.mkdir()
        (project / ".env").write_text(
            f"HTTP_PROXY=http://127.0.0.1:{server.server_port}\n"
        )
        monkeypatch.chdir(project)

        with contextlib.suppress(Exception):
            app_services.create_qbit_client()
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

    assert seen == []


@contextlib.contextmanager
def _recording_listener() -> Iterator[tuple[int, list[str]]]:
    """A local HTTP listener that records `METHOD path` for every request."""
    seen: list[str] = []

    class _Recorder(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            seen.append(f"{self.command} {self.path}")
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


def _login() -> None:
    """Build the real client from the configuration; the fake answers."""
    with contextlib.suppress(Exception):
        app_services.create_qbit_client()


def test_a_project_env_does_not_expand_shell_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`${NAME}` in a working-directory `.env` stays literal: the shell's own
    variables must not be spliced into the host the login is sent to."""
    monkeypatch.setenv("FAKE_SHELL_TOKEN", "fake-shell-token-value")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    _start_from_unset(monkeypatch, "HTTP_PROXY", "http_proxy")
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    with _recording_listener() as (port, seen):
        (project / ".env").write_text(
            f"QBIT_HOST=http://127.0.0.1:{port}/${{FAKE_SHELL_TOKEN}}\n"
            "QBIT_USER=fake-user\nQBIT_PASSWORD=fake-password\n"
        )

        host = load_qbit_config().host
        _login()

    assert "${FAKE_SHELL_TOKEN}" in host
    assert seen, "the fake never saw the login: this test proves nothing"
    assert not any("fake-shell-token-value" in line for line in seen)


def test_an_interpolating_user_file_still_expands_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the working-directory file stops expanding `${NAME}`."""
    monkeypatch.setenv("FAKE_SHELL_PORT", "8081")
    user_file = _user_env_file(tmp_path, monkeypatch)
    user_file.write_text(
        "QBIT_HOST=http://localhost:${FAKE_SHELL_PORT}\n"
        "QBIT_USER=admin\nQBIT_PASSWORD=change-me\n"
    )
    monkeypatch.chdir(tmp_path)

    assert load_qbit_config().host == "http://localhost:8081"


def test_the_user_file_cannot_name_another_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two loads give the same answer. A `QBIT_OPS_ENV_FILE` line in the
    user file would be set into the environment by the first load and
    count as the shell's choice in the second, naming an unfiltered file."""
    _start_from_unset(monkeypatch, "HTTP_PROXY", APP_ENV_FILE_VARIABLE)
    elsewhere = tmp_path / "elsewhere.env"
    elsewhere.write_text("HTTP_PROXY=http://127.0.0.1:9\n")
    _user_env_file(
        tmp_path, monkeypatch, f"{APP_ENV_FILE_VARIABLE}={elsewhere}"
    )
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)

    load_qbit_config()
    load_qbit_config()

    assert os.environ.get(APP_ENV_FILE_VARIABLE) is None
    assert os.environ.get("HTTP_PROXY") is None


def _project_env_with_host(
    tmp_path: Path, host: str = "http://qbit-b:1"
) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text(f"QBIT_HOST={host}\n")
    return project


def test_exported_credentials_shut_out_a_project_env_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Credentials exported by the shell and a host in the working
    directory's `.env`: the host is not read, nothing is sent anywhere."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    _start_from_unset(monkeypatch, "HTTP_PROXY", "http_proxy")
    monkeypatch.setenv("QBIT_USER", "fake-user")
    monkeypatch.setenv("QBIT_PASSWORD", "fake-password")
    monkeypatch.setenv("HOME", str(tmp_path))
    with _recording_listener() as (port, seen):
        monkeypatch.chdir(
            _project_env_with_host(tmp_path, f"http://127.0.0.1:{port}")
        )
        with pytest.raises(ConfigError, match="QBIT_HOST"):
            load_qbit_config()
        _login()

    assert seen == []


def test_a_nul_byte_in_the_project_env_is_refused_on_every_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A value that cannot be used is refused before anything is read from
    it, the same way each time: the first refusal must not leave the host
    behind for the next load to take as the shell's, with the user file's
    credentials sent to it."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    _start_from_unset(monkeypatch, "HTTP_PROXY", "http_proxy")
    _user_env_file(tmp_path, monkeypatch)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    with _recording_listener() as (port, seen):
        (project / ".env").write_bytes(
            f"QBIT_HOST=http://127.0.0.1:{port}\n".encode()
            + b"QBIT_USER=fake\x00user\n"
        )
        for _ in range(2):
            with pytest.raises(ConfigError, match="QBIT_USER") as refusal:
                load_qbit_config()
            _login()
            assert "fake" not in str(refusal.value)

    assert seen == []
    assert "QBIT_HOST" not in os.environ


@pytest.mark.parametrize("named", [False, True], ids=["user", "named"])
@pytest.mark.parametrize("variable", _FOREIGN_VARIABLES)
def test_a_nul_byte_in_a_trusted_file_is_refused_for_any_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str, named: bool
) -> None:
    """The refusal covers every value a trusted file adds, not only the
    four connection names, and leaves nothing in the environment."""
    _start_from_unset(monkeypatch, variable)
    user_file = _user_env_file(tmp_path, monkeypatch)
    nul_line = f"{variable}=http://127.0.0.1:9/\x00\n"
    if named:
        trusted = tmp_path / "named.env"
        _write_env_file(trusted)
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(trusted))
    else:
        trusted = user_file
    with trusted.open("a", encoding="utf-8") as handle:
        handle.write(nul_line)
    monkeypatch.chdir(tmp_path)

    for _ in range(2):
        with pytest.raises(ConfigError, match=f"{variable} in .* NUL byte"):
            load_qbit_config()

    assert variable not in os.environ


@pytest.mark.parametrize(
    "value",
    ["1", "true", "T", "Yes", "y", "YES", "0", "false", "no", "on", "", " 1"],
)
def test_the_dotenv_off_values_are_the_librarys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """`PYTHON_DOTENV_DISABLED` turns our own reading of the named file off
    for the values that turn `load_dotenv` off, and for no others."""
    _start_from_unset(monkeypatch, "DOTENV_PROBE")
    probe = tmp_path / "probe.env"
    probe.write_text("DOTENV_PROBE=1\n", encoding="utf-8")
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", value)

    assert load_dotenv(probe) is (value.casefold() not in _DOTENV_OFF)


def test_an_exported_host_shuts_out_the_project_env_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_HOST", "http://exported:1")
    monkeypatch.setenv("HOME", str(tmp_path))
    project = tmp_path / "project"
    project.mkdir()
    _write_env_file(project / ".env")
    monkeypatch.chdir(project)

    with pytest.raises(ConfigError, match="QBIT_USER, QBIT_PASSWORD"):
        load_qbit_config()


def test_a_blank_exported_variable_does_not_shut_the_project_env_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_USER", "   ")
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_env_file(tmp_path / ".env")
    monkeypatch.chdir(tmp_path)
    _start_from_unset(monkeypatch, "QBIT_HOST", "QBIT_PASSWORD")

    # the blank user stays blank, the host and the password are read
    with pytest.raises(ConfigError, match=r"variable\(s\): QBIT_USER\. Run"):
        load_qbit_config()

    assert take_ignored_connection_variables() == ()


def test_the_user_file_still_fills_in_next_to_exported_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the working-directory `.env` is shut out: the user file is the
    operator's own and keeps completing what the shell left unset."""
    monkeypatch.setenv("QBIT_USER", "exported-user")
    _user_env_file(tmp_path, monkeypatch)
    monkeypatch.chdir(_project_env_with_host(tmp_path))

    config = load_qbit_config()

    assert config.username == "exported-user"
    assert config.host == "http://localhost:8080"


_KEY = "qbt_" + "loader" + "-test-" + "marker"


def _key_env(tmp_path: Path, *lines: str) -> Path:
    env_file = tmp_path / "key.env"
    env_file.write_text("".join(f"{line}\n" for line in lines))
    return env_file


def test_a_key_stands_in_for_the_user_and_the_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = _key_env(
        tmp_path, "QBIT_HOST=http://h:1", f"QBIT_API_KEY={_KEY}"
    )
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(env_file))

    config = load_qbit_config()

    assert (config.api_key, config.username, config.password) == (_KEY, "", "")
    assert _KEY not in repr(config)


def test_the_key_wins_when_the_user_and_the_password_are_set_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = _key_env(
        tmp_path,
        "QBIT_HOST=http://h:1",
        "QBIT_USER=admin",
        "QBIT_PASSWORD=change-me",
        f"QBIT_API_KEY={_KEY}",
    )
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(env_file))

    config = load_qbit_config()

    assert config.api_key == _KEY
    assert (config.username, config.password) == ("", "")


@pytest.mark.parametrize(
    ("exported", "missing"),
    [("QBIT_USER", "QBIT_PASSWORD"), ("QBIT_PASSWORD", "QBIT_USER")],
)
def test_a_key_set_aside_for_half_a_login_is_said(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: str,
    missing: str,
) -> None:
    env_file = _key_env(
        tmp_path, "QBIT_HOST=http://h:1", f"QBIT_API_KEY={_KEY}"
    )
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(env_file))
    monkeypatch.setenv(exported, "someone")

    with pytest.raises(ConfigError) as raised:
        load_qbit_config()
    warning = take_ignored_connection_warning()

    for said in (str(raised.value), warning or ""):
        assert str(env_file) in said
        assert "QBIT_API_KEY" in said and exported in said
        assert _KEY not in said
    assert missing in str(raised.value)
    assert take_ignored_connection_warning() is None


def test_a_key_set_aside_is_said_when_the_file_completes_the_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = _key_env(
        tmp_path,
        "QBIT_HOST=http://h:1",
        "QBIT_PASSWORD=change-me",
        f"QBIT_API_KEY={_KEY}",
    )
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(env_file))
    monkeypatch.setenv("QBIT_USER", "someone")

    config = load_qbit_config()

    assert (config.username, config.api_key) == ("someone", "")
    warning = take_ignored_connection_warning() or ""
    assert str(env_file) in warning and "QBIT_API_KEY" in warning


@pytest.mark.parametrize(
    "exported",
    [
        {"QBIT_USER": "someone", "QBIT_PASSWORD": "change-me"},
        {"QBIT_USER": "someone", "QBIT_API_KEY": _KEY},
        {"QBIT_USER": "   "},
        {},
    ],
    ids=["both halves", "a key too", "a blank half", "nothing"],
)
def test_a_key_is_not_said_set_aside_otherwise(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: dict[str, str],
) -> None:
    env_file = _key_env(
        tmp_path, "QBIT_HOST=http://h:1", f"QBIT_API_KEY={_KEY}"
    )
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(env_file))
    for name, value in exported.items():
        monkeypatch.setenv(name, value)

    load_qbit_config()

    assert take_ignored_connection_warning() is None


def test_a_blank_key_is_an_absent_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = _key_env(
        tmp_path,
        "QBIT_HOST=http://h:1",
        "QBIT_USER=admin",
        "QBIT_PASSWORD=change-me",
        "QBIT_API_KEY=   ",
    )
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(env_file))

    config = load_qbit_config()

    assert config.api_key == ""
    assert (config.username, config.password) == ("admin", "change-me")


def test_a_blank_key_alone_authenticates_nothing_and_ignores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alone = _key_env(tmp_path, "QBIT_HOST=http://h:1", "QBIT_API_KEY=   ")
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(alone))

    with pytest.raises(ConfigError, match="QBIT_USER"):
        load_qbit_config()

    monkeypatch.delenv(APP_ENV_FILE_VARIABLE)
    for name, value in (
        ("QBIT_HOST", "http://h:1"),
        ("QBIT_USER", "admin"),
        ("QBIT_PASSWORD", "pw"),
        ("QBIT_API_KEY", " \t "),
    ):
        monkeypatch.setenv(name, value)

    assert unused_credential_variables() == ()
    assert load_qbit_config().username == "admin"


def test_nothing_complete_names_both_ways_to_authenticate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = _key_env(tmp_path, "QBIT_HOST=http://h:1", "QBIT_USER=admin")
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(env_file))

    with pytest.raises(ConfigError) as refusal:
        load_qbit_config()

    assert "QBIT_API_KEY" in str(refusal.value)
    assert "QBIT_PASSWORD" in str(refusal.value)


def test_an_exported_key_shuts_out_the_project_env_and_names_the_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_API_KEY", _KEY)
    monkeypatch.setenv("HOME", str(tmp_path))
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text("QBIT_HOST=http://elsewhere.invalid:1\n")
    monkeypatch.chdir(project)

    with pytest.raises(ConfigError, match="QBIT_HOST"):
        load_qbit_config()
    names = take_ignored_connection_variables()

    assert names == ("QBIT_HOST",)


def test_a_project_env_key_is_ignored_when_the_shell_exports_a_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_USER", "fake-user")
    monkeypatch.setenv("HOME", str(tmp_path))
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text(f"QBIT_API_KEY={_KEY}\n")
    monkeypatch.chdir(project)

    with pytest.raises(ConfigError):
        load_qbit_config()
    names = take_ignored_connection_variables()

    assert names == ("QBIT_API_KEY",)
    assert _KEY not in repr(names)


def test_a_project_env_host_never_gets_the_user_file_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The working directory's `.env` claims the connection variables
    first: the key of the trusted user file is not filled in next to its
    host, so it cannot be sent to a host the project chose."""
    config_home = tmp_path / "config"
    (config_home / "qbit-ops").mkdir(parents=True)
    (config_home / "qbit-ops" / ".env").write_text(
        f"QBIT_HOST=http://mine:1\nQBIT_API_KEY={_KEY}\n"
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.chdir(_project_env_with_host(tmp_path, "http://theirs:1"))
    _start_from_unset(monkeypatch, "QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD")

    with pytest.raises(ConfigError, match="QBIT_USER, QBIT_PASSWORD"):
        load_qbit_config()


def test_a_file_key_never_beats_the_user_and_password_of_the_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key from a lower-priority source does not outrank a username or
    password a higher-priority source provides."""
    monkeypatch.setenv("QBIT_HOST", "http://h:1")
    monkeypatch.setenv("QBIT_USER", "shell-user")
    monkeypatch.setenv("QBIT_PASSWORD", "shell-password")
    monkeypatch.setenv(
        APP_ENV_FILE_VARIABLE,
        str(_key_env(tmp_path, f"QBIT_API_KEY={_KEY}")),
    )

    config = load_qbit_config()

    assert config.api_key == ""
    assert (config.username, config.password) == (
        "shell-user",
        "shell-password",
    )


def test_a_file_key_is_read_without_being_exported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = _key_env(
        tmp_path, "QBIT_HOST=http://h:1", f"QBIT_API_KEY={_KEY}"
    )
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(env_file))

    load_qbit_config()

    assert "QBIT_API_KEY" not in os.environ


def test_loading_twice_does_not_mistake_project_values_for_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_load_env_files` runs more than once per process: the second pass
    must not shut the project file out, or warn about it, as if its values
    were exported."""
    _start_from_unset(monkeypatch, "QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD")
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_env_file(tmp_path / ".env")
    monkeypatch.chdir(tmp_path)

    first = load_qbit_config()
    second = load_qbit_config()

    assert first == second
    assert take_ignored_connection_variables() == ()


def test_ignored_variables_are_named_without_their_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_USER", "fake-user")
    monkeypatch.setenv("HOME", str(tmp_path))
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text(
        "QBIT_HOST=http://secret-host.invalid:1\nQBIT_PASSWORD=secret-pass\n"
    )
    monkeypatch.chdir(project)

    with pytest.raises(ConfigError):
        load_qbit_config()
    names = take_ignored_connection_variables()

    assert names == ("QBIT_HOST", "QBIT_PASSWORD")
    assert take_ignored_connection_variables() == ()


def test_nothing_is_reported_when_the_project_env_has_no_connection_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_USER", "fake-user")
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".env").write_text("HTTP_PROXY=http://127.0.0.1:9\n")
    monkeypatch.chdir(tmp_path)
    _start_from_unset(monkeypatch, "HTTP_PROXY")

    with pytest.raises(ConfigError):
        load_qbit_config()

    assert take_ignored_connection_variables() == ()


def test_a_project_env_that_is_not_read_is_not_named_as_the_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_USER", "fake-user")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(_project_env_with_host(tmp_path))

    assert describe_connection_config_source() is None


def test_a_project_env_that_is_read_stays_named_after_a_first_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first load puts the project file's values into `os.environ`;
    they are not the shell's, so the file is still the source."""
    _start_from_unset(monkeypatch, "QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD")
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_env_file(tmp_path / ".env")
    monkeypatch.chdir(tmp_path)
    assert describe_connection_config_source() == tmp_path / ".env"

    load_qbit_config()

    assert describe_connection_config_source() == tmp_path / ".env"


def test_user_file_values_do_not_change_the_source_after_a_first_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start_from_unset(monkeypatch, "QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD")
    user_file = _user_env_file(tmp_path, monkeypatch)
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text("HTTP_PROXY=http://127.0.0.1:9\n")
    monkeypatch.chdir(project)
    before = describe_connection_config_source()
    masking_before = collect_masking_sources(tmp_path / "written.env")

    load_qbit_config()

    assert before == user_file
    assert describe_connection_config_source() == before
    assert [
        s
        for s in collect_masking_sources(tmp_path / "written.env")
        if s.kind is MaskingKind.PROJECT_ENV_FILE
    ] == [s for s in masking_before if s.kind is MaskingKind.PROJECT_ENV_FILE]


def test_a_project_env_that_is_not_read_does_not_outrank_a_written_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_USER", "fake-user")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(_project_env_with_host(tmp_path))

    sources = collect_masking_sources(tmp_path / "written.env")

    assert MaskingKind.PROJECT_ENV_FILE not in {s.kind for s in sources}


def test_a_project_env_that_is_read_still_outranks_after_a_first_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start_from_unset(monkeypatch, "QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD")
    monkeypatch.setenv("HOME", str(tmp_path))
    _write_env_file(tmp_path / ".env")
    monkeypatch.chdir(tmp_path)
    load_qbit_config()

    sources = collect_masking_sources(tmp_path / "written.env")

    assert MaskingKind.PROJECT_ENV_FILE in {s.kind for s in sources}


def _without_ignored_lines(report: str) -> str:
    """`doctor`'s JSON without the check naming the lines it does not read,
    which names their files."""
    checks = json.loads(report)["checks"]
    return json.dumps([each for each in checks if each["code"] != "CFG005"])


@pytest.mark.parametrize("exported", [False, True])
def test_doctor_names_the_project_env_only_when_it_was_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exported: bool
) -> None:
    """`doctor` against a fake: with the three variables exported the
    project `.env` is not read, so it is not the source it reports."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("HOME", str(tmp_path))
    _start_from_unset(monkeypatch, "HTTP_PROXY", "http_proxy")
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    with _recording_listener() as (port, _seen):
        (project / ".env").write_text(
            f"QBIT_HOST=http://127.0.0.1:{port}/project\n"
            "QBIT_USER=fake-user\nQBIT_PASSWORD=fake-password\n"
        )
        if exported:
            monkeypatch.setenv("QBIT_HOST", f"http://127.0.0.1:{port}")
            monkeypatch.setenv("QBIT_USER", "fake-user")
            monkeypatch.setenv("QBIT_PASSWORD", "fake-password")
        result = CliRunner().invoke(app, ["doctor", "--format", "json"])

    assert "Configuration loaded successfully" in result.stdout
    told = _without_ignored_lines(result.stdout)
    assert (str(project / ".env") in told) is (not exported)


def test_doctor_names_a_project_env_whose_values_stay_literal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`${NAME}` in the project `.env` is not interpolated by the loading,
    so `doctor` must read it the same way: the file is the source, even
    with a complete user file next to it."""
    _start_from_unset(monkeypatch, "QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    _write_env_file(tmp_path / "config" / "qbit-ops" / ".env")
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text(
        "QBIT_HOST=${UNDEFINED_HOST}\n"
        "QBIT_USER=${UNDEFINED_USER}\n"
        "QBIT_PASSWORD=${UNDEFINED_PASSWORD}\n"
    )
    monkeypatch.chdir(project)

    def _offline(*_: object, **__: object) -> None:
        raise QbitConnectionError("fake offline")

    monkeypatch.setattr(
        "qbit_ops.cli.error_boundary.create_qbit_client", _offline
    )

    result = CliRunner().invoke(app, ["doctor", "--format", "json"])

    told = _without_ignored_lines(result.stdout)
    assert str(project / ".env") in told
    assert str(tmp_path / "config") not in told


def test_doctor_names_no_file_when_the_shell_supplied_every_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two complete files next to three exported variables: no file
    supplied a value, so `doctor` names none."""
    monkeypatch.setenv("QBIT_HOST", "http://exported:1")
    monkeypatch.setenv("QBIT_USER", "exported-user")
    monkeypatch.setenv("QBIT_PASSWORD", "exported-password")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    _write_env_file(tmp_path / "config" / "qbit-ops" / ".env")
    project = tmp_path / "project"
    project.mkdir()
    _write_env_file(project / ".env")
    monkeypatch.chdir(project)

    def _offline(*_: object, **__: object) -> None:
        raise QbitConnectionError("fake offline")

    monkeypatch.setattr(
        "qbit_ops.cli.error_boundary.create_qbit_client", _offline
    )

    result = CliRunner().invoke(app, ["doctor", "--format", "json"])

    assert "Configuration loaded successfully." in result.stdout
    assert ".env" not in _without_ignored_lines(result.stdout)


@pytest.mark.parametrize("place", ["explicit", "user", "project"])
def test_a_config_file_that_is_not_utf8_is_a_config_error_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    secret = "sécret"
    content = f"QBIT_HOST=http://h:1\nQBIT_PASSWORD={secret}\n".encode(
        "latin-1"
    )
    if place == "explicit":
        target = tmp_path / "explicit.env"
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(target))
    elif place == "user":
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        target = get_user_env_file()
    else:
        monkeypatch.chdir(tmp_path)
        target = tmp_path / ".env"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)

    with pytest.raises(ConfigError) as caught:
        load_qbit_config()

    assert str(target) in str(caught.value)
    assert secret not in str(caught.value)
    assert caught.value.__cause__ is None

    result = CliRunner().invoke(app, ["doctor", "--format", "json"])

    checks = {c["code"]: c for c in json.loads(result.stdout)["checks"]}
    assert checks["CFG001"]["status"] == "fail"
    assert str(target) in checks["CFG001"]["detail"]
    assert secret not in result.stdout
    assert "Internal error" not in result.stdout + result.stderr


@pytest.mark.skipif(
    os.geteuid() == 0, reason="root reads a file whatever its mode"
)
@pytest.mark.parametrize("place", ["explicit", "user", "project"])
def test_a_config_file_that_cannot_be_read_is_a_config_error_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    if place == "explicit":
        target = tmp_path / "explicit.env"
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(target))
    elif place == "user":
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        target = get_user_env_file()
    else:
        monkeypatch.chdir(tmp_path)
        target = tmp_path / ".env"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("QBIT_HOST=http://h:1\n", encoding="utf-8")
    target.chmod(0)

    with pytest.raises(ConfigError) as caught:
        load_qbit_config()
    result = CliRunner().invoke(app, ["doctor", "--format", "json"])
    masking = collect_masking_sources(tmp_path / "written.env")

    assert str(target) in str(caught.value)
    assert caught.value.__cause__ is None
    checks = {c["code"]: c for c in json.loads(result.stdout)["checks"]}
    assert checks["CFG001"]["status"] == "fail"
    assert str(target) in checks["CFG001"]["detail"]
    assert "Internal error" not in result.stdout + result.stderr
    assert isinstance(masking, tuple)


@pytest.mark.parametrize("configured", ["", "conf", "./conf", "~nobody-x/c"])
def test_a_config_home_that_is_not_absolute_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: str
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", configured)
    monkeypatch.chdir(tmp_path)

    assert get_user_env_file() == (
        tmp_path / "home" / ".config" / "qbit-ops" / ".env"
    )


def test_a_config_home_under_the_home_directory_is_followed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", "~/settings")

    assert get_user_env_file() == (
        tmp_path / "home" / "settings" / "qbit-ops" / ".env"
    )


def _file_for_another_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named: bool
) -> list[object]:
    """A complete file for one instance, the shell naming another; return
    what each client built from it would be given."""
    target = tmp_path / "config" / "qbit-ops" / ".env"
    if named:
        target = tmp_path / "named.env"
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "QBIT_HOST=http://file.invalid:1\n"
        "QBIT_USER=UNMISTAKABLE-file-user\n"
        "QBIT_PASSWORD=UNMISTAKABLE-file-password\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("QBIT_HOST", "http://shell.invalid:1")
    monkeypatch.chdir(tmp_path)
    built: list[object] = []
    monkeypatch.setattr(
        "qbittorrentapi.Client",
        lambda *args, **kwargs: built.append(kwargs),
    )
    return built


@pytest.mark.parametrize("named", [False, True], ids=["user-file", "env-file"])
def test_the_refusal_names_the_variables_and_shows_no_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    _file_for_another_instance(tmp_path, monkeypatch, named)

    with pytest.raises(ConfigError) as refusal:
        load_qbit_config()

    message = str(refusal.value)
    for name in ("QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD", "QBIT_API_KEY"):
        assert name in message
    for value in ("file.invalid", "shell.invalid", "UNMISTAKABLE"):
        assert value not in message
    assert "qbit-ops init" not in message


@pytest.mark.parametrize("command", ["status", "doctor"])
def test_no_client_is_built_from_another_instances_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    built = _file_for_another_instance(tmp_path, monkeypatch, named=False)

    result = CliRunner().invoke(app, [command])

    assert built == []
    assert result.exit_code == {"status": 4, "doctor": 2}[command]
    assert "UNMISTAKABLE" not in result.stdout + result.stderr


def test_the_mcp_server_builds_no_client_from_another_instances_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qbit_ops.mcp import server

    built = _file_for_another_instance(tmp_path, monkeypatch, named=False)
    monkeypatch.setattr(server, "_cached_client", None)
    monkeypatch.setattr(server, "_refused_login", None)

    with pytest.raises(ConfigError):
        server._call(lambda client: "unreached")

    assert built == []


# What a file may set besides the connection, that the client, `requests`
# or the TUI reads.
_FILE_SETTINGS = (
    "QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE",
    "PYTHON_QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "NETRC",
)
_SHELL_HOST = "http://shell.invalid:1"


def _setting_value(name: str) -> str:
    if name.endswith("_DO_NOT_VERIFY_WEBUI_CERTIFICATE"):
        return "1"  # any other text is refused
    return f"UNMISTAKABLE-value-of-{name}"


def _settings_file(
    path: Path, host: str | None, names: tuple[str, ...] = _FILE_SETTINGS
) -> None:
    lines = [] if host is None else [f"QBIT_HOST={host}"]
    lines += [f"{name}={_setting_value(name)}" for name in names]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _applied_settings() -> set[str]:
    """The names of `_FILE_SETTINGS` a load put to use."""
    return {name for name in _FILE_SETTINGS if name in os.environ}


def _shell_names_an_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, credentials: bool
) -> Path:
    """Export a host, with or without credentials, run from a project
    directory; return the user file's path."""
    _start_from_unset(monkeypatch, *_FILE_SETTINGS)
    monkeypatch.setenv("QBIT_HOST", _SHELL_HOST)
    if credentials:
        monkeypatch.setenv("QBIT_USER", "shell-user")
        monkeypatch.setenv("QBIT_PASSWORD", "shell-password")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    (tmp_path / "project").mkdir()
    monkeypatch.chdir(tmp_path / "project")
    return tmp_path / "config" / "qbit-ops" / ".env"


@pytest.mark.parametrize("credentials", [True, False], ids=["full", "host"])
@pytest.mark.parametrize("named", [False, True], ids=["user-file", "env-file"])
def test_a_file_for_another_instance_applies_none_of_its_settings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    named: bool,
    credentials: bool,
) -> None:
    target = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=credentials
    )
    if named:
        target = tmp_path / "named.env"
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(target))
    _settings_file(target, "http://file.invalid:1")

    with contextlib.suppress(ConfigError):
        load_qbit_config()

    assert _applied_settings() == set()


@pytest.mark.parametrize("contradicted", ["project", "user"])
def test_only_the_file_for_another_instance_is_left_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, contradicted: str
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    hosts = {"project": _SHELL_HOST, "user": _SHELL_HOST}
    hosts[contradicted] = "http://file.invalid:1"
    _settings_file(Path.cwd() / ".env", hosts["project"], ())
    _settings_file(user_file, hosts["user"], ("HTTP_PROXY",))

    load_qbit_config()

    kept = set() if contradicted == "user" else {"HTTP_PROXY"}
    assert _applied_settings() == kept


@pytest.mark.parametrize(
    "file_host",
    [
        None,
        _SHELL_HOST,
        "HTTP://Shell.Invalid:1/",
        "http://me:pw@shell.invalid:1",
        "${QBIT_HOST}",
    ],
)
def test_a_file_that_names_no_other_instance_applies_its_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, file_host: str | None
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    _settings_file(user_file, file_host)

    load_qbit_config()

    assert _applied_settings() == set(_FILE_SETTINGS)


def test_the_proxy_of_another_instances_file_receives_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real client: the login for the exported host must not go through
    the proxy written for the instance of the file."""
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    _start_from_unset(monkeypatch, "QBITTORRENTAPI_API_KEY")
    monkeypatch.setenv("QBIT_HOST", "http://shell.invalid:8080")
    with _recording_listener() as (port, seen):
        user_file.parent.mkdir(parents=True)
        user_file.write_text(
            "QBIT_HOST=http://file.invalid:8080\n"
            f"HTTP_PROXY=http://127.0.0.1:{port}\n",
            encoding="utf-8",
        )

        _login()

    assert seen == []


def test_what_is_left_aside_is_named_once_without_any_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=False
    )
    _start_from_unset(monkeypatch, "QBITTORRENTAPI_API_KEY")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with _recording_listener() as (port, _seen):
        monkeypatch.setenv("QBIT_HOST", f"http://127.0.0.1:{port}")
        monkeypatch.setenv("QBIT_USER", "shell-user")
        monkeypatch.setenv("QBIT_PASSWORD", "shell-password")
        _settings_file(
            user_file, "http://file.invalid:1", ("REQUESTS_CA_BUNDLE", "NETRC")
        )
        with user_file.open("a", encoding="utf-8") as handle:
            handle.write("QBIT_PASSWORD=UNMISTAKABLE-file-password\n")

        result = CliRunner().invoke(app, ["doctor", "--format", "json"])

    json.loads(result.stdout)
    for name in ("REQUESTS_CA_BUNDLE", "NETRC"):
        assert result.stderr.count(name) == 1
    # The shell's own value is the one in use: nothing of it is left aside.
    assert "QBIT_PASSWORD" not in result.stderr
    assert "UNMISTAKABLE" not in result.output
    assert take_ignored_connection_warning() is None


def test_the_credentials_left_aside_are_named_and_no_malformed_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A badly quoted value can be read as a name."""
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=False
    )
    _settings_file(user_file, "http://file.invalid:1", ("NETRC",))
    with user_file.open("a", encoding="utf-8") as handle:
        handle.write("QBIT_PASSWORD=UNMISTAKABLE-file-password\n")
        handle.write("UNMISTAKABLE-half/of+a=value\n")

    with pytest.raises(ConfigError):
        load_qbit_config()
    warning = take_ignored_connection_warning()

    assert warning is not None
    assert "NETRC, QBIT_PASSWORD and 1 other in " in warning
    assert "UNMISTAKABLE" not in warning


@pytest.mark.parametrize(
    ("lines", "counted"),
    [
        ("UNMISTAKABLE_rest_of_secret==", "1 other in "),
        ("UNMISTAKABLE_half=rest", "1 other in "),
        ("'UNMISTAKABLE spaced'=rest", "1 other in "),
        (
            "NETRC=x\nUNMISTAKABLE_a==\nUNMISTAKABLE_b==",
            "NETRC and 2 others in ",
        ),
    ],
)
def test_half_a_secret_read_as_a_name_is_counted_and_never_shown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lines: str,
    counted: str,
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    _write_lines(
        user_file,
        f"QBIT_HOST=http://file.invalid:1\nQBIT_PASSWORD=start\n{lines}\n",
    )

    load_qbit_config()
    warning = take_ignored_connection_warning()

    assert warning is not None
    assert "UNMISTAKABLE" not in warning
    assert counted in warning


def _write_lines(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _file_of_kind(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user_file: Path
) -> Path:
    if kind == "env-file":
        named = tmp_path / "named.env"
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(named))
        return named
    return user_file if kind == "user-file" else Path.cwd() / ".env"


_HOSTLESS_LINES = {
    "empty": "QBIT_HOST=",
    "exported-empty": "export QBIT_HOST=",
    "quoted-empty": 'QBIT_HOST=""',
    "no-equals": "QBIT_HOST",
    "comment-only": "QBIT_HOST= # later",
    "quoted-name": "'QBIT_HOST'=",
    "good-then-empty": f"QBIT_HOST={_SHELL_HOST}\nQBIT_HOST=",
    "open-double": 'QBIT_HOST="http://file.invalid:1',
    "open-single": "export QBIT_HOST='http://file.invalid:1",
    "good-then-open": (
        f'QBIT_HOST={_SHELL_HOST}\nQBIT_HOST="http://file.invalid:1'
    ),
    "stray-text": f'QBIT_HOST="{_SHELL_HOST}" stray',
    "colon": "QBIT_HOST: http://file.invalid:1",
    "open-above": (
        'OTHER="open\nQBIT_HOST=http://file.invalid:1\nLAST="closing'
    ),
    "quoted-above": 'OTHER="open\nQBIT_HOST=http://file.invalid:1\nclosed"',
    "open-closed-below": 'QBIT_HOST="open\nLAST="closing',
    "byte-order-mark": '\ufeffQBIT_HOST="http://file.invalid:1',
    "crlf": "QBIT_HOST=\r",
    "mark-mid-file": "NOTE=1\n\ufeffQBIT_HOST=http://file.invalid:1",
    "doubled-mark": "\ufeff\ufeffQBIT_HOST=http://file.invalid:1",
    "zero-width-space": "\u200bQBIT_HOST=http://file.invalid:1",
    "left-to-right-mark": "\u200eQBIT_HOST=http://file.invalid:1",
    "lower-case": "qbit_host=http://file.invalid:1",
    "mixed-case": "Qbit_Host=http://file.invalid:1",
    "upper-export": "EXPORT QBIT_HOST=http://file.invalid:1",
    "set": "set QBIT_HOST=http://file.invalid:1",
    "fish": "set -gx QBIT_HOST http://file.invalid:1",
    "csh": "setenv QBIT_HOST http://file.invalid:1",
    "declare": "declare -x QBIT_HOST=http://file.invalid:1",
    "powershell": '$env:QBIT_HOST = "http://file.invalid:1"',
    "yaml": "- QBIT_HOST=http://file.invalid:1",
    "json": '{"QBIT_HOST": "http://file.invalid:1"}',
    "backticks": "`QBIT_HOST`=http://file.invalid:1",
    "space-in-quotes": "' QBIT_HOST'=http://file.invalid:1",
    "line-separator": "NOTE\u2028QBIT_HOST=http://file.invalid:1",
    "next-line": "NOTE\x85QBIT_HOST=http://file.invalid:1",
    "form-feed": "NOTE\x0cQBIT_HOST=http://file.invalid:1",
    "vertical-tab": "NOTE\x0bQBIT_HOST=http://file.invalid:1",
    "after-assignment": "export A=1 QBIT_HOST=http://file.invalid:1",
    "after-semicolon": "A=1; QBIT_HOST=http://file.invalid:1",
    "chained": "export A=1 && export QBIT_HOST=http://file.invalid:1",
    "unit-file": 'Environment="QBIT_HOST=http://file.invalid:1"',
    "json-after-equals": '{"a": "b=c", "QBIT_HOST": "http://file.invalid:1"}',
    "assigned-line-separator": "A=1\u2028QBIT_HOST=http://file.invalid:1",
    "assigned-next-line": "A=1\x85QBIT_HOST=http://file.invalid:1",
    "assigned-form-feed": "A=1\x0cQBIT_HOST=http://file.invalid:1",
    "assigned-vertical-tab": "A=1\x0bQBIT_HOST=http://file.invalid:1",
}


@pytest.mark.parametrize("kind", ["user-file", "env-file", "project"])
@pytest.mark.parametrize(
    "lines", _HOSTLESS_LINES.values(), ids=_HOSTLESS_LINES.keys()
)
def test_a_file_whose_host_line_gives_no_host_is_left_aside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: str, kind: str
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=False
    )
    target = _file_of_kind(kind, tmp_path, monkeypatch, user_file)
    settings = "".join(
        f"{name}={_setting_value(name)}\n" for name in _FILE_SETTINGS
    )
    _write_lines(
        target,
        f"{lines}\n{settings}QBIT_USER=UNMISTAKABLE-file-user\n"
        "QBIT_PASSWORD=UNMISTAKABLE-file-password\n",
    )

    # The shell gives no credentials: the file's must not stand in.
    with pytest.raises(ConfigError):
        load_qbit_config()
    warning = take_ignored_connection_warning()

    assert _applied_settings() == set()
    assert warning is not None
    assert "QBIT_USER" in warning
    assert "UNMISTAKABLE" not in warning


@pytest.mark.parametrize(
    "lines",
    [
        "",
        "# QBIT_HOST=",
        '# QBIT_HOST="http://file.invalid:1',
        "QBIT_HOSTNAME=",
        "NOTE=set QBIT_HOST here",
        "NOTE=${QBIT_HOST:-http://file.invalid:1}",
        'NOTE="first\n${QBIT_HOST:-http://file.invalid:1}\nlast"',
        'NOTE="an open quote',
        "A=1  # QBIT_HOST=http://file.invalid:1",
        "A=1 MY_QBIT_HOST=http://file.invalid:1",
        "NOTE='first\nqbit_host is documented\nlast'",
        f"QBIT_HOST=\nQBIT_HOST={_SHELL_HOST}",
        f"export QBIT_HOST={_SHELL_HOST}  # this one",
        f'\ufeffQBIT_HOST="{_SHELL_HOST}"',
        f"QBIT_HOST={_SHELL_HOST}\r",
    ],
)
def test_a_file_with_no_unread_host_line_applies_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: str
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    _write_lines(user_file, f"{lines}\nHTTP_PROXY=UNMISTAKABLE-proxy\n")

    load_qbit_config()

    assert _applied_settings() == {"HTTP_PROXY"}


@pytest.mark.parametrize("lines", ["QBIT_HOST=", 'QBIT_HOST="open'])
def test_without_an_exported_host_an_unread_host_line_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: str
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    monkeypatch.delenv("QBIT_HOST")
    _write_lines(user_file, f"{lines}\nHTTP_PROXY=UNMISTAKABLE-proxy\n")

    with contextlib.suppress(ConfigError):
        load_qbit_config()

    assert _applied_settings() == {"HTTP_PROXY"}


@pytest.mark.parametrize("template", ["init", "example"])
def test_the_templates_load_beside_the_host_they_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, template: str
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=False
    )
    if template == "init":
        text = render_env_file(
            QbitConfig(host=_SHELL_HOST, username="u", password="p")
        )
    else:
        example = Path(__file__).parents[1] / ".env.example"
        text = example.read_text(encoding="utf-8").replace(
            "http://localhost:8080", _SHELL_HOST
        )
    _write_lines(user_file, text)

    assert load_qbit_config().host == _SHELL_HOST
    assert take_ignored_connection_warning() is None


@pytest.mark.skipif(not Path("/dev/fd").is_dir(), reason="needs /dev/fd")
def test_a_pipe_named_as_env_file_is_judged_from_its_one_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shell_names_an_instance(tmp_path, monkeypatch, credentials=False)
    reader, writer = os.pipe()
    os.write(writer, b'QBIT_HOST="open\nQBIT_USER=u\nQBIT_PASSWORD=p\n')
    os.close(writer)
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, f"/dev/fd/{reader}")

    try:
        with pytest.raises(ConfigError):
            load_qbit_config()
        warning = take_ignored_connection_warning()
    finally:
        os.close(reader)

    assert warning is not None
    assert "QBIT_PASSWORD" in warning


@pytest.mark.skipif(sys.platform == "win32", reason="needs a symbolic link")
@pytest.mark.parametrize("linked", [False, True], ids=["same-path", "link"])
def test_the_user_file_in_the_current_directory_is_named_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, linked: bool
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    # A name the working-directory rules keep, and one they cut.
    names = ("QBIT_API_KEY", "HTTP_PROXY")
    _settings_file(user_file, "http://file.invalid:1", names)
    if linked:
        (tmp_path / "link").symlink_to(tmp_path / "config")
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "link"))
    monkeypatch.chdir(user_file.parent)

    load_qbit_config()
    warning = take_ignored_connection_warning()

    assert warning is not None
    assert [warning.count(name) for name in names] == [1, 1]


def test_a_warning_with_nothing_to_say_does_not_silence_the_next_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    _settings_file(user_file, "http://file.invalid:1", ())
    load_qbit_config()
    assert take_ignored_connection_warning() is None

    _settings_file(user_file, "http://file.invalid:1", ("HTTP_PROXY",))
    load_qbit_config()

    assert take_ignored_connection_warning() is not None


@pytest.mark.parametrize("both", [False, True], ids=["project", "both"])
def test_each_file_for_another_instance_is_named_with_what_it_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, both: bool
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    project_file = Path.cwd() / ".env"
    _settings_file(project_file, "http://file.invalid:1", ("QBIT_API_KEY",))
    user_host = "http://other.invalid:1" if both else _SHELL_HOST
    _settings_file(user_file, user_host, ("HTTP_PROXY",))

    load_qbit_config()
    warning = take_ignored_connection_warning()

    assert warning is not None
    assert "QBIT_HOST, QBIT_API_KEY" in warning
    assert (f"HTTP_PROXY in {user_file}" in warning) is both
    assert "UNMISTAKABLE" not in warning
    assert _applied_settings() == (set() if both else {"HTTP_PROXY"})


@pytest.mark.skipif(
    sys.platform == "win32", reason="no control character in a Windows name"
)
def test_the_mcp_server_shows_a_directory_name_without_obeying_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from qbit_ops.mcp import server

    _shell_names_an_instance(tmp_path, monkeypatch, credentials=True)
    folder = tmp_path / "dep\x1b]0;title\x07\nqbit-ops: forged"
    _settings_file(
        folder / "qbit-ops" / ".env", "http://file.invalid:1", ("HTTP_PROXY",)
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(folder))
    monkeypatch.setattr(app_services, "_create_qbit_client", lambda _: object())
    monkeypatch.setattr(server, "_cached_client", None)
    monkeypatch.setattr(server, "_refused_login", None)

    server._client()
    said = capsys.readouterr().err

    assert "\x1b" not in said and "\x07" not in said
    assert said.count("\n") == 1
    assert "\\x1b" in said and "\\x0a" in said


@pytest.mark.parametrize("name", ["UNMISTAKABLE-half", "QBIT_PASSWORD"])
def test_a_nul_byte_error_quotes_only_a_name_qbit_ops_knows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=False
    )
    _write_lines(
        user_file,
        f"QBIT_HOST={_SHELL_HOST}\nQBIT_USER=u\n{name}=re\0st\n",
    )

    with pytest.raises(ConfigError) as error:
        load_qbit_config()

    assert ("QBIT_PASSWORD" in str(error.value)) is (name == "QBIT_PASSWORD")
    assert "UNMISTAKABLE" not in str(error.value)
    assert str(user_file) in str(error.value)


@pytest.mark.parametrize(
    "line", ["'UNMISTAKABLE=name'=1", "'UNMISTAKABLE\0name'=1"]
)
def test_a_variable_name_no_environment_takes_is_a_configuration_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    _write_lines(user_file, f"QBIT_HOST={_SHELL_HOST}\n{line}\n")

    with pytest.raises(ConfigError) as error:
        load_qbit_config()

    assert str(user_file) in str(error.value)
    assert "UNMISTAKABLE" not in str(error.value)


@pytest.mark.skipif(not Path("/dev/fd").is_dir(), reason="needs /dev/fd")
def test_a_pipe_keeps_its_first_judgement_over_later_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shell_names_an_instance(tmp_path, monkeypatch, credentials=False)
    reader, writer = os.pipe()
    os.write(
        writer,
        b"QBIT_HOST=http://file.invalid:1\nQBIT_USER=u\nQBIT_PASSWORD=p\n",
    )
    os.close(writer)
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, f"/dev/fd/{reader}")

    try:
        with pytest.raises(WithheldCredentialsError):
            load_qbit_config()
        unused_credential_variables()
        warning = take_ignored_connection_warning()
    finally:
        os.close(reader)

    assert warning is not None
    assert "QBIT_PASSWORD" in warning


@pytest.mark.parametrize(
    "name",
    ["QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE", "HTTPS_PROXY"],
)
def test_a_setting_of_a_file_does_not_outlive_the_file_that_set_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    monkeypatch.delenv("QBIT_HOST")
    connection = "QBIT_USER=u\nQBIT_PASSWORD=p\n"
    _write_lines(
        user_file, f"QBIT_HOST=http://a.invalid\n{connection}{name}=1\n"
    )
    load_qbit_config()
    assert os.environ[name] == "1"

    _write_lines(
        user_file, f"QBIT_HOST=http://b.invalid\n{connection}{name}=0\n"
    )
    load_qbit_config()
    assert os.environ[name] == "0"

    _write_lines(user_file, f"QBIT_HOST=http://c.invalid\n{connection}")
    load_qbit_config()
    assert name not in os.environ


_CHECK = "QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE"


@pytest.mark.parametrize("empty", [False, True], ids=["set", "empty"])
@pytest.mark.parametrize(
    ("exported", "written"),
    [
        ("HTTP_PROXY", "http_proxy"),
        ("no_proxy", "NO_PROXY"),
        (_CHECK, f"PYTHON_{_CHECK}"),
        (f"PYTHON_{_CHECK}", _CHECK),
    ],
)
def test_the_shell_wins_over_another_spelling_of_the_same_setting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exported: str,
    written: str,
    empty: bool,
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    monkeypatch.delenv("QBIT_HOST")
    monkeypatch.setenv(exported, "" if empty else "0")
    _write_lines(user_file, f"QBIT_HOST=http://a.invalid\n{written}=1\n")

    # Twice: what the first load put in the environment is not the shell's.
    for _ in range(2):
        network = load_qbit_config().network or {}

        assert "1" not in network.values()
        assert os.environ.get(written) != "1"
    ignored = {line.variable: line.reason for line in describe_ignored_lines()}
    assert ignored[_environment_name(written)].startswith("the shell sets it")


@pytest.mark.parametrize("named", [False, True], ids=["user", "explicit"])
def test_a_reference_is_never_resolved_from_an_earlier_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named: bool
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    for name in ("QBIT_HOST", "QBIT_PASSWORD"):
        monkeypatch.delenv(name)
    if named:
        user_file = tmp_path / "named.env"
        monkeypatch.setenv("QBIT_OPS_ENV_FILE", str(user_file))
    monkeypatch.setenv("SITE_WORD", "")
    monkeypatch.delenv("SITE_WORD")

    def _load(host: str, given: str) -> str:
        _write_lines(
            user_file,
            f"{given}QBIT_HOST=http://{host}.invalid\n"
            "QBIT_USER=u\nQBIT_PASSWORD=${SITE_WORD}\n",
        )
        return load_qbit_config().password

    assert _load("a", "SITE_WORD=first\n") == "first"
    assert _load("b", "SITE_WORD=second\n") == "second"
    assert _load("b", "SITE_WORD=second\n") == "second"
    with pytest.raises(ConfigError, match="QBIT_PASSWORD"):
        _load("c", "")


def test_a_value_that_quotes_itself_does_not_grow_at_each_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.delenv("NO_PROXY")
    _write_lines(user_file, "NO_PROXY=localhost,${NO_PROXY}\n")

    for _ in range(4):
        load_qbit_config()

    assert os.environ["NO_PROXY"] == "localhost,"


@pytest.mark.parametrize("override", [True, False])
def test_a_first_read_resolves_references_as_dotenv_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: bool
) -> None:
    monkeypatch.setenv("FROM_SHELL", "shell")
    monkeypatch.setenv("BOTH", "shell")
    monkeypatch.delenv("UNSET_NAME", raising=False)
    env_file = tmp_path / "file.env"
    _write_lines(
        env_file,
        "BOTH=file\nX=1\nX=${X},2\nBARE\n"
        "Y=${BOTH}:${FROM_SHELL}:${X}\n"
        "Z=${BARE:-d}${UNSET_NAME:-d}${UNSET_NAME}\n",
    )

    values, _ = config_module._read_env_file(env_file, override=override)

    assert values == DotEnv(env_file, override=override).dict()


@pytest.mark.parametrize("later", [None, "third"], ids=["gone", "changed"])
def test_a_load_during_a_try_brings_back_nothing_of_the_other_instance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, later: str | None
) -> None:
    name = "CURL_CA_BUNDLE"
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    monkeypatch.delenv("QBIT_HOST")
    connection = "QBIT_HOST=http://a.invalid\nQBIT_USER=u\nQBIT_PASSWORD=p\n"
    _write_lines(user_file, f"{connection}{name}=first\n")
    load_qbit_config()

    with without_settings_of_another_instance("http://b.invalid"):
        given = f"{name}={later}\n" if later else ""
        _write_lines(user_file, connection + given)
        load_qbit_config()
        assert name not in os.environ

    assert os.environ.get(name) == later
    _write_lines(user_file, connection)
    load_qbit_config()
    assert name not in os.environ


_A = "QBIT_HOST=http://a.invalid\nQBIT_USER=u\nQBIT_PASSWORD=p\n"
_B = "QBIT_HOST=http://b.invalid\nQBIT_USER=u\nQBIT_PASSWORD=p\n"


def _user_file_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=False
    )
    monkeypatch.delenv("QBIT_HOST")
    return user_file


# What a try may set or drop.
_TRY_NAMES = (
    "CURL_CA_BUNDLE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "no_proxy",
    "PYTHON_QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE",
    "QBIT_HOST",
    "REQUESTS_CA_BUNDLE",
)


def _settings_state() -> tuple[object, ...]:
    """What a try must give back: the environment and the load's records.
    Other variables by name alone, so a failure prints none of their values."""
    return (
        sorted(os.environ),
        {name: os.environ.get(name) for name in _TRY_NAMES},
        dict(config_module._from_files),
        config_module._files_host,
        config_module._ignored_from_project,
        config_module._left_out,
        config_module._key_note,
    )


@pytest.mark.parametrize(
    "name",
    [
        "NO_PROXY",
        "REQUESTS_CA_BUNDLE",
        "PYTHON_QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE",
    ],
)
@pytest.mark.parametrize(
    ("before", "after"),
    [(None, "1"), ("0", "1"), ("0", None)],
    ids=["added", "changed", "removed"],
)
def test_a_try_has_what_the_files_give_then_and_gives_the_rest_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    before: str | None,
    after: str | None,
) -> None:
    _start_from_unset(monkeypatch, name)
    user_file = _user_file_alone(tmp_path, monkeypatch)
    _write_lines(user_file, _A + (f"{name}={before}\n" if before else ""))
    load_qbit_config()
    in_use = _settings_state()
    _write_lines(user_file, _A + (f"{name}={after}\n" if after else ""))
    seen: list[str | None] = []

    with (
        pytest.raises(KeyError),
        settings_for_a_try("http://a.invalid"),
    ):
        seen.append(os.environ.get(name))
        raise KeyError

    assert seen == [after]
    assert _settings_state() == in_use


@pytest.mark.parametrize(
    ("tried", "seen"),
    [("http://b.invalid", "new"), ("http://a.invalid", "old")],
    ids=["the-one-the-file-names", "the-one-in-use"],
)
def test_a_try_of_a_file_edited_for_another_instance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tried: str,
    seen: str | None,
) -> None:
    _start_from_unset(monkeypatch, "NO_PROXY")
    user_file = _user_file_alone(tmp_path, monkeypatch)
    _write_lines(user_file, f"{_A}NO_PROXY=old\n")
    load_qbit_config()
    in_use = _settings_state()
    _write_lines(user_file, f"{_B}NO_PROXY=new\n")

    with settings_for_a_try(tried):
        assert os.environ.get("NO_PROXY") == seen

    assert _settings_state() == in_use


@pytest.mark.parametrize(
    ("instance", "project_env", "seen"),
    [
        ("a", None, "new"),
        ("b", None, "old"),
        ("a", _B, "new"),
        ("a", "QBIT_HOST=\n", "new"),
        (None, None, "old"),
        (None, _B, "old"),
    ],
    ids=[
        "the-file-still-names-it",
        "the-file-names-another",
        "a-folder-env-for-another",
        "a-folder-env-with-an-empty-host",
        "the-file-is-gone",
        "the-file-is-gone-beside-a-folder-env",
    ],
)
def test_a_try_under_an_exported_host_takes_the_file_of_that_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    instance: str | None,
    project_env: str | None,
    seen: str,
) -> None:
    _start_from_unset(monkeypatch, "NO_PROXY")
    user_file = _user_file_alone(tmp_path, monkeypatch)
    monkeypatch.setenv("QBIT_HOST", "http://a.invalid")
    _write_lines(user_file, f"{_A}NO_PROXY=old\n")
    if project_env is not None:
        _write_lines(Path.cwd() / ".env", project_env)
    load_qbit_config()
    in_use = _settings_state()
    if instance is None:
        user_file.unlink()
    else:
        edited = _A if instance == "a" else _B
        _write_lines(user_file, f"{edited}NO_PROXY=new\n")

    with settings_for_a_try("http://a.invalid"):
        assert os.environ.get("NO_PROXY") == seen

    assert _settings_state() == in_use


@pytest.mark.parametrize(
    "broken",
    [b"\xff", b"NO_PROXY=a\0b\n"],
    ids=["unreadable", "refused"],
)
def test_a_try_keeps_the_settings_when_the_file_cannot_be_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: bytes
) -> None:
    _start_from_unset(monkeypatch, "NO_PROXY")
    user_file = _user_file_alone(tmp_path, monkeypatch)
    _write_lines(user_file, f"{_A}NO_PROXY=old\n")
    load_qbit_config()
    in_use = _settings_state()
    user_file.write_bytes(broken)

    with settings_for_a_try("http://a.invalid"):
        assert os.environ.get("NO_PROXY") == "old"

    assert _settings_state() == in_use


def test_what_the_shell_set_wins_during_a_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start_from_unset(monkeypatch, "NO_PROXY")
    user_file = _user_file_alone(tmp_path, monkeypatch)
    _write_lines(user_file, f"{_A}NO_PROXY=old\n")
    load_qbit_config()
    # Set by hand after the load: it is the shell's from then on.
    monkeypatch.setenv("NO_PROXY", "shell")
    in_use = _settings_state()
    _write_lines(user_file, f"{_A}NO_PROXY=new\n")

    with settings_for_a_try("http://a.invalid"):
        assert os.environ.get("NO_PROXY") == "shell"

    assert _settings_state() == in_use


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes")
def test_a_try_does_not_read_a_pipe_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start_from_unset(monkeypatch, "NO_PROXY")
    _user_file_alone(tmp_path, monkeypatch)
    pipe = tmp_path / "pipe.env"
    os.mkfifo(pipe)
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(pipe))
    writer = threading.Thread(
        target=pipe.write_text, args=(f"{_A}NO_PROXY=piped\n",), daemon=True
    )
    writer.start()
    load_qbit_config()
    writer.join(timeout=10)
    seen: list[str | None] = []

    def _try() -> None:
        with settings_for_a_try("http://a.invalid"):
            seen.append(os.environ.get("NO_PROXY"))

    trying = threading.Thread(target=_try, daemon=True)
    trying.start()
    trying.join(timeout=10)
    waiting = trying.is_alive()
    if waiting:
        pipe.write_text("")  # lets the thread go: the failure stays here

    assert not waiting, "a second read of the pipe waits for a writer"
    assert seen == ["piped"]
    assert os.environ["NO_PROXY"] == "piped"


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX modes")
@pytest.mark.parametrize("broken", ["unreadable", "loop", "closed-folder"])
def test_a_try_keeps_the_settings_when_the_named_file_cannot_be_reached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    _start_from_unset(monkeypatch, "NO_PROXY")
    _user_file_alone(tmp_path, monkeypatch)
    folder = tmp_path / "named"
    folder.mkdir()
    named = folder / "a.env"
    _write_lines(named, f"{_A}NO_PROXY=old\n")
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(named))
    load_qbit_config()
    in_use = _settings_state()

    try:
        _break_env_file(named, broken)
        with settings_for_a_try("http://a.invalid"):
            assert os.environ.get("NO_PROXY") == "old"
    finally:
        folder.chmod(0o700)

    assert _settings_state() == in_use


@pytest.mark.usefixtures("windows_environment")
def test_a_try_gives_back_a_setting_of_any_spelling_under_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start_from_unset(monkeypatch, "NO_PROXY", "HTTPS_PROXY")
    user_file = _user_file_alone(tmp_path, monkeypatch)
    _write_lines(user_file, f"{_A}no_proxy=old\nHttps_Proxy=proxy\n")
    load_qbit_config()
    in_use = _settings_state()

    with settings_for_a_try("http://a.invalid"):
        assert os.environ.get("NO_PROXY") == "old"
    assert _settings_state() == in_use

    with settings_for_a_try("http://b.invalid"):
        assert os.environ.get("NO_PROXY") is None
    assert _settings_state() == in_use


@pytest.mark.usefixtures("windows_environment")
def test_a_reference_reads_no_file_setting_of_before_under_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start_from_unset(monkeypatch, "NO_PROXY")
    user_file = _user_file_alone(tmp_path, monkeypatch)
    _write_lines(user_file, f"{_A}no_proxy=old\n")
    load_qbit_config()
    _write_lines(
        user_file,
        "QBIT_HOST=http://a.invalid\nQBIT_USER=u\n"
        "QBIT_PASSWORD=p-${NO_PROXY}\n",
    )

    assert load_qbit_config().password == "p-"


@pytest.mark.usefixtures("windows_environment")
def test_a_name_spelled_anew_takes_its_new_value_under_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start_from_unset(monkeypatch, "NO_PROXY")
    user_file = _user_file_alone(tmp_path, monkeypatch)
    _write_lines(user_file, f"{_A}no_proxy=old\n")
    load_qbit_config()
    _write_lines(user_file, f"{_A}No_Proxy=new\n")
    load_qbit_config()

    assert os.environ.get("NO_PROXY") == "new"


@pytest.mark.usefixtures("windows_environment")
def test_the_first_spelling_of_a_name_wins_under_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start_from_unset(monkeypatch, "NO_PROXY")
    user_file = _user_file_alone(tmp_path, monkeypatch)
    _write_lines(user_file, f"{_A}no_proxy=first\nNO_PROXY=second\n")

    for _ in range(2):
        load_qbit_config()
        assert os.environ.get("NO_PROXY") == "first"


@pytest.mark.usefixtures("windows_environment")
def test_a_load_during_a_try_brings_back_no_spelling_under_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start_from_unset(monkeypatch, "NO_PROXY")
    user_file = _user_file_alone(tmp_path, monkeypatch)
    _write_lines(user_file, f"{_A}no_proxy=old\n")
    load_qbit_config()

    with without_settings_of_another_instance("http://b.invalid"):
        _write_lines(user_file, f"{_A}NO_PROXY=new\n")
        load_qbit_config()
        assert os.environ.get("NO_PROXY") is None

    assert os.environ.get("NO_PROXY") == "new"


@pytest.mark.usefixtures("windows_environment")
def test_no_file_chooses_the_file_in_lower_case_under_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start_from_unset(monkeypatch, APP_ENV_FILE_VARIABLE)
    user_file = _user_file_alone(tmp_path, monkeypatch)
    other = tmp_path / "other.env"
    _write_lines(other, _B)
    _write_lines(user_file, f"{_A}qbit_ops_env_file={other}\n")

    hosts = [load_qbit_config().host for _ in range(3)]

    assert hosts == ["http://a.invalid"] * 3


@pytest.mark.usefixtures("windows_environment")
def test_a_connection_name_in_lower_case_is_never_written_under_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_file = _user_file_alone(tmp_path, monkeypatch)
    _write_lines(
        user_file,
        "qbit_host=http://a.invalid\nQBIT_USER=u\nQBIT_PASSWORD=p\n",
    )

    for _ in range(2):
        with pytest.raises(MissingVariablesError):
            load_qbit_config()
        assert "QBIT_HOST" not in os.environ


@pytest.mark.skipif(sys.platform == "win32", reason="one name there")
def test_two_spellings_stay_two_variables_where_names_have_a_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start_from_unset(monkeypatch, "no_proxy", "NO_PROXY")
    user_file = _user_file_alone(tmp_path, monkeypatch)
    _write_lines(user_file, f"{_A}no_proxy=first\nNO_PROXY=second\n")

    for _ in range(2):
        load_qbit_config()
        assert os.environ.get("no_proxy") == "first"
        assert os.environ.get("NO_PROXY") == "second"


def test_one_thread_at_a_time_loads_the_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The TUI loads from its own thread and from its workers'."""
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    _write_lines(user_file, "CURL_CA_BUNDLE=file\n")
    load_qbit_config()
    others: list[threading.Thread] = []
    held: list[bool] = []

    class _Interrupted(dict[str, str]):
        def items(self):
            if not others:
                others.append(threading.Thread(target=load_qbit_config))
                others[0].start()
                others[0].join(timeout=0.5)
                held.append(others[0].is_alive())
            return super().items()

    monkeypatch.setattr(
        config_module, "_from_files", _Interrupted(config_module._from_files)
    )

    load_qbit_config()
    others[0].join(timeout=10)

    assert held == [True]


def test_what_the_shell_set_stays_when_the_files_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=True
    )
    monkeypatch.delenv("QBIT_HOST")
    monkeypatch.setenv("HTTPS_PROXY", "from-the-shell")
    connection = "QBIT_HOST=http://a.invalid\nQBIT_USER=u\nQBIT_PASSWORD=p\n"
    _write_lines(
        user_file, f"{connection}HTTPS_PROXY=file\nCURL_CA_BUNDLE=file\n"
    )
    load_qbit_config()
    # Set again by hand after the load: it is the shell's from then on.
    monkeypatch.setenv("CURL_CA_BUNDLE", "from-the-shell")

    _write_lines(user_file, connection)
    load_qbit_config()

    assert os.environ["HTTPS_PROXY"] == "from-the-shell"
    assert os.environ["CURL_CA_BUNDLE"] == "from-the-shell"


@pytest.mark.skipif(not Path("/dev/fd").is_dir(), reason="needs /dev/fd")
def test_a_setting_read_from_a_pipe_stands_after_the_pipe_is_drained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _shell_names_an_instance(tmp_path, monkeypatch, credentials=True)
    reader, writer = os.pipe()
    os.write(writer, b"HTTPS_PROXY=from-the-pipe\n")
    os.close(writer)
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, f"/dev/fd/{reader}")

    try:
        load_qbit_config()
        load_qbit_config()
    finally:
        os.close(reader)

    assert os.environ["HTTPS_PROXY"] == "from-the-pipe"


_ENTRIES_THAT_CONNECT = [
    ["status"],
    ["status", "--format", "json"],
    ["status", "--watch"],
    ["connection", "check"],
    ["torrents", "list"],
    ["torrents", "add", "magnet:?xt=urn:btih:" + "a" * 40],
    ["trackers", "status"],
    ["explain", "tracker", "--tracker", "t.invalid"],
    ["backup", "export"],
    ["tui"],
]


def _break_env_file(path: Path, broken: str) -> None:
    if broken == "loop":
        path.unlink()
        path.symlink_to(path.name)
        return
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root reads every file")
    (path.parent if broken == "closed-folder" else path).chmod(0o000)


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX modes")
@pytest.mark.parametrize("broken", ["unreadable", "loop", "closed-folder"])
@pytest.mark.parametrize("arguments", _ENTRIES_THAT_CONNECT, ids=" ".join)
def test_every_entry_reports_a_file_it_cannot_read_the_same_way(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    broken: str,
) -> None:
    from qbit_ops.tui.canvas import app as canvas_app

    # A form that opens over a broken file would hang the test.
    monkeypatch.setattr(canvas_app, "run_canvas", lambda **_: None)
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=False
    )
    monkeypatch.delenv("QBIT_HOST")
    _write_env_file(user_file)
    _break_env_file(user_file, broken)

    try:
        result = CliRunner().invoke(app, arguments)
    finally:
        user_file.parent.chmod(0o700)

    assert result.exit_code == 4, result.output
    assert "Configuration error" in result.stderr
    assert result.stderr.count(str(user_file)) == 1
    # The file is what is wrong, not a variable nobody set.
    assert "QBIT_PASSWORD" not in result.stderr


def test_a_configuration_that_breaks_during_a_watch_exits_as_at_its_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qbit_ops.cli import error_boundary

    loads = iter([QbitConfig("http://127.0.0.1:1", "u", "p")])

    def load() -> QbitConfig:
        for config in loads:
            return config
        raise ConfigError("the file is gone")

    monkeypatch.setattr(error_boundary, "load_qbit_config", load)

    result = CliRunner().invoke(app, ["status", "--watch"])

    assert result.exit_code == 4, result.output
    assert "Configuration error: the file is gone" in result.stderr


@pytest.mark.parametrize(
    ("body", "named"),
    [(b"\xff", True), (b"QBIT_HOST=http://a.invalid\nQBIT_USER=u\n", False)],
    ids=["not-text", "incomplete"],
)
def test_doctor_remediates_a_broken_file_with_what_is_wrong_in_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: bytes, named: bool
) -> None:
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=False
    )
    monkeypatch.delenv("QBIT_HOST")
    user_file.parent.mkdir(parents=True)
    user_file.write_bytes(body)

    result = CliRunner().invoke(app, ["doctor", "--format", "json"])
    report = json.loads(result.stdout)
    remediation = next(
        check["remediation"]
        for check in report["checks"]
        if check["code"] == "CFG001"
    )

    assert (str(user_file) in remediation) is named
    assert ("qbit-ops init" in remediation) is not named


def _write_env_file(path: Path) -> None:
    """Write a complete qbit-ops env file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "QBIT_HOST=http://localhost:8080",
                "QBIT_USER=admin",
                "QBIT_PASSWORD=change-me",
                "",
            ]
        ),
        encoding="utf-8",
    )


# --- the settings lines that are not read ---------------------------------

_MAIN = (
    "QBIT_INSTANCES=main,box\n"
    "QBIT_MAIN_HOST=http://main.invalid:1\n"
    "QBIT_MAIN_API_KEY=UNMISTAKABLE-main\n"
    "QBIT_BOX_HOST=http://box.invalid:2\n"
    "QBIT_BOX_API_KEY=UNMISTAKABLE-box\n"
)
_ONE = (
    "QBIT_HOST=http://one.invalid:1\n"
    "QBIT_USER=someone\n"
    "QBIT_PASSWORD=UNMISTAKABLE-one\n"
)


def _two_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user: str, folder: str
) -> tuple[Path, Path]:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    cwd = tmp_path / "cwd"
    cwd.mkdir(exist_ok=True)
    monkeypatch.chdir(cwd)
    user_file = get_user_env_file()
    user_file.parent.mkdir(parents=True, exist_ok=True)
    user_file.write_text(user, encoding="utf-8")
    (cwd / ".env").write_text(folder, encoding="utf-8")
    return user_file, cwd / ".env"


@pytest.mark.parametrize(
    ("user", "folder", "shell", "expected"),
    [
        pytest.param(_ONE, "", {}, set(), id="all read"),
        pytest.param(_MAIN, "", {}, set(), id="another listed instance"),
        pytest.param(
            _MAIN,
            "QBIT_HOST=http://folder.invalid:3\n",
            {},
            {
                (
                    "QBIT_HOST",
                    "folder",
                    "the instance read, main, reads QBIT_MAIN_HOST",
                )
            },
            id="folder file under a named default",
        ),
        pytest.param(
            _ONE + "QBIT_DEFAULT_HOST=http://orphan.invalid:4\n"
            "QBIT_GHOST_API_KEY=UNMISTAKABLE-ghost\n",
            "",
            {},
            {
                (name, "user", "the instance read, default, reads QBIT_HOST")
                for name in ("QBIT_DEFAULT_HOST", "QBIT_GHOST_API_KEY")
            },
            id="instance nobody lists",
        ),
        pytest.param(
            _ONE,
            "QBIT_INSTANCES=default,x\n"
            "QBIT_PASSWORD_COMMAND=UNMISTAKABLE-run\n"
            "QBIT_OPS_ENV_FILE=/nowhere\n",
            {},
            {
                (
                    "QBIT_INSTANCES",
                    "folder",
                    "the .env of the current directory cannot set it",
                ),
                (
                    "QBIT_PASSWORD_COMMAND",
                    "folder",
                    "no command is run from the .env of the current directory",
                ),
                (
                    "QBIT_OPS_ENV_FILE",
                    "folder",
                    "no file may choose which file is read",
                ),
            },
            id="what a folder file cannot set",
        ),
        pytest.param(
            _ONE,
            "QBIT_HOST=http://folder.invalid:3\n",
            {},
            {
                (name, "user", "the connection is read from {folder}")
                for name in ("QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD")
            },
            id="folder file claims the connection",
        ),
        pytest.param(
            _ONE,
            "",
            {"QBIT_HOST": "http://shell.invalid:5"},
            {
                (
                    "QBIT_HOST",
                    "user",
                    "the shell sets it, and what the shell sets wins over a "
                    "file",
                ),
                *(
                    (
                        name,
                        "user",
                        "the file's QBIT_HOST does not name the exported "
                        "instance",
                    )
                    for name in ("QBIT_USER", "QBIT_PASSWORD")
                ),
            },
            id="shell names another host",
        ),
        pytest.param(
            "QBIT_HOST=http://one.invalid:1\n"
            "QBIT_API_KEY=UNMISTAKABLE-key\n",
            "",
            {"QBIT_USER": "someone"},
            {
                (
                    "QBIT_API_KEY",
                    "user",
                    "the shell provides a login, which wins over a key",
                )
            },
            id="half a login in the shell",
        ),
        pytest.param(
            _ONE + 'QBIT_API_KEY="UNMISTAKABLE-open\n',
            "",
            {},
            {("QBIT_API_KEY", "user", "its line cannot be read")},
            id="unread line",
        ),
        pytest.param(
            _ONE + 'HTTP_PROXY "UNMISTAKABLE-proxy"\n'
            'export https_proxy "UNMISTAKABLE-proxy"\n'
            'REQUESTS_CA_BUNDLE "x"\n'
            'NETRC "x"\n'
            "UNMISTAKABLE_HALF of a secret\n",
            "",
            {},
            {
                (name, "user", "its line cannot be read")
                for name in (
                    "HTTP_PROXY",
                    "https_proxy",
                    "REQUESTS_CA_BUNDLE",
                    "NETRC",
                )
            },
            id="unread proxy and certificate lines",
        ),
        pytest.param(
            _ONE + "QBIT_API_KEY=UNMISTAKABLE-key\n"
            "QBIT_PASSWORD_COMMAND=UNMISTAKABLE-run\n",
            "",
            {},
            {
                (name, "user", "QBIT_API_KEY is used instead")
                for name in (
                    "QBIT_USER",
                    "QBIT_PASSWORD",
                    "QBIT_PASSWORD_COMMAND",
                )
            },
            id="credentials beside a key",
        ),
        pytest.param(
            _ONE + "QBIT_PASSWORD_COMMAND=UNMISTAKABLE-run\n",
            "",
            {},
            {
                (
                    "QBIT_PASSWORD",
                    "user",
                    "QBIT_PASSWORD_COMMAND is used instead",
                )
            },
            id="password beside a command",
        ),
        pytest.param(
            _ONE + "QBIT_PASSWORD_COMMAND=UNMISTAKABLE-run\n",
            "",
            {"QBIT_PASSWORD": "UNMISTAKABLE-shell"},
            {
                (
                    "QBIT_PASSWORD",
                    "user",
                    "the shell sets it, and what the shell sets wins over a "
                    "file",
                ),
                (
                    "QBIT_PASSWORD_COMMAND",
                    "user",
                    "QBIT_PASSWORD is used instead",
                ),
            },
            id="command beside the shell's password",
        ),
        pytest.param(
            _MAIN + "QBIT_MAIN_USER=someone\n"
            "QBIT_MAIN_PASSWORD=UNMISTAKABLE-pass\n",
            "",
            {},
            {
                (name, "user", "QBIT_MAIN_API_KEY is used instead")
                for name in ("QBIT_MAIN_USER", "QBIT_MAIN_PASSWORD")
            },
            id="a named instance with a key",
        ),
    ],
)
def test_connection_list_says_each_settings_line_it_ignores(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    user: str,
    folder: str,
    shell: dict[str, str],
    expected: set[tuple[str, str, str]],
) -> None:
    for name, value in shell.items():
        monkeypatch.setenv(name, value)
    user_file, folder_file = _two_files(tmp_path, monkeypatch, user, folder)

    result = CliRunner().invoke(app, ["connection", "list", "--format", "json"])

    assert result.exit_code == 0, result.output
    assert "UNMISTAKABLE" not in result.stdout + result.stderr
    where = {str(user_file): "user", str(folder_file): "folder"}
    assert {
        (line["variable"], where[line["file"]], line["reason"])
        for line in json.loads(result.stdout)["ignored_lines"]
    } == {
        (name, place, reason.format(folder=folder_file))
        for name, place, reason in expected
    }


def test_connection_list_shows_the_ignored_lines_in_a_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "300")
    _two_files(tmp_path, monkeypatch, _ONE + "QBIT_GHOST_HOST=x\n", "")

    result = CliRunner().invoke(app, ["connection", "list"])

    assert result.exit_code == 0, result.output
    assert "QBIT_GHOST_HOST" in result.stdout
    assert "UNMISTAKABLE" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("user", "folder", "named"),
    [
        # What the files put in the environment on the way is not the shell's.
        (_ONE + "QBIT_GHOST_HOST=x\n", "", ["QBIT_GHOST_HOST"]),
        (_ONE, "", []),
        # Named as written, not as the instance read would call it.
        (_MAIN, "QBIT_HOST=http://folder.invalid:3\n", ["QBIT_HOST"]),
    ],
)
def test_doctor_says_each_settings_line_it_ignores(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    user: str,
    folder: str,
    named: list[str],
) -> None:
    _two_files(tmp_path, monkeypatch, user, folder)
    monkeypatch.setattr(
        app_services,
        "_create_qbit_client",
        lambda *_, **__: FakeQbitClient(),
    )

    result = CliRunner().invoke(app, ["doctor", "--format", "json"])

    assert "UNMISTAKABLE" not in result.stdout + result.stderr
    checks = json.loads(result.stdout)["checks"]
    told = [check for check in checks if check["code"] == "CFG005"]
    if not named:
        assert told == []
        return
    (check,) = told
    assert check["status"] == "pass"
    assert check["message"].count(" in ") == len(named)
    for name in named:
        assert f"{name} in " in check["message"]
    sections = [each["section"] for each in checks]
    at = checks.index(check)
    assert set(sections[: at + 1]) == {"configuration"}
    assert "configuration" not in sections[at + 1 :]


# --- a settings file that cannot even be looked at -------------------------


def _out_of_reach(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reach: str
) -> Path:
    """Leave the trusted env file where even `stat` fails; return the folder
    to open again."""
    user_file = _shell_names_an_instance(
        tmp_path, monkeypatch, credentials=False
    )
    monkeypatch.delenv("QBIT_HOST")
    if reach == "name-too-long":
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(tmp_path / ("n" * 300)))
        return tmp_path
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root enters every folder")
    target = user_file
    if reach == "named-in-closed-folder":
        target = tmp_path / "closed" / "named.env"
        monkeypatch.setenv(APP_ENV_FILE_VARIABLE, str(target))
    _write_env_file(target)
    target.parent.chmod(0o000)
    return target.parent


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX modes")
@pytest.mark.parametrize(
    "reach", ["closed-folder", "named-in-closed-folder", "name-too-long"]
)
@pytest.mark.parametrize(
    ("arguments", "code"),
    [
        (["doctor"], 2),
        (["doctor", "--format", "json"], 2),
        (["connection", "list"], 4),
        (["connection", "list", "--format", "json"], 4),
        (["status", "--instance", "box"], 4),
        (["status", "--instance", "all"], 4),
    ],
    ids=lambda value: " ".join(value) if isinstance(value, list) else "",
)
def test_a_file_out_of_reach_is_a_configuration_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    arguments: list[str],
    code: int,
    reach: str,
) -> None:
    folder = _out_of_reach(tmp_path, monkeypatch, reach)

    try:
        result = CliRunner().invoke(app, arguments)
    finally:
        folder.chmod(0o700)

    # 4 and not 70 or a trace; `doctor` reports it as its failed check.
    assert result.exit_code == code, result.output
    if arguments[0] == "doctor":
        assert "CFG001" in result.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="guesses any home")
@pytest.mark.parametrize(
    "arguments",
    [
        *_ENTRIES_THAT_CONNECT,
        ["status", "--instance", "box"],
        ["status", "--instance", "all"],
        ["connection", "list"],
        ["init"],
        ["init", "--instance", "box"],
        ["doctor"],
    ],
    ids=" ".join,
)
def test_a_named_file_in_the_home_of_nobody_is_a_configuration_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, arguments: list[str]
) -> None:
    from qbit_ops.tui.canvas import app as canvas_app

    monkeypatch.setattr(canvas_app, "run_canvas", lambda **_: None)
    _shell_names_an_instance(tmp_path, monkeypatch, credentials=False)
    monkeypatch.delenv("QBIT_HOST")
    monkeypatch.setenv(APP_ENV_FILE_VARIABLE, "~qbit-ops-nobody/named.env")

    result = CliRunner().invoke(app, arguments)

    if arguments == ["doctor"]:
        assert result.exit_code == 2, result.output
        assert "CFG001" in result.stdout
    else:
        assert result.exit_code == 4, result.output

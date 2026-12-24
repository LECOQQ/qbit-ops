"""Test the root `doctor` command at the CLI level.

Covers what `tests/test_doctor.py` cannot: exit codes, output-format
wiring, the machine-readable silence contract, secret redaction across
every rendered format and stderr, transient progress behavior, bounded
API calls via a real Typer invocation, and that `doctor` fully replaces
the removed `config doctor` command.
"""

import csv
import io
import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

import qbit_ops.cli.rendering as m
from qbit_core.config import CONNECTION_VARIABLES
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import DoctorExitCode
from qbit_ops.config import APP_ENV_FILE_VARIABLE, get_user_env_file
from tests.support import (
    FakeQbitClient,
    make_config,
    make_interactive,
    make_torrent,
)

ANSI_ESCAPE_PATTERN = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")

CLEAN_CONFIG = make_config(host="http://localhost:8080")
EMBEDDED_CREDENTIALS_CONFIG = make_config(
    host="http://admin:secret-password@localhost:8080",
    password="secret-password",
)


def _healthy_client() -> FakeQbitClient:
    return FakeQbitClient(
        torrents=[make_torrent(state="uploading")],
        qbittorrent_version="5.0.1",
        api_version="2.9.3",
    )


# --- Command surface / migration --------------------------------------------


def test_doctor_is_a_root_command(runner: CliRunner) -> None:
    result = runner.invoke(app, ["doctor", "--help"])

    assert result.exit_code == DoctorExitCode.PASS
    assert "--format" in result.stdout


def test_config_doctor_no_longer_exists(runner: CliRunner) -> None:
    result = runner.invoke(app, ["config", "doctor"])

    assert result.exit_code != DoctorExitCode.PASS
    assert "no such command" in (result.stdout + result.stderr).lower()


def test_root_help_lists_doctor_and_not_config(runner: CliRunner) -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == DoctorExitCode.PASS
    assert "doctor" in result.stdout
    assert " config " not in result.stdout


# --- Exit codes ---------------------------------------------------------


def test_all_pass_exits_zero(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=_healthy_client(), config=CLEAN_CONFIG)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == DoctorExitCode.PASS


def test_warning_only_exits_one(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(
        client=_healthy_client(), config=EMBEDDED_CREDENTIALS_CONFIG
    )

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == DoctorExitCode.WARNING


def test_local_configuration_failure_exits_two(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    from qbit_ops.config import ConfigError

    configure_qbit_backend(config_error=ConfigError("Missing QBIT_HOST"))

    result = runner.invoke(app, ["doctor", "--format", "json"])

    assert result.exit_code == DoctorExitCode.FAILURE
    payload = json.loads(result.stdout)
    assert payload["overall_status"] == "fail"
    assert payload["checks"][0]["code"] == "CFG001"
    assert payload["checks"][0]["status"] == "fail"


# One word longer than a column of the doctor table, short enough for the
# 260 characters of a Windows path.
_LONG_FOLDER = "a-long-folder-name-" * 5
_MESSAGE_COLUMN = 3
_REMEDIATION_COLUMN = 4


def _write_env_file_in_a_long_folder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / _LONG_FOLDER))
    monkeypatch.delenv(APP_ENV_FILE_VARIABLE, raising=False)
    for variable in CONNECTION_VARIABLES:
        monkeypatch.delenv(variable, raising=False)
    env_file = get_user_env_file()
    env_file.parent.mkdir(parents=True)
    env_file.write_text(
        'QBIT_HOST="http://file.example:8080"\n'
        'QBIT_USER="file-user"\n'
        'QBIT_PASSWORD="UNMISTAKABLE-file-pw"\n',
        encoding="utf-8",
    )


def _cfg001_cell(table: str, column: int) -> str:
    """A cell of the CFG001 row, its folded lines joined, without spaces."""
    cells: list[str] = []
    in_row = False
    for line in ANSI_ESCAPE_PATTERN.sub("", table).splitlines():
        columns = line.split("│")
        if len(columns) < 6:
            in_row = False
            continue
        if columns[1].strip():
            in_row = columns[1].strip() == "CFG001"
        if in_row:
            cells.append(columns[column])
    return "".join("".join(cells).split())


@pytest.mark.parametrize("width", [80, 200])
def test_the_table_says_why_the_credentials_of_a_file_are_left_out(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    width: int,
) -> None:
    monkeypatch.setattr(m.console, "width", width)
    _write_env_file_in_a_long_folder(monkeypatch, tmp_path)
    monkeypatch.setenv("QBIT_HOST", "http://shell.example:8080")

    report = json.loads(
        runner.invoke(app, ["doctor", "--format", "json"]).stdout
    )
    table = runner.invoke(app, ["doctor"]).stdout

    check = report["checks"][0]
    assert check["remediation"] == check["detail"]
    assert _LONG_FOLDER in check["remediation"]
    shown = _cfg001_cell(table, _REMEDIATION_COLUMN)
    assert shown == "".join(check["remediation"].split())
    for value in ("file.example", "shell.example", "UNMISTAKABLE"):
        assert value not in table


@pytest.mark.parametrize("width", [80, 200])
def test_the_table_shows_the_loaded_file_whole(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    width: int,
) -> None:
    monkeypatch.setattr(m.console, "width", width)
    _write_env_file_in_a_long_folder(monkeypatch, tmp_path)
    configure_qbit_backend(client=_healthy_client())

    report = json.loads(
        runner.invoke(app, ["doctor", "--format", "json"]).stdout
    )
    table = runner.invoke(app, ["doctor"]).stdout

    message = report["checks"][0]["message"]
    assert _LONG_FOLDER in message
    shown = _cfg001_cell(table, _MESSAGE_COLUMN)
    assert shown == "".join(message.split())


def test_unreachable_qbittorrent_exits_two(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    """An unreachable qBittorrent instance fails CONN001 and exits 2, without
    qbit- ops crashing.
    """
    configure_qbit_backend(
        config=CLEAN_CONFIG, client_error=RuntimeError("connection refused")
    )

    result = runner.invoke(app, ["doctor", "--format", "json"])

    assert result.exit_code == DoctorExitCode.FAILURE
    payload = json.loads(result.stdout)
    checks = {c["code"]: c for c in payload["checks"]}
    assert checks["CONN001"]["status"] == "fail"
    assert checks["CONN002"]["status"] == "skipped"


def test_authentication_failure_exits_two(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    """A rejected login fails CONN002 specifically, while CONN001 (reachability)
    still passes.
    """
    from qbit_core.errors import QbitAuthenticationError

    configure_qbit_backend(
        config=CLEAN_CONFIG,
        client_error=QbitAuthenticationError("bad credentials"),
    )

    result = runner.invoke(app, ["doctor", "--format", "json"])

    assert result.exit_code == DoctorExitCode.FAILURE
    payload = json.loads(result.stdout)
    checks = {c["code"]: c for c in payload["checks"]}
    assert checks["CONN001"]["status"] == "pass"
    assert checks["CONN002"]["status"] == "fail"


def test_unsupported_version_warns(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(state="uploading")],
        qbittorrent_version="3.3.16",
    )
    configure_qbit_backend(client=client, config=CLEAN_CONFIG)

    result = runner.invoke(app, ["doctor", "--format", "json"])

    assert result.exit_code == DoctorExitCode.WARNING
    payload = json.loads(result.stdout)
    checks = {c["code"]: c for c in payload["checks"]}
    assert checks["COMPAT002"]["status"] == "warning"


def test_unknown_torrent_state_warns(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(state="uploading"),
            make_torrent(hash="b" * 40, state="somethingBrandNew"),
        ]
    )
    configure_qbit_backend(client=client, config=CLEAN_CONFIG)

    result = runner.invoke(app, ["doctor", "--format", "json"])

    assert result.exit_code == DoctorExitCode.WARNING
    payload = json.loads(result.stdout)
    checks = {c["code"]: c for c in payload["checks"]}
    assert checks["RUNTIME003"]["status"] == "warning"


# --- Output formats ----------------------------------------------------


def test_table_format_shows_overall_status_and_sections(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=_healthy_client(), config=CLEAN_CONFIG)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == DoctorExitCode.PASS
    assert "pass" in result.stdout
    assert "Configuration" in result.stdout
    assert "Connectivity" in result.stdout
    assert "Compatibility" in result.stdout
    assert "Runtime" in result.stdout


def test_json_is_valid_and_ansi_free(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=_healthy_client(), config=CLEAN_CONFIG)

    result = runner.invoke(app, ["doctor", "--format", "json"])

    assert result.exit_code == DoctorExitCode.PASS
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "1"
    assert payload["overall_status"] == "pass"
    assert ANSI_ESCAPE_PATTERN.search(result.stdout) is None


def test_jsonl_is_one_document_per_invocation(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    """Matches the shared jsonl contract used by every other command (doctor
    deliberately does not do one-line-per-check).
    """
    configure_qbit_backend(client=_healthy_client(), config=CLEAN_CONFIG)

    result = runner.invoke(app, ["doctor", "--format", "jsonl"])

    assert result.exit_code == DoctorExitCode.PASS
    lines = result.stdout.splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["overall_status"] == "pass"
    assert ANSI_ESCAPE_PATTERN.search(result.stdout) is None


def test_csv_has_the_documented_columns(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=_healthy_client(), config=CLEAN_CONFIG)

    result = runner.invoke(app, ["doctor", "--format", "csv"])

    assert result.exit_code == DoctorExitCode.PASS
    rows = list(csv.reader(io.StringIO(result.stdout)))
    assert rows[0] == [
        "section",
        "code",
        "status",
        "message",
        "detail",
        "remediation",
    ]
    assert len(rows) == 16  # header + 15 checks
    assert ANSI_ESCAPE_PATTERN.search(result.stdout) is None


# --- Machine-readable silence & stderr -------------------------------------


@pytest.mark.parametrize("output_format", ["json", "jsonl", "csv"])
def test_machine_readable_success_is_silent_on_stderr(
    runner: CliRunner,
    configure_qbit_backend,
    output_format: str,
) -> None:
    configure_qbit_backend(client=_healthy_client(), config=CLEAN_CONFIG)

    result = runner.invoke(app, ["doctor", "--format", output_format])

    assert result.exit_code == DoctorExitCode.PASS
    assert result.stderr == ""


@pytest.mark.parametrize("output_format", ["table", "json", "jsonl", "csv"])
def test_doctor_failure_is_silent_on_stderr(
    runner: CliRunner,
    configure_qbit_backend,
    output_format: str,
) -> None:
    """doctor never writes to stderr, even when the report itself describes a
    failure: the failure is the payload, not a CLI error.
    """
    from qbit_ops.config import ConfigError

    configure_qbit_backend(config_error=ConfigError("Missing QBIT_HOST"))

    result = runner.invoke(app, ["doctor", "--format", output_format])

    assert result.exit_code == DoctorExitCode.FAILURE
    assert result.stderr == ""


# --- Secret redaction ----------------------------------------------------


@pytest.mark.parametrize("output_format", ["table", "json", "jsonl", "csv"])
def test_no_secret_leak_in_any_format(
    runner: CliRunner,
    configure_qbit_backend,
    output_format: str,
) -> None:
    """The configured password never reaches any rendered format, even when it
    is embedded in QBIT_HOST and echoed back inside a connection error
    message.
    """
    configure_qbit_backend(
        config=EMBEDDED_CREDENTIALS_CONFIG,
        client_error=RuntimeError(
            "Unable to connect to qBittorrent at "
            "http://admin:secret-password@localhost:8080."
        ),
    )

    result = runner.invoke(app, ["doctor", "--format", output_format])

    assert "secret-password" not in result.stdout
    assert "secret-password" not in result.stderr


def test_no_secret_leak_on_unhandled_exception_message(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    """An exception message that itself contains the password is redacted, not
    just the pre-built connection-error message.
    """

    class _LeakyClient(FakeQbitClient):
        def app_version(self) -> str:
            raise RuntimeError(
                "auth header rejected: Basic YWRtaW46c2VjcmV0LXBhc3N3b3Jk "
                "for user secret-password"
            )

    configure_qbit_backend(
        client=_LeakyClient(qbittorrent_version="5.0.1"),
        config=EMBEDDED_CREDENTIALS_CONFIG,
    )

    result = runner.invoke(app, ["doctor", "--format", "json"])

    assert "secret-password" not in result.stdout


# --- Progress ------------------------------------------------------------


def test_spinner_used_in_interactive_table_mode(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_interactive(monkeypatch)
    calls: list[tuple[str, bool]] = []
    real_transient_spinner = m.transient_spinner

    def _spying_transient_spinner(message: str, *, enabled: bool):
        calls.append((message, enabled))
        return real_transient_spinner(message, enabled=enabled)

    monkeypatch.setattr(m, "transient_spinner", _spying_transient_spinner)
    configure_qbit_backend(client=_healthy_client(), config=CLEAN_CONFIG)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == DoctorExitCode.PASS
    assert calls == [("Running diagnostics...", True)]


@pytest.mark.parametrize("output_format", ["json", "jsonl", "csv"])
def test_spinner_disabled_for_machine_readable_formats(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    output_format: str,
) -> None:
    make_interactive(monkeypatch)
    calls: list[tuple[str, bool]] = []
    real_transient_spinner = m.transient_spinner

    def _spying_transient_spinner(message: str, *, enabled: bool):
        calls.append((message, enabled))
        return real_transient_spinner(message, enabled=enabled)

    monkeypatch.setattr(m, "transient_spinner", _spying_transient_spinner)
    configure_qbit_backend(client=_healthy_client(), config=CLEAN_CONFIG)

    runner.invoke(app, ["doctor", "--format", output_format])

    assert calls == [("Running diagnostics...", False)]


def test_spinner_disabled_when_not_interactive(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-interactive stderr disables progress for table output too, without
    needing --quiet (CliRunner's stderr is never a TTY, so this does not need
    `make_interactive`).
    """
    calls: list[tuple[str, bool]] = []
    real_transient_spinner = m.transient_spinner

    def _spying_transient_spinner(message: str, *, enabled: bool):
        calls.append((message, enabled))
        return real_transient_spinner(message, enabled=enabled)

    monkeypatch.setattr(m, "transient_spinner", _spying_transient_spinner)
    configure_qbit_backend(client=_healthy_client(), config=CLEAN_CONFIG)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == DoctorExitCode.PASS
    assert calls == [("Running diagnostics...", False)]


# --- Bounded API calls / client creation -----------------------------------


def test_creates_client_exactly_once(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    calls = configure_qbit_backend(
        client=_healthy_client(), config=CLEAN_CONFIG
    )

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == DoctorExitCode.PASS
    assert calls == [{"config": CLEAN_CONFIG}]


def test_bounded_api_calls_via_cli(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    """At most one call each to app_version, app_web_api_version, transfer_info,
    and torrents_info -- never a per-torrent call.
    """
    client = FakeQbitClient(
        torrents=[make_torrent(state="uploading") for _ in range(10)],
    )
    configure_qbit_backend(client=client, config=CLEAN_CONFIG)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == DoctorExitCode.PASS
    assert client.app_version_calls == 1
    assert client.app_web_api_version_calls == 1
    assert client.transfer_info_calls == 1
    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == 0

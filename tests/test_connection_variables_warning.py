"""The notice shown when a working-directory `.env` is not read for the
connection: stderr only, names and never values, once per process."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qbit_ops.cli import completion_live
from qbit_ops.cli.app import app
from qbit_ops.config import ConfigError, _forget_project_env_history

SECRET_HOST = "http://host-in-the-project-file.invalid:1"
SECRET_PASSWORD = "password-in-the-project-file"
NOTICE_MARK = "⚠"


@pytest.fixture(autouse=True)
def _project_env_with_exported_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shell exports a user; the working directory holds a host and a
    password. No real file or instance is reachable from here."""
    _forget_project_env_history()
    for name in ("QBIT_HOST", "QBIT_PASSWORD", "QBIT_OPS_ENV_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("QBIT_USER", "exported-user")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text(
        f"QBIT_HOST={SECRET_HOST}\nQBIT_PASSWORD={SECRET_PASSWORD}\n"
    )
    monkeypatch.chdir(project)


def test_an_ignored_connection_variable_is_named_on_stderr(
    runner: CliRunner,
) -> None:
    result = runner.invoke(app, ["version", "--format", "json"])

    assert result.exit_code == 0
    assert result.stderr.count(NOTICE_MARK) == 1
    # The advice that follows cites the three names whatever the file
    # carried: only the part before it says which ones were ignored.
    named = result.stderr.split(" in the .env")[0]
    assert "QBIT_HOST" in named
    assert "QBIT_PASSWORD" in named
    assert "QBIT_USER" not in named
    # the two ways out
    assert "QBIT_USER" in result.stderr
    assert "QBIT_OPS_ENV_FILE" in result.stderr
    # names only
    assert SECRET_HOST not in result.stderr + result.stdout
    assert SECRET_PASSWORD not in result.stderr + result.stdout
    assert "exported-user" not in result.stderr + result.stdout


def test_the_mcp_server_says_the_ignored_variables_on_stderr_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The notice as the server prints it, from a real working-directory
    `.env`, not a stand-in: the protocol runs on stdout."""
    pytest.importorskip("mcp")
    import qbit_ops.mcp.server as server

    monkeypatch.setattr(server, "_cached_client", None)

    with pytest.raises(ConfigError):  # the host in the file was not read
        server._client()

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("qbit-ops: ")
    named = captured.err.split(" in the .env")[0]
    assert "QBIT_HOST" in named
    assert "QBIT_PASSWORD" in named
    assert SECRET_HOST not in captured.err
    assert SECRET_PASSWORD not in captured.err


def test_the_notice_does_not_touch_stdout(runner: CliRunner) -> None:
    result = runner.invoke(app, ["version", "--format", "json"])

    assert NOTICE_MARK not in result.stdout
    assert set(json.loads(result.stdout)) == {
        "qbit_ops",
        "python",
        "qbittorrent",
        "web_api",
    }


def test_the_notice_comes_once_per_process(runner: CliRunner) -> None:
    first = runner.invoke(app, ["version", "--format", "json"])
    second = runner.invoke(app, ["version", "--format", "json"])

    assert first.stderr.count(NOTICE_MARK) == 1
    assert second.stderr.count(NOTICE_MARK) == 0


def test_there_is_no_notice_without_an_ignored_variable(
    runner: CliRunner, tmp_path: Path
) -> None:
    (tmp_path / "project" / ".env").write_text("QBIT_OPS_SMALL_CAPS_TITLES=1\n")

    result = runner.invoke(app, ["version", "--format", "json"])

    assert NOTICE_MARK not in result.stderr


def test_an_empty_ignored_variable_is_still_named(
    runner: CliRunner, tmp_path: Path
) -> None:
    """`QBIT_PASSWORD=` is a variable the file carries and that was not
    read, as much as one with a value."""
    (tmp_path / "project" / ".env").write_text("QBIT_PASSWORD=\n")

    result = runner.invoke(app, ["version", "--format", "json"])

    assert result.stderr.count(NOTICE_MARK) == 1
    # The advice that follows always cites the three names: only the
    # part before it says which variable the file carried.
    assert "QBIT_PASSWORD" in result.stderr.split(" in the .env")[0]


def test_a_line_without_a_value_carries_no_variable(
    runner: CliRunner, tmp_path: Path
) -> None:
    (tmp_path / "project" / ".env").write_text("QBIT_PASSWORD\n")

    result = runner.invoke(app, ["version", "--format", "json"])

    assert NOTICE_MARK not in result.stderr


def test_shell_completion_stays_silent(
    capsys: pytest.CaptureFixture[str], runner: CliRunner
) -> None:
    """A completion callback loads the configuration too, but its output is
    the user's shell line: nothing may be printed."""
    assert completion_live._values_for("categories") == ()

    captured = capsys.readouterr()
    assert captured.out + captured.err == ""
    # ...and it did not use up the one notice of the next real command
    result = runner.invoke(app, ["version", "--format", "json"])
    assert result.stderr.count(NOTICE_MARK) == 1

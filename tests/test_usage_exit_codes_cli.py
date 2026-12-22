"""Invalid usage and missing configuration exit 4, on every command."""

from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import EXIT_CODE_TABLE


def _command_paths(command: Any, path: tuple[str, ...] = ()) -> list[list[str]]:
    """Every group and command of the tree, the root included."""
    paths = [list(path)]
    for name, child in getattr(command, "commands", {}).items():
        paths.extend(_command_paths(child, (*path, name)))
    return paths


_PATHS = _command_paths(typer.main.get_command(app))


def test_the_walk_reaches_every_registered_command() -> None:
    assert set(EXIT_CODE_TABLE) <= {" ".join(path) for path in _PATHS}


@pytest.mark.parametrize("path", _PATHS, ids=lambda path: " ".join(path))
def test_an_unknown_option_is_invalid_usage(
    runner: CliRunner, path: list[str]
) -> None:
    result = runner.invoke(app, [*path, "--no-such-option"])

    assert result.exit_code == 4, result.output


@pytest.mark.parametrize("path", _PATHS, ids=lambda path: " ".join(path))
def test_help_still_exits_zero(runner: CliRunner, path: list[str]) -> None:
    result = runner.invoke(app, [*path, "--help"])

    assert result.exit_code == 0, result.output


@pytest.mark.parametrize(
    "arguments",
    [
        ["nosuch"],
        ["torrents", "nosuch"],
        ["torrents"],
        ["status", "--format", "xml"],
        ["torrents", "list", "--limit", "abc"],
        ["torrents", "inspect", "--hash"],
        ["torrents", "throttle", "--down"],
        ["backup", "diff"],
        ["torrents", "search"],
        ["version", "extra"],
    ],
    ids=" ".join,
)
def test_a_command_line_that_does_not_parse_is_invalid_usage(
    runner: CliRunner, arguments: list[str]
) -> None:
    result = runner.invoke(app, arguments)

    assert result.exit_code == 4, result.output


_HUGE = "9" * 400


@pytest.mark.parametrize(
    "arguments",
    [
        ["torrents", "list", "--older-than", "999999999999d"],
        ["torrents", "list", "--newer-than", "800000d"],
        ["torrents", "list", "--completed-before", f"{_HUGE}d"],
        ["torrents", "list", "--active-within", f"{_HUGE}.5d"],
        ["torrents", "list", "--seeded-for", f"{_HUGE}.5d"],
        ["torrents", "pause", "--inactive-for", "9999999999.5d"],
        ["torrents", "list", "--size-min", f"{_HUGE}TiB"],
        ["torrents", "throttle", "--all", "--down", f"{_HUGE}TiB"],
        ["trackers", "list", "--uploaded-max", f"{_HUGE}.5GB"],
    ],
    ids=lambda arguments: " ".join(arguments[:-1]),
)
def test_a_value_out_of_range_is_invalid_usage(
    runner: CliRunner, arguments: list[str]
) -> None:
    result = runner.invoke(app, arguments)

    assert result.exit_code == 4, result.output
    assert not result.stdout


def test_a_malformed_duration_keeps_its_exit_code(runner: CliRunner) -> None:
    result = runner.invoke(app, ["torrents", "list", "--older-than", "abc"])

    assert result.exit_code == 1, result.output


def test_version_still_exits_zero(runner: CliRunner) -> None:
    assert runner.invoke(app, ["--version"]).exit_code == 0


def test_an_interrupt_keeps_its_code(
    runner: CliRunner, configure_qbit_backend: Any
) -> None:
    configure_qbit_backend(client_error=KeyboardInterrupt())

    assert runner.invoke(app, ["torrents", "list"]).exit_code == 130


@pytest.mark.parametrize("output_format", ["table", "json", "jsonl", "csv"])
def test_status_without_configuration_is_invalid_usage(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    output_format: str,
) -> None:
    for name in ("QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD"):
        monkeypatch.delenv(name)

    result = runner.invoke(app, ["status", "--format", output_format])

    assert result.exit_code == 4, result.output
    assert "Configuration error" in result.stderr
    assert result.stdout


def test_status_with_an_unreadable_address_is_invalid_usage(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_HOST", "http://a b")

    result = runner.invoke(app, ["status"])

    assert result.exit_code == 4, result.output


def test_quiet_status_without_configuration_is_invalid_usage(
    runner: CliRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("QBIT_HOST")
    monkeypatch.delenv("QBIT_USER")

    result = runner.invoke(app, ["status", "--quiet"])

    assert result.exit_code == 4, result.output
    assert not result.stdout

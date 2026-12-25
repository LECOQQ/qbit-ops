"""What a usage error repeats of the command line."""

import time
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from qbit_ops.cli import rendering
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.usage_errors import SecretReadingCommand, hide_magnets
from tests.support import FakeQbitClient

_SECRET = "UNMISTAKABLEkey"
_TARGET = [
    "--source",
    "old.example",
    "--target",
    "https://new.example/announce/{passkey}",
]
# Every command that reads a secret, on stdin or at a prompt.
_SECRET_READERS = [
    ["trackers", "add-if-present", *_TARGET],
    ["trackers", "replace", *_TARGET],
    ["trackers", "replace-passkey"],
    ["init"],
]


def _on_one_line(output: str) -> str:
    """The text without the panel borders and line breaks, which may cut a
    value in two."""
    return "".join(output.replace("\u2502", " ").split())


@pytest.mark.parametrize(
    "command", _SECRET_READERS, ids=[" ".join(c[:2]) for c in _SECRET_READERS]
)
def test_a_secret_typed_as_an_argument_is_never_repeated(
    runner: CliRunner, configure_qbit_backend: Any, command: list[str]
) -> None:
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    result = runner.invoke(app, [*command, _SECRET])

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert "takes no argument" in result.output
    assert _SECRET not in _on_one_line(result.output)
    assert client.calls == []


def _leaf_commands(command: Any, path: str) -> list[tuple[str, Any]]:
    children = getattr(command, "commands", None)
    if children is None:
        return [(path, command)]
    return [
        leaf
        for name, child in children.items()
        for leaf in _leaf_commands(child, f"{path} {name}".strip())
    ]


def test_every_command_reading_a_secret_refuses_without_repeating() -> None:
    readers = {
        path
        for path, command in _leaf_commands(typer.main.get_command(app), "")
        if path == "init"
        or any("--passkey-stdin" in param.opts for param in command.params)
    }
    quiet = {
        path
        for path, command in _leaf_commands(typer.main.get_command(app), "")
        if isinstance(command, SecretReadingCommand)
    }

    assert quiet == readers


_URL = f"https://t.example/announce/{_SECRET}"
_MAGNET = f"magnet:?xt=urn:btih:{'a' * 40}&tr=https%3A%2F%2Ft.example%2F"
_MAGNET += _SECRET
# A space typed or pasted inside the name of a link does not end the link.
_SPACED_MAGNET = f"magnet:?dn=A film&x.pk={_SECRET}"


@pytest.mark.parametrize("option", ["--sort", "--state", "--tracker-health"])
def test_a_refused_option_value_does_not_repeat_a_magnet_link(
    runner: CliRunner, configure_qbit_backend: Any, option: str
) -> None:
    configure_qbit_backend(client=FakeQbitClient())

    result = runner.invoke(app, ["torrents", "list", option, _SPACED_MAGNET])

    assert result.exit_code != ExitCode.SUCCESS, result.output
    assert option.lstrip("-").partition("-")[0] in result.output.lower()
    assert _SECRET not in _on_one_line(result.output)


@pytest.mark.parametrize("source", ["MAGNET:?xt=x", "magnet:x", "no-such-file"])
def test_a_message_that_spells_the_magnet_prefix_is_left_whole(
    runner: CliRunner, configure_qbit_backend: Any, source: str
) -> None:
    """The masking of a typed link leaves the forms our own messages show."""
    configure_qbit_backend(client=FakeQbitClient())

    result = runner.invoke(app, ["torrents", "add", source])

    assert result.exit_code != ExitCode.SUCCESS, result.output
    assert "magnet:?" in _on_one_line(result.output)
    assert "redacted" not in result.output


def test_every_bad_source_of_one_command_is_still_named(
    runner: CliRunner, configure_qbit_backend: Any
) -> None:
    configure_qbit_backend(client=FakeQbitClient())

    result = runner.invoke(
        app, ["torrents", "add", "MAGNET:?xt=x", "magnet:x", "no-such-file"]
    )

    assert result.exit_code != ExitCode.SUCCESS, result.output
    assert "argument3" in _on_one_line(result.output)
    assert "redacted" not in result.output


def test_an_error_about_a_host_named_magnet_is_left_whole(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rendering.print_error(
        "Cannot reach qBittorrent at magnet:8080. Check QBIT_HOST."
    )

    assert "CheckQBIT_HOST." in _on_one_line(capsys.readouterr().err)


def test_a_long_run_of_quotes_is_hidden_without_delay() -> None:
    message = "magnet:?dn=a" + "'" * 40_000 + "x"

    started = time.perf_counter()
    hidden = hide_magnets(message)

    assert time.perf_counter() - started < 1.0
    assert hidden == "<redacted-magnet>"


@pytest.mark.parametrize(
    "argv",
    [
        [_URL],
        [f"--{_URL}"],
        ["torrents", _MAGNET],
        ["torrents", _URL],
        ["torrents", "list", _URL],
        ["torrents", "list", "--format", _MAGNET],
        ["torrents", "list", f"--{_URL}"],
        ["torrents", "add", f"--{_URL}"],
        ["status", "--format", _URL],
        ["status", f"t.example/announce?passkey={_SECRET}"],
        ["status", f"user:{_SECRET}@t.example"],
        ["status", f"MAGNET:?dn=x&x.pe={_SECRET}"],
        ["torrents", _SPACED_MAGNET],
        ["torrents", "list", _SPACED_MAGNET],
        ["torrents", "list", "--format", _SPACED_MAGNET],
        ["status", f"magnet:?dn=A film's\ncut&x.pk={_SECRET}"],
        # A link that starts like one of the forms our messages show.
        ["torrents", f"magnet:? dn=A&x.pk={_SECRET}"],
        ["torrents", "list", f"magnet:?) x.pk={_SECRET}"],
    ],
)
def test_no_usage_error_repeats_an_address_or_a_magnet_link(
    runner: CliRunner, argv: list[str]
) -> None:
    result = runner.invoke(app, argv)

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert _SECRET not in _on_one_line(result.output)


@pytest.mark.parametrize(
    "source",
    [_URL, _MAGNET, f"t.example/announce?passkey={_SECRET}"],
    ids=["url", "magnet", "schemeless"],
)
def test_an_address_given_to_import_as_a_file_is_not_repeated(
    runner: CliRunner, configure_qbit_backend: Any, source: str
) -> None:
    configure_qbit_backend(client=FakeQbitClient())

    result = runner.invoke(app, ["torrents", "import", source])

    assert result.exit_code == ExitCode.ERROR, result.output
    assert "torrents add" in result.output
    assert _SECRET not in _on_one_line(result.output)


def test_a_mistyped_word_is_still_quoted(runner: CliRunner) -> None:
    result = runner.invoke(app, ["torrents", "lsit"])

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert "'lsit'" in result.output

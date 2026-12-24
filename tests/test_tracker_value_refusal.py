"""A malformed `--tracker`/`--source` is a usage error, never quoted."""

import pytest
import typer.main
from typer.core import TyperGroup
from typer.testing import CliRunner

from qbit_core.errors import InvalidInputError
from qbit_core.features.trackers import (
    describe_tracker_url,
    normalize_tracker_host,
    tracker_host_or_none,
)
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from tests.support import FakeQbitClient

SECRET = "UNMISTAKABLE-key"
MALFORMED_VALUES = [
    "/x",
    "host:abc",
    "host:",
    "   ",
    f"http:///announce/{SECRET}",
    f"http://[::1/announce/{SECRET}",
    f"?passkey={SECRET}",
    f"{SECRET}@",
    f"http://{SECRET}@host:abc/announce",
    f"http://{SECRET}.host:99999/announce",
]
UNUSABLE_TEMPLATES = [
    "https://host:abc/{passkey}",
    "http://[::1/{passkey}",
    f"/{SECRET}/{{passkey}}",
    "{passkey}",
    f"https://{{passkey}}.host/{SECRET}",
]
TRACKER_OPTIONS = ("--tracker", "--exclude-tracker", "--source")


def _tracker_options() -> list[tuple[str, ...]]:
    """Every `(group, ..., command, option)` naming a tracker, read from
    the registered command tree so a new command cannot be missed.
    """

    def walk(command, path: tuple[str, ...]):
        if isinstance(command, TyperGroup):
            for name, child in command.commands.items():
                yield from walk(child, (*path, name))
            return
        for parameter in command.params:
            for flag in parameter.opts:
                if flag in TRACKER_OPTIONS:
                    yield (*path, flag)

    return sorted(walk(typer.main.get_command(app), ()))


def _assert_refused(
    runner: CliRunner, configure_qbit_backend, argv: tuple[str, ...], value: str
) -> None:
    calls = configure_qbit_backend(client=FakeQbitClient())

    result = runner.invoke(app, [*argv, value])

    assert result.exit_code == ExitCode.INVALID_USAGE
    assert f"Invalid value for '{argv[-1]}'" in result.output
    assert SECRET.lower() not in result.output.lower()
    assert calls == []


def test_the_command_tree_names_the_known_tracker_options() -> None:
    assert {
        ("torrents", "list", "--tracker"),
        ("torrents", "delete", "--exclude-tracker"),
        ("trackers", "list", "--tracker"),
        ("trackers", "status", "--tracker"),
        ("trackers", "inspect", "--tracker"),
        ("trackers", "add-if-present", "--source"),
        ("trackers", "replace", "--source"),
        ("trackers", "replace-passkey", "--tracker"),
        ("trackers", "remove", "--tracker"),
        ("explain", "tracker", "--tracker"),
    } <= set(_tracker_options())


@pytest.mark.parametrize("value", MALFORMED_VALUES)
@pytest.mark.parametrize("argv", _tracker_options(), ids=" ".join)
def test_a_malformed_tracker_value_is_a_usage_error(
    runner: CliRunner,
    configure_qbit_backend,
    argv: tuple[str, ...],
    value: str,
) -> None:
    _assert_refused(runner, configure_qbit_backend, argv, value)


@pytest.mark.parametrize("value", UNUSABLE_TEMPLATES)
@pytest.mark.parametrize(
    "argv",
    [
        ("trackers", "add-if-present", "--source"),
        ("trackers", "replace", "--source"),
        ("trackers", "remove", "--tracker"),
    ],
    ids=" ".join,
)
def test_an_unusable_source_template_is_a_usage_error(
    runner: CliRunner,
    configure_qbit_backend,
    argv: tuple[str, ...],
    value: str,
) -> None:
    _assert_refused(runner, configure_qbit_backend, argv, value)


@pytest.mark.parametrize(
    "value", [value for value in MALFORMED_VALUES if value.strip()]
)
def test_the_core_refusal_never_quotes_the_value(value: str) -> None:
    with pytest.raises(InvalidInputError) as refusal:
        normalize_tracker_host(value)

    assert SECRET.lower() not in str(refusal.value).lower()
    assert refusal.value.__suppress_context__ or (
        refusal.value.__context__ is None
    )


@pytest.mark.parametrize(
    "url", [f"?passkey={SECRET}", f"http:///{SECRET}", f"{SECRET}@"]
)
def test_a_reported_url_naming_no_host_is_not_an_identity(url: str) -> None:
    assert describe_tracker_url(url).identity == "unknown"
    assert tracker_host_or_none(url) is None

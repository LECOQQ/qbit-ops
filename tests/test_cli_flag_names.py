"""One flag name per role across sister commands."""

from typing import Any

import typer
from typer.testing import CliRunner

from qbit_core.shared.execution import MUTATION_RISK, MutationRisk
from qbit_ops.cli.app import app
from qbit_ops.cli.commands._shared import CLI_COMMAND_PATH


def _flags_by_command(
    command: Any, path: tuple[str, ...] = ()
) -> dict[str, set[str]]:
    children = getattr(command, "commands", None)
    if children is None:
        return {
            " ".join(path): {
                flag
                for param in command.params
                for flag in (*param.opts, *param.secondary_opts)
            }
        }
    flags: dict[str, set[str]] = {}
    for name, child in children.items():
        flags.update(_flags_by_command(child, (*path, name)))
    return flags


_FLAGS = _flags_by_command(typer.main.get_command(app))


def test_every_mutation_that_asks_for_confirmation_offers_yes() -> None:
    asking = {
        CLI_COMMAND_PATH[operation]
        for operation, risk in MUTATION_RISK.items()
        if risk is not MutationRisk.LOW
    }

    assert {path for path in asking if "--yes" not in _FLAGS[path]} == set()


def test_a_piped_passkey_has_one_flag_name() -> None:
    piped = {
        path: {flag for flag in flags if "stdin" in flag}
        for path, flags in _FLAGS.items()
    }

    assert {path: flags for path, flags in piped.items() if flags} == {
        "trackers add-if-present": {"--passkey-stdin"},
        "trackers replace": {"--passkey-stdin"},
        "trackers replace-passkey": {"--passkey-stdin"},
    }


def test_the_former_passkey_flag_is_refused(runner: CliRunner) -> None:
    result = runner.invoke(
        app,
        [
            "trackers",
            "replace-passkey",
            "--tracker",
            "https://tracker.example/announce/{passkey}",
            "--new-passkey-stdin",
        ],
        input="new\n",
    )

    assert result.exit_code == 4, result.output

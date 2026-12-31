"""Characterize the current CLI command-tree contract.

Protects the command tree against silently dropping or failing to
register a command. Deliberately uses semantic assertions
(command/option names, absence of a traceback, exit status) rather
than a byte-for-byte terminal snapshot, so the tests stay stable across
Typer/Rich decoration changes, terminal width, or harmless whitespace.

`qbit_ops.cli.exit_codes.EXIT_CODE_TABLE` is the single source of truth
for the set of registered commands (already used the same way by
`tests/test_errors.py::test_exit_code_table_matches_registered_commands`),
so this file's parametrization cannot drift from the actual CLI surface.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import EXIT_CODE_TABLE

runner = CliRunner()

COMMANDS_DOC = Path(__file__).resolve().parent.parent / "docs" / "COMMANDS.md"

# Each level of the ASCII tree under "## Overview" indents by one of
# these 4-character units before its own branch glyph.
_INDENT_UNITS = ("│   ", "    ")
_BRANCHES = ("├── ", "└── ")


def _parse_command_tree(doc_text: str) -> set[str]:
    """Every leaf command path (`"torrents category set"`) drawn in
    the Overview tree, reconstructed from indentation depth rather
    than matched as a substring: a leaf's own name can collide with
    another group's (`list`, `export`...), so only the full path,
    rebuilt the way the tree nests it, is unambiguous."""
    block = doc_text.split("## \U0001f5c2", 1)[1]  # in either language
    block = block.split("```text", 1)[1].split("```", 1)[0]
    lines = [line for line in block.splitlines() if line.strip()]
    stack: list[str] = []
    nodes: list[tuple[int, str]] = []
    for line in lines[1:]:  # first line is the root, "qbit-ops"
        remainder, depth = line, 0
        while remainder[:4] in _INDENT_UNITS:
            remainder, depth = remainder[4:], depth + 1
        assert remainder[:4] in _BRANCHES, line
        label = remainder[4:].split(" [", 1)[0].strip()
        stack[depth:] = [label]
        nodes.append((depth, " ".join(stack)))
    return {
        path
        for i, (depth, path) in enumerate(nodes)
        if i + 1 == len(nodes) or nodes[i + 1][0] <= depth
    }


TOP_LEVEL_COMMAND_NAMES = {
    "init",
    "status",
    "doctor",
    "version",
    "report",
    "tui",
    "connection",
    "backup",
    "torrents",
    "trackers",
    "explain",
    "peers",
    "history",
}

GROUP_SUBCOMMAND_NAMES = {
    "history": {"record", "schedule", "unschedule"},
    "connection": {"check", "list", "rename", "remove", "default"},
    "backup": {"export", "diff", "restore"},
    "torrents": {
        "list",
        "stats",
        "categories",
        "inspect",
        "search",
        "pause",
        "resume",
        "start",
        "reannounce",
        "delete",
        "throttle",
        "import",
        "add",
        "category",
        "tag",
    },
    "torrents category": {"set", "clear"},
    "torrents tag": {"add", "remove"},
    "trackers": {
        "add-if-present",
        "list",
        "status",
        "inspect",
        "replace",
        "replace-passkey",
        "export",
        "remove",
    },
    "explain": {"torrent", "tracker"},
}

# Representative option names for a sample of commands spanning every
# risk tier and every command group -- not exhaustive, but enough to
# catch a dropped or renamed option on the commands most likely to be
# touched by a future refactor.
REPRESENTATIVE_COMMAND_OPTIONS: dict[str, set[str]] = {
    "status": {"--format", "--quiet", "--watch", "--interval"},
    "doctor": {"--format"},
    "version": {"--format"},
    "report": {"--since", "--by", "--calendar", "--format"},
    "tui": {"--interval"},
    "init": {"--force"},
    "connection check": set(),
    "torrents list": {"--format", "--category", "--state"},
    "torrents inspect": {"--hash", "--format"},
    "torrents search": {"--mode", "--limit", "--format", "--verbose"},
    "torrents pause": {"--hash", "--all", "--dry-run"},
    "torrents resume": {"--hash", "--all", "--dry-run"},
    "torrents start": {"--hash", "--all", "--dry-run"},
    "torrents reannounce": {"--hash", "--all", "--dry-run"},
    "torrents delete": {"--hash", "--all", "--dry-run", "--yes", "--with-data"},
    "torrents category set": {"--hash", "--all", "--dry-run", "--create"},
    "torrents category clear": {"--hash", "--all", "--dry-run"},
    "torrents tag add": {"--hash", "--all", "--dry-run"},
    "torrents tag remove": {"--hash", "--all", "--dry-run"},
    "torrents import": {
        "--dry-run",
        "--yes",
        "--save-path",
        "--category",
        "--tag",
        "--start",
        "--recursive",
        "--skip-existing",
        "--format",
    },
    "torrents add": {
        "--dry-run",
        "--yes",
        "--save-path",
        "--category",
        "--tag",
        "--stopped",
        "--format",
    },
    "trackers add-if-present": {"--source", "--target", "--dry-run"},
    "trackers list": {
        "--format",
        "--category",
        "--state",
        "--tracker",
        "--tracker-health",
    },
    "trackers status": {"--format"},
    "trackers inspect": {"--tracker", "--format"},
    "trackers replace": {"--source", "--target", "--dry-run", "--match"},
    "trackers replace-passkey": {
        "--tracker",
        "--passkey-stdin",
        "--dry-run",
    },
    "backup export": {"--format", "--match", "--output"},
    "backup diff": set(),
    "backup restore": {"--dry-run", "--yes", "--format"},
    "trackers export": {"--format"},
    "trackers remove": {"--tracker", "--dry-run"},
    "explain torrent": {"--hash", "--format"},
    "explain tracker": {"--tracker", "--format"},
    "peers": {"--by", "--category", "--hash", "--all", "--format"},
}


def _assert_clean_help(result) -> None:
    assert result.exit_code == 0
    assert "Traceback" not in result.output
    assert "Usage:" in result.output


def _leaves(command: Any, path: tuple[str, ...] = ()) -> set[str]:
    children = getattr(command, "commands", None)
    if children is None:
        return {" ".join(path)}
    return {
        leaf
        for name, child in children.items()
        for leaf in _leaves(child, (*path, name))
    }


def test_every_command_of_the_application_has_its_help_checked() -> None:
    """The tests below run on `EXIT_CODE_TABLE`: a command missing from it
    would ship unchecked. One dropped from both is missing from the pages."""
    assert _leaves(typer.main.get_command(app)) == set(EXIT_CODE_TABLE)


@pytest.mark.parametrize(
    "page",
    [COMMANDS_DOC, COMMANDS_DOC.parent / "fr" / "commandes.md"],
    ids=["en", "fr"],
)
def test_docs_command_tree_lists_every_registered_command(page: Path) -> None:
    """`docs/COMMANDS.md`'s Overview tree named every command by hand;
    `torrents throttle` was missing from it while still registered
    here. Comparing the two catches that class of drift instead of
    relying on someone re-reading the tree by eye."""
    documented = _parse_command_tree(page.read_text(encoding="utf-8"))
    assert documented == set(EXIT_CODE_TABLE)


def test_root_help_succeeds_without_traceback() -> None:
    result = runner.invoke(app, ["--help"])
    _assert_clean_help(result)


def test_root_help_lists_every_top_level_command() -> None:
    result = runner.invoke(app, ["--help"])
    _assert_clean_help(result)
    for name in sorted(TOP_LEVEL_COMMAND_NAMES):
        assert (
            name in result.output
        ), f"root --help no longer lists top-level command {name!r}"


def test_root_invocation_without_arguments_prints_identity_and_succeeds() -> (
    None
):
    result = runner.invoke(app)
    assert result.exit_code == 0
    assert "qbit-ops" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize(
    "group,subcommands", sorted(GROUP_SUBCOMMAND_NAMES.items())
)
def test_command_group_help_lists_its_registered_subcommands(
    group: str,
    subcommands: set[str],
) -> None:
    result = runner.invoke(app, [*group.split(" "), "--help"])
    _assert_clean_help(result)
    for name in sorted(subcommands):
        assert (
            name in result.output
        ), f"{group!r} --help no longer lists subcommand {name!r}"


@pytest.mark.parametrize(
    ("group", "changes"),
    [("torrents", ["import", "delete"]), ("backup", ["restore"])],
)
def test_a_group_that_can_change_torrents_says_so(
    group: str,
    changes: list[str],
) -> None:
    command: Any = typer.main.get_command(app)
    summary = command.commands[group].help

    for verb in changes:
        assert verb in summary


@pytest.mark.parametrize("command", ["add-if-present", "replace"])
def test_the_target_examples_fit_in_80_columns(
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    monkeypatch.setenv("COLUMNS", "80")

    result = runner.invoke(app, ["trackers", command, "--help"])

    _assert_clean_help(result)
    for example in (
        "https://new.example/announce/{passkey}",
        "https://new.example/announce?passkey={passkey}",
    ):
        assert example in result.output


@pytest.mark.parametrize("command_id", sorted(EXIT_CODE_TABLE))
def test_every_registered_command_help_succeeds_without_traceback(
    command_id: str,
) -> None:
    """Every command in `EXIT_CODE_TABLE` must still register.

    This is the test that fails if a future migration accidentally
    drops or fails to register a command: an unregistered command makes
    Click/Typer print an error and exit non-zero, or Click raises before
    `CliRunner` can even capture clean output.
    """
    argv = [*command_id.split(" "), "--help"]
    result = runner.invoke(app, argv)
    _assert_clean_help(result)


@pytest.mark.parametrize("command_id", sorted(REPRESENTATIVE_COMMAND_OPTIONS))
def test_representative_command_options_stay_present(
    command_id: str,
) -> None:
    """Assert stable option names for a representative command sample.

    Deliberately not asserting option ordering, help wording, or
    default-value rendering -- only that the flag itself is still
    offered, which is what a future `cli/commands/*.py` split (phase 8)
    must not silently drop.
    """
    expected_options = REPRESENTATIVE_COMMAND_OPTIONS[command_id]
    argv = [*command_id.split(" "), "--help"]
    result = runner.invoke(app, argv)
    _assert_clean_help(result)
    for option in sorted(expected_options):
        assert (
            option in result.output
        ), f"{command_id!r} --help no longer offers option {option!r}"

"""Check that every command the guides give still exists, options included.

A recipe or a reference page is copied and run as it is: an option renamed
in the CLI must fail here rather than in a reader's terminal. Nothing is
executed.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any

import pytest
import typer.main

from qbit_ops.cli.app import app

DOCS = Path(__file__).resolve().parents[1] / "docs"
PAGES = sorted(
    page
    for pattern in (
        "index.md",
        "recipes/*.md",
        "fr/**/*.md",
        "COMMANDS.md",
        "FILTERS.md",
        "reference/*.md",
        "INSTALL.md",
        "ERRORS_AND_EXIT_CODES.md",
    )
    for page in DOCS.glob(pattern)
    # The MCP page installs a server and configures a client, the TUI and
    # theme pages show a screen: no command to copy.
    if page.name not in ("mcp.md", "themes.md") and page.parent.name != "tui"
)


def _blocks(text: str, languages: str) -> str:
    """The code of those blocks, without its comments and redirections."""
    blocks = re.findall(rf"```(?:{languages})\n(.*?)```", text, re.DOTALL)
    code = "\n".join(blocks).replace("\\\n", " ")
    code = re.sub(r"(?<![^\s])#.*", "", code)
    # A `<name>` placeholder is not a redirection: a space never follows it.
    return re.sub(r"(?<![^\s])(?:\d|&)?>>?(?:&\d|[ \t]*[^\s|;)]+)", "", code)


def _commands(page: Path) -> list[list[str]]:
    text = page.read_text(encoding="utf-8")
    calls = re.findall(
        r"(?:^|[ |/])qbit-ops ([a-z].*)$",
        _blocks(text, "bash|text"),
        re.MULTILINE,
    )
    # A script names its action in a variable, and closes a command with shell
    # syntax that is not part of it.
    scripts = _blocks(text, "sh|powershell")
    scripts = re.sub(r'"?\$[Aa]ction\b"?', "pause", scripts)
    calls += re.findall(
        r"(?:^|[ |(])qbit-ops ([a-z][^|;)\n]*)", scripts, re.MULTILINE
    )
    return [_own_args(shlex.split(call, comments=True)) for call in calls]


def _own_args(args: list[str]) -> list[str]:
    """The arguments `qbit-ops` reads, with a known instance name."""
    for end, word in enumerate(args):
        if word in ("|", "&&", "||", ";"):
            args = args[:end]
            break
    # Instance names are the reader's own: only the option is checked.
    return [
        "default" if index and args[index - 1] == "--instance" else word
        for index, word in enumerate(args)
    ]


def _parse(args: list[str]) -> None:
    # Typer carries its own copy of click, so an `isinstance` check against
    # `click.Group` is always false: what has subcommands is a group.
    command: Any = typer.main.get_command(app)
    rest = list(args)
    while hasattr(command, "commands"):
        command = command.commands[rest.pop(0)]
    command.make_context(command.name, rest)


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.stem)
def test_every_command_of_a_recipe_parses(page: Path) -> None:
    commands = _commands(page)
    assert commands

    for args in commands:
        _parse(args)


@pytest.mark.parametrize(
    "line", ["torrents list --no-such-option", "torrents no-such-command"]
)
def test_a_command_that_does_not_exist_fails(line: str) -> None:
    with pytest.raises(Exception, match="no-such"):
        _parse(shlex.split(line))


def test_comments_and_redirections_are_not_part_of_a_command(
    tmp_path: Path,
) -> None:
    page = tmp_path / "page.md"
    page.write_text(
        "```bash\n# qbit-ops no-such-command\n"
        "qbit-ops status --format json > out.json 2>&1  # qbit-ops too\n"
        "qbit-ops torrents list 2>/dev/null >>log.txt\n"
        "qbit-ops torrents list --instance nas | fzf --multi\n```\n",
        encoding="utf-8",
    )

    assert _commands(page) == [
        ["status", "--format", "json"],
        ["torrents", "list"],
        ["torrents", "list", "--instance", "default"],
    ]


def test_every_recipe_exists_in_both_languages() -> None:
    english = {page.stem for page in DOCS.glob("recipes/*.md")}
    linked = {
        name
        for page in DOCS.glob("fr/recettes/*.md")
        for name in re.findall(
            r"^translation: recipes/(.+)/$",
            page.read_text(encoding="utf-8"),
            re.MULTILINE,
        )
    }

    assert linked == english

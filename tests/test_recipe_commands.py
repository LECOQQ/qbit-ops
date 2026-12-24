"""Check that every command the recipes give still exists, options included.

A recipe is copied and run as it is: an option renamed in the CLI must
fail here rather than in a reader's terminal. Nothing is executed.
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
    for pattern in ("index.md", "recipes/*.md", "fr/**/*.md")
    for page in DOCS.glob(pattern)
)


def _blocks(text: str, languages: str) -> str:
    blocks = re.findall(rf"```(?:{languages})\n(.*?)```", text, re.DOTALL)
    return "\n".join(blocks).replace("\\\n", " ")


def _commands(page: Path) -> list[list[str]]:
    text = page.read_text(encoding="utf-8")
    calls = re.findall(
        r"(?:^|[ |])qbit-ops ([a-z].*)$",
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
    return [shlex.split(call, comments=True) for call in calls]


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

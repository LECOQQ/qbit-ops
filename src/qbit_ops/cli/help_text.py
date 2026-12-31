"""The help of the command line: ``-h``, examples and the short help."""

import inspect
import textwrap
from collections.abc import Callable, Iterable, Sequence
from typing import Any

import typer
from typer.core import TyperCommand, TyperGroup

from qbit_core.features.trackers import make_control_characters_visible
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.instance_option import instance_option, reads_several

# "--help" first: usage errors name the first one.
HELP_OPTIONS = {"help_option_names": ["--help", "-h"]}

_WIDTH = 79

SITE = "https://lecoqq.github.io/qbit-ops"

# The groups of options. What a command does itself stays in "Options", which
# Typer shows first; the filters are grouped as on the Filters page.
APPLY = "Preview and apply"
OUTPUT = "Output"
WHICH_TORRENTS = "Which torrents"
FILTERS = "Filters: "
BY_NAME = f"{FILTERS}name and place"
BY_STATE = f"{FILTERS}state"
BY_TIME = f"{FILTERS}time"
BY_NUMBER = f"{FILTERS}numbers"
BY_TRACKER = f"{FILTERS}tracker"
BY_FILES = f"{FILTERS}files"
_ORDER = (
    None,
    APPLY,
    OUTPUT,
    WHICH_TORRENTS,
    BY_NAME,
    BY_STATE,
    BY_TIME,
    BY_NUMBER,
    BY_TRACKER,
    BY_FILES,
)

_FILTERS_RULE = (
    "A torrent must match every filter given. Repeat --category or --tag to\n"
    "accept any of several. Every filter, with examples:\n"
    f"{SITE}/FILTERS/"
)


def one_of(values: Iterable[str]) -> str:
    *first, last = values
    return f"{', '.join(first)} or {last}"


def _group(param: Any) -> str | None:
    return getattr(param, "rich_help_panel", None)


def _block(title: str, commands: Sequence[str]) -> str:
    return "\n".join([title, *(f"  {command}" for command in commands)])


def with_examples(
    *commands: str, cls: type[TyperCommand] | None = None
) -> dict[str, Any]:
    """The arguments that give a command its examples."""
    return {
        "cls": cls or ExamplesCommand,
        "epilog": _block("Examples:", commands),
    }


def start_with(*commands: str) -> str:
    """The epilog of a group: the commands to try first."""
    return _block("Start with:", commands)


def _summary_and_examples(command: Any) -> tuple[list[str], str]:
    """The lines a help opens on, and the rest of its text.

    The examples stay as typed, never re-wrapped: a command line cut in two
    would run as two commands once copied.
    """
    summary, _, rest = inspect.cleandoc(command.help or "").partition("\n\n")
    opening = [*textwrap.wrap(" ".join(summary.split()), _WIDTH), ""]
    return opening + (command.epilog or "").split("\n"), rest


def _examples_then_help(
    command: Any,
    show_help: Callable[[Any, Any], None],
    ctx: Any,
    formatter: Any,
) -> None:
    """Show what the command is for and its examples, then the rest."""
    written = command.help, command.epilog, command.params
    opening, rest = _summary_and_examples(command)
    for line in opening:
        typer.echo(make_control_characters_visible(line))
    for param in command.get_params(ctx):
        if getattr(param, "is_flag", False):
            param.metavar = ""  # a flag takes no value: show no type
    if any(_group(param) == BY_NAME for param in command.params):
        rest = f"{rest}\n\n{_FILTERS_RULE}".strip()
    command.help, command.epilog = rest, None
    command.params = sorted(
        command.params, key=lambda param: _ORDER.index(_group(param))
    )
    try:
        show_help(ctx, formatter)
    finally:
        command.help, command.epilog, command.params = written


class ExamplesCommand(TyperCommand):
    """A command of the application: its help opens on examples that can be
    copied, and it takes ``--instance``, unless it declares its own."""

    reads_an_instance = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.reads_an_instance and not any(
            param.name == "instance" for param in self.params
        ):
            self.params.append(instance_option(reads_several(self)))

    def format_help(self, ctx: Any, formatter: Any) -> None:
        _examples_then_help(self, super().format_help, ctx, formatter)


class ConfigurationCommand(ExamplesCommand):
    """A command on the list of instances, or on the crontab: it reads no
    instance, so it takes no ``--instance``."""

    reads_an_instance = False


class ShortHelpGroup(TyperGroup):
    """A group that says where to start when it is run alone."""

    def format_help(self, ctx: Any, formatter: Any) -> None:
        _examples_then_help(self, super().format_help, ctx, formatter)

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        if not args and not ctx.resilient_parsing:
            self.show_short_help(ctx)
        return super().parse_args(ctx, args)

    def show_short_help(self, ctx: Any) -> None:
        """Print the short help and leave: no command was given."""
        # A missing command stays a usage error, on stderr.
        for line in self.short_help_text(ctx).split("\n"):
            typer.echo(make_control_characters_visible(line), err=True)
        raise typer.Exit(code=ExitCode.INVALID_USAGE)

    def short_help_text(self, ctx: Any) -> str:
        opening, _ = _summary_and_examples(self)
        where = f"All commands and options: {ctx.command_path} --help"
        return "\n".join([*opening, "", where])

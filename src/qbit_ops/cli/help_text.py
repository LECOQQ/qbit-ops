"""The help of the command line: ``-h``, examples and the short help."""

import textwrap
from collections.abc import Callable, Sequence
from typing import Any

import typer
from typer.core import TyperCommand, TyperGroup

from qbit_core.features.trackers import make_control_characters_visible
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.instance_option import instance_option, reads_several

# "--help" first: usage errors name the first one.
HELP_OPTIONS = {"help_option_names": ["--help", "-h"]}

_WIDTH = 79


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


def _help_then_epilog(
    command: Any,
    show_help: Callable[[Any, Any], None],
    ctx: Any,
    formatter: Any,
) -> None:
    """Show the help, then the epilog as typed, never re-wrapped.

    A command line cut in two would run as two commands once copied.
    """
    epilog, command.epilog = command.epilog, None
    try:
        show_help(ctx, formatter)
    finally:
        command.epilog = epilog
    if epilog:
        formatter.write(f"\n{epilog}\n")


class ExamplesCommand(TyperCommand):
    """A command of the application: its help ends on examples that can be
    copied, and it takes ``--instance``, unless it declares its own."""

    reads_an_instance = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.reads_an_instance and not any(
            param.name == "instance" for param in self.params
        ):
            self.params.append(instance_option(reads_several(self)))

    def format_help(self, ctx: Any, formatter: Any) -> None:
        _help_then_epilog(self, super().format_help, ctx, formatter)


class ConfigurationCommand(ExamplesCommand):
    """A command on the list of instances, or on the crontab: it reads no
    instance, so it takes no ``--instance``."""

    reads_an_instance = False


class ShortHelpGroup(TyperGroup):
    """A group that says where to start when it is run alone."""

    def format_help(self, ctx: Any, formatter: Any) -> None:
        _help_then_epilog(self, super().format_help, ctx, formatter)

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
        summary = " ".join((self.help or "").split("\n\n")[0].split())
        return "\n\n".join(
            [
                textwrap.fill(summary, _WIDTH),
                self.epilog or "",
                f"All commands and options: {ctx.command_path} --help",
            ]
        )

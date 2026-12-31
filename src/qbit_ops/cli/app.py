"""The canonical root Typer application: the CLI composition root."""

from copy import copy
from typing import Annotated

import typer

from qbit_core.features.trackers import make_control_characters_visible
from qbit_ops import __version__
from qbit_ops.cli.commands import doctor as doctor_commands
from qbit_ops.cli.commands import init as init_commands
from qbit_ops.cli.commands import peers as peers_commands
from qbit_ops.cli.commands import report as report_commands
from qbit_ops.cli.commands import tui as tui_commands
from qbit_ops.cli.commands import undo as undo_commands
from qbit_ops.cli.commands import version as version_commands
from qbit_ops.cli.commands.backup import backup_app
from qbit_ops.cli.commands.connection import connection_app
from qbit_ops.cli.commands.explain import explain_app
from qbit_ops.cli.commands.history import history_app
from qbit_ops.cli.commands.status import register as register_status
from qbit_ops.cli.commands.torrents import torrents_app
from qbit_ops.cli.commands.torrents_add import register as register_add
from qbit_ops.cli.commands.trackers import trackers_app
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import HELP_OPTIONS, start_with
from qbit_ops.cli.usage_errors import RootGroup, UsageError

PROJECT_NAME = "qbit-ops"

# Click exits 2 on a usage error, which here means "no match" or "critical".
# Set on the base of the class Typer raises: recent releases carry their own
# copy of Click.
UsageError.exit_code = ExitCode.INVALID_USAGE


def _project_identity() -> str:
    return f"{PROJECT_NAME} {__version__}"


class _Root(RootGroup):
    def short_help_text(self, ctx: typer.Context) -> str:
        # The identity stays on the first line of a bare run.
        return f"{_project_identity()}\n{super().short_help_text(ctx)}"

    def show_short_help(self, ctx: typer.Context) -> None:
        # A bare run succeeds: it asks for nothing wrong.
        for line in self.short_help_text(ctx).split("\n"):
            typer.echo(make_control_characters_visible(line))
        raise typer.Exit(code=ExitCode.SUCCESS)


# `context_settings` reaches every group and command below.
app = typer.Typer(
    add_completion=True,
    help="Administer qBittorrent.",
    cls=_Root,
    context_settings=HELP_OPTIONS,
    epilog=start_with(
        "qbit-ops init",
        "qbit-ops doctor",
        "qbit-ops status",
        "qbit-ops torrents list --limit 20",
    ),
)
app.add_typer(connection_app, name="connection")
app.add_typer(backup_app, name="backup")
register_add(torrents_app)
app.add_typer(torrents_app, name="torrents")
app.add_typer(trackers_app, name="trackers")
app.add_typer(explain_app, name="explain")
app.add_typer(history_app, name="history")

# Root-level singular commands are registered via a small `register(app)`
# function per module so command modules never import this composition
# root back (avoiding a circular import).
register_status(app)
doctor_commands.register(app)
init_commands.register(app)
tui_commands.register(app)
undo_commands.register(app)
version_commands.register(app)
report_commands.register(app)
peers_commands.register(app)


def _print_version(ctx: typer.Context, value: bool) -> None:
    """Eager `--version` callback: print and exit before anything else.

    Must return silently when `ctx.resilient_parsing` is set, or the
    version string leaks into a shell-completion payload mid-parse.
    """
    if not value or ctx.resilient_parsing:
        return

    typer.echo(_project_identity())
    raise typer.Exit(code=ExitCode.SUCCESS)


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_print_version,
            is_eager=True,
            help="Show the installed qbit-ops version and exit.",
        ),
    ] = False,
) -> None:
    """Print the identity when options are given but no command is."""
    if ctx.invoked_subcommand is None:
        typer.echo(_project_identity())
        raise typer.Exit(code=ExitCode.SUCCESS)


def reduced_to(word: str) -> typer.Typer:
    """The application with the groups a line that starts with `word` can
    use: one, none for `--version` or a command of the root, all in doubt.
    Typer builds every command it is given, whichever is run."""
    groups = [group for group in app.registered_groups if group.name == word]
    groupless = {"--version"} | {
        command.name or getattr(command.callback, "__name__", "")
        for command in app.registered_commands
    }
    if not groups and word not in groupless:
        return app
    reduced = copy(app)
    reduced.registered_groups = groups
    return reduced


if __name__ == "__main__":
    app()

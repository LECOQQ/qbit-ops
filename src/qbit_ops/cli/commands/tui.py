"""Register the root-level `tui` command.

Textual is imported lazily inside the command body, so no other
command ever loads it.
"""

import math
import os
import sys
from typing import Annotated, Any

import typer

from qbit_core.config import QbitConfig
from qbit_core.errors import ErrorCategory
from qbit_ops.cli import error_boundary
from qbit_ops.cli.commands.status import DEFAULT_STATUS_WATCH_INTERVAL_SECONDS
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import with_examples
from qbit_ops.config import (
    MissingVariablesError,
    WithheldCredentialsError,
    keep_default_name,
    named_instance,
    select_instance,
)
from qbit_ops.tui_preferences import (
    TuiPreferences,
    load_tui_preferences,
    save_tui_preferences,
)


def has_terminal() -> bool:
    """Whether Textual can read keys and draw: on stderr, or on the stdout
    of Windows. A driver named in `TEXTUAL_DRIVER` needs none, as the one
    `textual serve` sets."""
    if os.environ.get("TEXTUAL_DRIVER"):
        return True
    drawn_on = 1 if sys.platform == "win32" else 2
    return os.isatty(0) and os.isatty(drawn_on)


def register(app: typer.Typer) -> None:
    @app.command(**with_examples("qbit-ops tui", "qbit-ops tui --interval 10"))
    @error_boundary.catch_internal_errors
    def tui(
        ctx: typer.Context,
        interval: Annotated[
            float,
            typer.Option(
                "--interval",
                help=(
                    "Seconds between refreshes. Without it, the value kept "
                    "in Settings, else "
                    f"{DEFAULT_STATUS_WATCH_INTERVAL_SECONDS:g}."
                ),
                show_default=False,
            ),
        ] = DEFAULT_STATUS_WATCH_INTERVAL_SECONDS,
    ) -> None:
        """Launch the interactive TUI.

        Five tabs: an overview of the instance, its torrents, their
        trackers, the disk space they take, and the history of what was
        shared. Every change to a torrent is shown before it is applied,
        deletions and tracker edits included. The connection form opens
        when qbit-ops is not set up. Requires the optional `tui` extra.
        """
        if not (interval > 0) or math.isinf(interval):
            error_boundary.fail(
                "--interval must be a finite, positive number of seconds.",
                ErrorCategory.INVALID_INPUT,
            )
        if not has_terminal():
            error_boundary.fail(
                "The TUI needs a terminal, for the keys and for the screen. "
                "In a container, start it with docker run -it; in a script, "
                "use qbit-ops status.",
                ErrorCategory.INVALID_INPUT,
                exit_code=ExitCode.INVALID_USAGE,
            )

        try:
            import textual  # noqa: F401
        except ModuleNotFoundError:
            # No literal URL: `fail()` -> `print_error()` runs every
            # message through `sanitize_tracker_text()` unconditionally,
            # which redacts URL-shaped text on sight, tracker or not.
            # Square brackets need no manual escaping here -- `print_error`
            # is the single rendering funnel and escapes its whole message
            # itself, so `[tui]` reaches it and comes out literal.
            #
            # Every install route is listed rather than guessed at: the
            # fix has a different *shape* per tool, and qbit-ops
            # deliberately does not detect how it was installed.
            error_boundary.fail(
                "The TUI requires the optional 'tui' extra, which is not "
                "installed.\n\n"
                "Reinstall with the extra, using whichever tool you "
                "installed qbit-ops with:\n"
                '  uv tool install "qbit-ops[tui]"'
                "\n"
                '  pipx install --force "qbit-ops[tui]"'
                "\n\n"
                "or add Textual to the existing installation:\n"
                "  uv tool install --with textual qbit-ops\n"
                "  pipx inject qbit-ops textual\n\n"
                "From a repository checkout, for local development:\n"
                "  poetry install --extras tui",
                ErrorCategory.CONFIGURATION,
                keep_layout=True,
            )

        # The first client is built from the settings the header names; a
        # later one reads them as they are by then.
        unused: list[QbitConfig] = []
        host: str | None = None
        needs_setup = False
        try:
            unused.append(error_boundary.load_qbit_config())
            host = unused[0].host
        except (MissingVariablesError, WithheldCredentialsError):
            # Absent *or* incomplete: the same form answers both, and
            # `qbit-ops tui` must never send someone to another command
            # to get started. Any other configuration fault is reported
            # as every command reports it.
            needs_setup = True

        # A session keeps the instance it started with.
        launched = named_instance()
        if launched is not None:
            select_instance(launched)

        def client_factory() -> Any:
            keep_default_name()
            return error_boundary.create_qbit_client(
                config=unused.pop() if unused else None
            )

        # An `--interval` given comes before the one kept in Settings.
        source = ctx.get_parameter_source("interval")
        if source is None or source.name == "DEFAULT":
            kept = load_tui_preferences().refresh_seconds
            interval = float(kept or interval)
        _run_canvas(client_factory, host, interval, needs_setup)


def _run_canvas(
    client_factory: Any,
    host: str | None,
    interval: float,
    needs_setup: bool,
) -> None:
    from qbit_ops.tui.canvas.app import run_canvas
    from qbit_ops.tui.canvas.windows.star import ISSUES

    try:
        run_canvas(
            client_factory=client_factory,
            host=host,
            refresh_interval=interval,
            theme=load_tui_preferences().theme,
            keep_theme=lambda name: save_tui_preferences(TuiPreferences(name)),
            first_run=needs_setup,
        )
    except Exception as error:
        # A fixed address: nothing of the error goes into it.
        error_boundary.say_after_internal_error(
            error, f"Found a bug? Tell us on GitHub: {ISSUES}"
        )
        raise

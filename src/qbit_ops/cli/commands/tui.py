"""Register the root-level `tui` command.

Textual is imported lazily inside the command body, so no other
command ever loads it.
"""

import math
import os
import sys
from collections.abc import Mapping
from typing import Annotated, Any

import typer

from qbit_core.config import QbitConfig
from qbit_core.errors import ErrorCategory
from qbit_ops.cli import error_boundary
from qbit_ops.cli.commands.status import DEFAULT_STATUS_WATCH_INTERVAL_SECONDS
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import with_examples
from qbit_ops.cli.rendering import print_line, print_notice
from qbit_ops.cli.wording import on_selected_instance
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

#: The `TERM` of terminals that all draw 24-bit colour.
_FULL_COLOUR = frozenset(
    {
        "alacritty",
        "foot",
        "foot-extra",
        "wezterm",
        "xterm-ghostty",
        "xterm-kitty",
    }
)
#: Each one settles the colours of the TUI, or that it is not in a terminal.
_COLOUR_ANSWERS = (
    "COLORTERM",
    "NO_COLOR",
    "TEXTUAL_COLOR_SYSTEM",
    "TEXTUAL_DRIVER",
)


def has_terminal() -> bool:
    """Whether Textual can read keys and draw: on stderr, or on the stdout
    of Windows. A driver named in `TEXTUAL_DRIVER` needs none, as the one
    `textual serve` sets."""
    if os.environ.get("TEXTUAL_DRIVER"):
        return True
    drawn_on = 1 if sys.platform == "win32" else 2
    return os.isatty(0) and os.isatty(drawn_on)


def draws_full_colour(environ: Mapping[str, str]) -> bool:
    """Whether the name of the terminal tells that it draws 24-bit colour.
    Textual gives 16 colours to most of those it does not know."""
    term = environ.get("TERM", "").strip().lower()
    if term in _FULL_COLOUR or term.endswith("-direct"):
        return True
    # iTerm2 has the `TERM` of many, and gives its name in a variable that
    # SSH passes. In a `tmux` or a `screen`, it is not the one that draws:
    # `TERM` says so, unless it was set by hand.
    return (
        term.startswith("xterm")
        and environ.get("LC_TERMINAL") == "iTerm2"
        and not any(name in environ for name in ("STY", "TMUX"))
    )


def may_draw_more_colours(environ: Mapping[str, str]) -> bool:
    """Whether the terminal may draw more colours than Textual can tell:
    SSH passes `TERM`, but not `COLORTERM`. Windows is asked itself."""
    return (
        sys.platform != "win32"
        and ("SSH_CONNECTION" in environ or "SSH_TTY" in environ)
        and environ.get("TERM") != "dumb"
        # `screen` 4 draws no 24-bit colour; `tmux` turns it into what its
        # terminal draws.
        and "STY" not in environ
        and not any(name in environ for name in _COLOUR_ANSWERS)
    )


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

    if draws_full_colour(os.environ):
        os.environ.setdefault("COLORTERM", "truecolor")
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
    _tell_of_colours()


def _tell_of_colours() -> None:
    """Say once how to have every colour over SSH, when only the reader can
    know whether the terminal draws them."""
    if not may_draw_more_colours(os.environ):
        return
    if load_tui_preferences().colours_told:
        return
    # First, or a file that cannot be written has it said each time.
    if save_tui_preferences(TuiPreferences(colours_told=True)):
        print_notice(
            "Over SSH, the TUI cannot tell which colours your terminal "
            "draws, and keeps to a few. If they looked rough, try:"
        )
        again = on_selected_instance("qbit-ops tui")
        print_line(f"  COLORTERM=truecolor {again}")

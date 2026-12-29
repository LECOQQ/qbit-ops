"""Register the root-level `tui` command.

Textual is imported lazily inside the command body, so no other
command ever loads it.
"""

import math
from typing import Annotated, Any

import typer

from qbit_core.config import QbitConfig
from qbit_core.errors import ErrorCategory
from qbit_ops.cli import error_boundary
from qbit_ops.cli.commands.status import DEFAULT_STATUS_WATCH_INTERVAL_SECONDS
from qbit_ops.cli.help_text import with_examples
from qbit_ops.config import (
    MissingVariablesError,
    WithheldCredentialsError,
    keep_default_name,
    load_small_caps_titles_preference,
    named_instance,
    select_instance,
)
from qbit_ops.tui_preferences import (
    TuiPreferences,
    load_tui_preferences,
    save_tui_preferences,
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
                    "Seconds between refreshes (default: "
                    f"{DEFAULT_STATUS_WATCH_INTERVAL_SECONDS:g})."
                ),
            ),
        ] = DEFAULT_STATUS_WATCH_INTERVAL_SECONDS,
        small_caps_titles: Annotated[
            bool,
            typer.Option(
                "--small-caps-titles",
                help=(
                    "Draw window titles in Unicode small capitals "
                    "instead of letter-spaced capitals. Needs a font "
                    "covering all three blocks they live in; run "
                    "'qbit-ops doctor' to see which. Also settable as "
                    "QBIT_OPS_SMALL_CAPS_TITLES."
                ),
            ),
        ] = False,
        canvas: Annotated[
            bool,
            typer.Option(
                "--canvas",
                hidden=True,
                help="Preview the next TUI. Unfinished: only the overview.",
            ),
        ] = False,
    ) -> None:
        """Launch the interactive TUI.

        Shows the status header, torrent table, shared filters, search
        and focused-torrent details, and reaches exactly two kinds of
        write: LOW-risk bulk torrent actions (pause/resume/reannounce/
        category/tags/throttle, never `delete`), and its own
        configuration file, saved from the connection form, which opens
        when qbit-ops is not set up, after a refused login, or with
        `ctrl+o`. Requires the optional `tui` extra.
        """
        if not (interval > 0) or math.isinf(interval):
            error_boundary.fail(
                "--interval must be a finite, positive number of seconds.",
                ErrorCategory.INVALID_INPUT,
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

        from qbit_ops.tui.app import run_tui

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

        if canvas:
            # An `--interval` given comes before the one kept in Settings.
            source = ctx.get_parameter_source("interval")
            if source is None or source.name == "DEFAULT":
                kept = load_tui_preferences().refresh_seconds
                interval = float(kept or interval)
            _run_canvas(client_factory, host, interval, needs_setup)
            return

        run_tui(
            client_factory=client_factory,
            host=host,
            refresh_interval=interval,
            needs_setup=needs_setup,
            # The header names the instance the next client connects to.
            before_setup=keep_default_name,
            # The flag only ever turns them *on*: a configured
            # preference is an operator's standing answer, and a bare
            # `qbit-ops tui` must not silently overrule it.
            small_caps_titles=(
                small_caps_titles or load_small_caps_titles_preference()
            ),
        )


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

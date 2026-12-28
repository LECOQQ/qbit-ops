"""Register the root-level `doctor` command."""

from pathlib import Path
from typing import Annotated, Any

import typer

from qbit_core.errors import QbitAuthenticationError, QbitBannedError
from qbit_core.features.doctor import (
    ConnectionOutcome,
    DoctorReport,
    collect_doctor_report,
    doctor_exit_code,
    with_ignored_lines,
)
from qbit_ops.cli import error_boundary, rendering
from qbit_ops.cli.help_text import with_examples
from qbit_ops.cli.rendering import OutputFormat
from qbit_ops.cli.validation import validate_format_support
from qbit_ops.cli.wording import with_cli_remediations
from qbit_ops.config import (
    ConfigError,
    MissingVariablesError,
    QbitConfig,
    describe_connection_config_source,
    describe_ignored_lines,
    describe_password_source,
    unused_credential_variables,
    with_password,
)


def _collect_doctor_report() -> DoctorReport:
    config: QbitConfig | None = None
    config_error: Exception | None = None
    ignored_credentials: tuple[str, ...] = ()
    config_source: Path | None = None
    password_source: str | None = None
    try:
        loaded = error_boundary.load_qbit_config()
        ignored_credentials = unused_credential_variables()
        config_source = describe_connection_config_source()
        password_source = describe_password_source()
        # `doctor` connects, so it runs the password command.
        config = with_password(loaded)
    except ConfigError as error:
        config_error = error

    connection_outcome: ConnectionOutcome | None = None
    connection_error: Exception | None = None
    client: Any | None = None

    if config is not None:
        try:
            client = error_boundary.create_qbit_client(config=config)
            connection_outcome = ConnectionOutcome.OK
        except QbitBannedError as error:
            connection_outcome = ConnectionOutcome.IP_BANNED
            connection_error = error
        except QbitAuthenticationError as error:
            connection_outcome = ConnectionOutcome.AUTHENTICATION_FAILED
            connection_error = error
        except Exception as error:
            connection_outcome = ConnectionOutcome.CONNECTION_FAILED
            connection_error = error

    # What is wrong in a file, or why one is left out: 'init' answers
    # neither.
    explained = (
        None
        if config_error is None
        or isinstance(config_error, MissingVariablesError)
        else str(config_error)
    )
    report = with_cli_remediations(
        collect_doctor_report(
            config=config,
            config_error=config_error,
            connection_outcome=connection_outcome,
            connection_error=connection_error,
            client=client,
            config_source=config_source,
            ignored_credentials=ignored_credentials,
            password_source=password_source,
        ),
        explained=explained,
    )
    # Added last: each line says the variable it is about, not the one of
    # the instance read.
    return with_ignored_lines(report, _ignored_lines())


def _ignored_lines() -> list[str]:
    try:
        lines = describe_ignored_lines()
    except ConfigError:
        return []  # CFG001 already says what is wrong
    return [f"{line.variable} in {line.file}: {line.reason}" for line in lines]


def register(app: typer.Typer) -> None:
    @app.command(
        **with_examples("qbit-ops doctor", "qbit-ops doctor --format json")
    )
    @error_boundary.catch_internal_errors
    def doctor(
        output_format: Annotated[
            OutputFormat,
            typer.Option(
                "--format",
                help="Output format.",
            ),
        ] = OutputFormat.table,
    ) -> None:
        """Diagnose configuration, connectivity, and compatibility issues.

        Read-only: at most one authenticated login plus up to four
        bounded read calls, never a per-torrent call. Every check runs
        independently: a failed prerequisite produces `skipped`
        downstream checks instead of aborting the report. Unlike other
        commands, a configuration/connection/authentication failure here
        is not fatal -- it becomes a `fail`/`warning` check. The exit
        code follows the worst check: 0 pass, 1 warning, 2 failure.
        """
        validate_format_support("doctor", output_format)
        enabled = rendering.progress_enabled(
            output_format=output_format,
            interactive=rendering.is_interactive_terminal(),
        )
        with rendering.transient_spinner(
            "Running diagnostics...", enabled=enabled
        ):
            report = _collect_doctor_report()

        rendering.render_doctor_report(report, output_format)
        raise typer.Exit(code=doctor_exit_code(report.overall_status))

"""Register the `history` command group: fill the recorded history."""

from datetime import UTC, datetime

import typer

from qbit_core.features.history import LibraryReading
from qbit_ops.app_services import (
    classify_recoverable_qbit_failure,
    read_for_history,
)
from qbit_ops.cli import error_boundary, fleet, rendering
from qbit_ops.cli.commands._shared import (
    keep_history_remedy,
    unusable_history,
)
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import ShortHelpGroup, start_with, with_examples
from qbit_ops.cli.rendering import OutputFormat
from qbit_ops.history_store import (
    HistoryFileError,
    HistoryWrite,
    chosen_keep_history,
    history_path,
    record_once,
)

history_app = typer.Typer(
    help="Fill the history that `report` and the TUI read.",
    cls=ShortHelpGroup,
    epilog=start_with("qbit-ops history record"),
)


@history_app.command(
    **with_examples(
        "qbit-ops history record",
        "qbit-ops history record --instance all",
    )
)
@error_boundary.catch_internal_errors
@fleet.reads_several
def record() -> None:
    """Add one reading of the library to its history, and exit.

    An amount takes two readings: run it again later. qBittorrent not
    answering is recorded too.
    """
    _refuse_without_history()

    def _read() -> str:
        with (
            error_boundary.qbit_error_boundary(),
            _spinner("Reading the library..."),
        ):
            return _record_instance()

    exit_code = fleet.report_each(
        OutputFormat.table, _read, rendering.print_notice
    )
    if exit_code != ExitCode.SUCCESS:
        raise typer.Exit(code=exit_code)


def _refuse_without_history() -> None:
    if chosen_keep_history() == "off":
        error_boundary.fail(
            f"Keep History is off: nothing is recorded. {keep_history_remedy()}"
        )


def _spinner(message: str):
    return rendering.transient_spinner(
        message, enabled=rendering.is_interactive_terminal()
    )


def _record_instance() -> str:
    """Record the instance read, and return what to say of it."""
    host = error_boundary.load_qbit_config().host
    try:
        reading = read_for_history(error_boundary.create_qbit_client())
    except Exception as error:
        failure = classify_recoverable_qbit_failure(error)
        # As the TUI does: a refused login is no outage.
        if failure and failure.code == "qbittorrent_unavailable":
            record_once(host, LibraryReading(datetime.now(UTC), None))
        raise
    outcome = record_once(host, reading)
    path = history_path(host)
    if outcome is HistoryWrite.NEWER or outcome is HistoryWrite.UNREADABLE:
        error_boundary.fail(
            unusable_history(HistoryFileError(outcome.value, path)),
            code=f"history_{outcome.value}",
        )
    if outcome is HistoryWrite.UNWRITABLE:
        error_boundary.fail(
            f"{path} cannot be written: nothing was recorded.",
            code="history_unwritable",
        )
    if outcome is HistoryWrite.RESTARTED:
        rendering.print_warning(
            f"{path} was damaged: it was set aside and a new history starts."
        )
    if outcome is HistoryWrite.STALE:
        return "A later reading is already recorded: nothing to add."
    if outcome is HistoryWrite.BUSY:
        return "Another qbit-ops is recording: nothing to add."
    count = len(reading.torrents or ())
    return f"Recorded {count} torrent{'' if count == 1 else 's'}."

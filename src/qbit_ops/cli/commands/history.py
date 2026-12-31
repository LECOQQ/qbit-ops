"""Register the `history` command group: fill the recorded history, once or
on a schedule."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, NoReturn

import typer

from qbit_core.errors import AppError, ErrorCategory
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
from qbit_ops.cli.help_text import (
    ConfigurationCommand,
    ShortHelpGroup,
    start_with,
    with_examples,
)
from qbit_ops.cli.rendering import OutputFormat
from qbit_ops.cli.selector_options import DryRunOption
from qbit_ops.cli.wording import CONFIRM_REMEDY
from qbit_ops.command_lines import instance_words
from qbit_ops.config import (
    RESERVED_INSTANCE_NAME,
    listed_instances,
    selected_instance,
    selected_instances,
)
from qbit_ops.history_schedule import (
    DEFAULT_EVERY,
    EVERY_CHOICES,
    NoCrontabError,
    ScheduleError,
    cron_line,
    in_a_container,
    left_out,
    our_lines,
    read_crontab,
    recording_command,
    replace_crontab,
    try_line,
    with_line,
)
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
    epilog=start_with("qbit-ops history record", "qbit-ops history schedule"),
)

_DOCS = (
    "https://lecoqq.github.io/qbit-ops/reference/status-and-reports/"
    "#with-the-tui-closed"
)
_CHOICES = f"{', '.join(map(str, EVERY_CHOICES[:-1]))} or {EVERY_CHOICES[-1]}"


def _check_every(value: int) -> int:
    if value not in EVERY_CHOICES:
        raise typer.BadParameter("give 5, 6, 10, 12, 15, 20, 30 or 60.")
    return value


_EveryOption = Annotated[
    int,
    typer.Option(
        "--every",
        metavar="MINUTES",
        callback=_check_every,
        help=f"Minutes between two readings: {_CHOICES}.",
    ),
]
_YesOption = Annotated[
    bool,
    typer.Option("--yes", help="Skip confirmation for real execution."),
]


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

    An amount takes two readings: run it again later, or have `history
    schedule` do it. qBittorrent not answering is recorded too.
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


@history_app.command(
    **with_examples(
        "qbit-ops history schedule",
        "qbit-ops history schedule --no-dry-run",
    )
)
@error_boundary.catch_internal_errors
@fleet.reads_several
def schedule(
    every: _EveryOption = DEFAULT_EVERY,
    dry_run: DryRunOption = True,
    assume_yes: _YesOption = False,
) -> None:
    """Have cron record the history, with the TUI closed too.

    It keeps one line in your crontab, which `history unschedule` takes
    out. The line is first run as cron would run it: one that fails is not
    added.
    """
    _refuse_without_history()
    with _crontab_boundary():
        command = recording_command(_instance_words())
        try:
            before = read_crontab()
        except NoCrontabError as error:
            _leave_to_another_scheduler(error, command, every)
        line = cron_line(command, every)
        replaced = our_lines(before)
        if replaced == [line]:
            _show("Already in your crontab:", [line])
            if not dry_run:
                _try(line)
                rendering.print_notice("It works when run as cron runs it.")
            rendering.print_notice("Nothing to change.")
            return
        after = with_line(before, line)
        if replaced:
            _show("To take out of your crontab:", replaced)
        _show("To add to your crontab:", [line])
        if _goes_ahead("history schedule", dry_run, assume_yes):
            _try(line)
            replace_crontab(before, after)
            rendering.print_notice(
                f"Done: cron records the history every {every} minutes."
            )


@history_app.command(
    **with_examples(
        "qbit-ops history unschedule",
        "qbit-ops history unschedule --no-dry-run",
        cls=ConfigurationCommand,
    )
)
@error_boundary.catch_internal_errors
def unschedule(
    dry_run: DryRunOption = True, assume_yes: _YesOption = False
) -> None:
    """Take the line of `history schedule` out of your crontab.

    What was recorded stays.
    """
    with _crontab_boundary():
        before = read_crontab()
        lines = our_lines(before)
        if not lines:
            rendering.print_notice(
                "Nothing to change: qbit-ops has no line in your crontab."
            )
            return
        after = with_line(before, None)
        _show("To take out of your crontab:", lines)
        if _goes_ahead("history unschedule", dry_run, assume_yes):
            replace_crontab(before, after)
            rendering.print_notice("Done: cron no longer records the history.")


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


@contextmanager
def _crontab_boundary() -> Iterator[None]:
    try:
        yield
    except ScheduleError as error:
        error_boundary.fail(str(error))


def _instance_words() -> list[str]:
    """The words that name, on the line, the instances of this command."""
    names = selected_instances()
    if not names:
        return instance_words(selected_instance())
    if set(names) == set(listed_instances()[0]):
        return instance_words(RESERVED_INSTANCE_NAME)
    return instance_words(",".join(names))


def _leave_to_another_scheduler(
    error: NoCrontabError, command: str, every: int
) -> NoReturn:
    error_boundary.record_app_error(
        AppError(
            category=ErrorCategory.DOMAIN_FAILURE,
            code="no_crontab",
            message=str(error),
        )
    )
    if in_a_container():
        rendering.print_under_error(
            "In a container, the line goes in the crontab of the host, around "
            f"`docker run`: {_DOCS}"
        )
    else:
        rendering.print_under_error(
            f"Have another scheduler run this every {every} minutes:"
        )
        rendering.print_under_error(command)
        if missing := left_out():
            rendering.print_under_error(
                f"Set for it too, as in this shell: {', '.join(missing)}"
            )
    raise typer.Exit(code=ExitCode.ERROR)


def _show(title: str, lines: list[str]) -> None:
    rendering.print_notice(title)
    for line in lines:
        # Never wrapped: it may be copied.
        rendering.print_line(line)


def _goes_ahead(command: str, dry_run: bool, assume_yes: bool) -> bool:
    if dry_run:
        rendering.print_notice(
            "Nothing was written. Run again with --no-dry-run to apply."
        )
        return False
    if assume_yes:
        return True
    if not rendering.is_interactive_terminal():
        error_boundary.fail(
            f"'{command}' requires confirmation but stderr is not an "
            f"interactive terminal. {CONFIRM_REMEDY}"
        )
    if rendering.confirm("Change your crontab?"):
        return True
    rendering.print_cancelled()
    return False


def _try(line: str) -> None:
    """Run `line` as cron would, once each instance answered from here: what
    fails then comes from what cron does not have."""

    def _reach() -> Path:
        with error_boundary.qbit_error_boundary():
            host = error_boundary.load_qbit_config().host
            error_boundary.create_qbit_client()
            return history_path(host)

    if selected_instances():
        answers, failed = fleet.gather(_reach)
        if failed:
            raise typer.Exit(code=ExitCode.ERROR)
        histories = [path for _, path in answers]
    else:
        histories = [_reach()]
    with _spinner("Running the line as cron will..."):
        try_line(line, histories, time.time())

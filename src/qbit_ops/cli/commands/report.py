"""Register the root-level `report` command."""

from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from qbit_core.errors import ErrorCategory
from qbit_core.features.history import (
    HistoryGrouping,
    RecordedHistory,
    report_history,
)
from qbit_ops.cli import error_boundary, fleet, rendering
from qbit_ops.cli.completion_live import complete_live_choices
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import with_examples
from qbit_ops.cli.rendering import OutputFormat
from qbit_ops.cli.selector_options import (
    CategoryOption,
    ExcludeCategoryOption,
    ExcludeTagOption,
    TagAllOption,
    TagOption,
    TrackerOption,
    build_filter_from_options,
)
from qbit_ops.cli.validation import (
    check_tracker_hosts,
    validate_format_support,
)
from qbit_ops.config import (
    ConfigError,
    describe_config_error,
    instance_host_variable,
    named_instance,
    selected_instance,
    selected_instances,
)
from qbit_ops.history_store import (
    HistoryFileError,
    chosen_keep_history,
    history_path,
    load_history,
)
from qbit_ops.tui_preferences import (
    misread_history_choices,
    tui_preferences_path,
)

# Its own wording: the report looks up no tracker.
_ExcludeTracker = Annotated[
    list[str],
    typer.Option(
        "--exclude-tracker",
        help=(
            "Skip torrents announcing to a tracker, matched by host[:port] "
            "(repeatable)."
        ),
        autocompletion=complete_live_choices("tracker_hosts"),
        callback=check_tracker_hosts,
    ),
]


def _today() -> date:
    return date.today()


def _since(value: str | None, today: date) -> date | None:
    """`--since` as a day, refusing any other way of writing one."""
    if value is None:
        return None
    try:
        since = date.fromisoformat(value)
    except ValueError:
        since = None
    if since is None or since.isoformat() != value or since.year < 1970:
        error_boundary.fail(
            f"--since takes a day written YYYY-MM-DD, not {value!r}.",
            ErrorCategory.INVALID_INPUT,
        )
    if since > today:
        error_boundary.fail(
            f"--since {value} is after today.",
            ErrorCategory.INVALID_INPUT,
        )
    return since


def register(app: typer.Typer) -> None:
    @app.command(
        **with_examples(
            "qbit-ops report --since 2026-01-01 --by tracker",
            "qbit-ops report --calendar --format csv",
        )
    )
    @error_boundary.catch_internal_errors
    @fleet.reads_several
    def report(
        since: Annotated[
            str | None,
            typer.Option(
                "--since",
                metavar="YYYY-MM-DD",
                help="First day of the report. Everything kept by default.",
            ),
        ] = None,
        by: Annotated[
            HistoryGrouping | None,
            typer.Option(
                "--by",
                help="What to break the amounts down by. torrent by default.",
            ),
        ] = None,
        calendar: Annotated[
            bool,
            typer.Option(
                "--calendar",
                help="One line per day instead of a breakdown.",
            ),
        ] = False,
        category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
        exclude_category: ExcludeCategoryOption = [],  # noqa: B006
        tag: TagOption = [],  # noqa: B006
        tag_all: TagAllOption = [],  # noqa: B006
        exclude_tag: ExcludeTagOption = [],  # noqa: B006
        tracker: TrackerOption = [],  # noqa: B006
        exclude_tracker: _ExcludeTracker = [],  # noqa: B006
        output_format: Annotated[
            OutputFormat,
            typer.Option("--format", help="Output format."),
        ] = OutputFormat.table,
    ) -> None:
        """Show what was sent and received, from the recorded history.

        Read-only: it reads the history file of each instance asked for
        and contacts nothing. A day with nothing recorded is unknown,
        never zero. Instances at the same address share one history, which
        is shown once. A selector keeps what was sent and received under
        that category, tag or tracker.
        """
        validate_format_support("report", output_format)
        if calendar and by is not None:
            error_boundary.fail(
                "--calendar lists days: it does not go with --by.",
                ErrorCategory.INVALID_INPUT,
            )
        today = _today()
        first = _since(since, today)
        selectors = (
            category,
            exclude_category,
            tag,
            tag_all,
            exclude_tag,
            tracker,
            exclude_tracker,
        )
        selection = None
        if any(selectors):
            selection = build_filter_from_options(
                category=category,
                exclude_category=exclude_category,
                tag=tag,
                tag_all=tag_all,
                exclude_tag=exclude_tag,
                tracker=tracker,
                exclude_tracker=exclude_tracker,
            )
        recording = chosen_keep_history() != "off"
        several = bool(selected_instances())
        if several:
            _warn_if_off(recording)
            _warn_misread()
        shown_under: dict[Path, str | None] = {}

        def _read() -> tuple[Path, RecordedHistory]:
            host = error_boundary.load_qbit_config().host
            try:
                path = history_path(host)
            except ValueError:
                # Not `CONFIGURATION` when several: that category stops the
                # other instances from being read.
                error_boundary.fail(
                    describe_config_error(
                        ConfigError(
                            f"{instance_host_variable()} is not an address "
                            "that can be read."
                        )
                    ),
                    (
                        ErrorCategory.UNAVAILABLE
                        if several
                        else ErrorCategory.CONFIGURATION
                    ),
                    code=ErrorCategory.CONFIGURATION.value,
                    exit_code=ExitCode.INVALID_USAGE,
                )
            try:
                return path, load_history(path)
            except HistoryFileError as error:
                error_boundary.fail(
                    _unusable(error), code=f"history_{error.reason}"
                )

        def _show(answer: tuple[Path, RecordedHistory]) -> None:
            path, history = answer
            if several:
                first_name = shown_under.setdefault(path, named_instance())
                if first_name != named_instance():
                    _show_as_shared(first_name, output_format)
                    return
            found = report_history(
                history,
                until=today,
                since=first,
                by=None if calendar else by or HistoryGrouping.torrent,
                selection=selection,
            )
            if not (history.days or history.away or history.events):
                rendering.print_warning(
                    _nothing_yet(recording, history.state is not None)
                )
            elif not several:
                _warn_if_off(recording)
            if not several:
                _warn_misread()
            rendering.render_history_report(found, output_format)

        exit_code = fleet.report_each(output_format, _read, _show)
        if exit_code != ExitCode.SUCCESS:
            raise typer.Exit(code=exit_code)


def _show_as_shared(name: str | None, output_format: OutputFormat) -> None:
    """A history already shown is named, not repeated: it counts once."""
    rendering.print_warning(
        f"same address as {name}: one history, shown under {name} only."
    )
    shared = {"same_history_as": name}
    if output_format == OutputFormat.json:
        rendering.print_json_output(shared)
    elif output_format == OutputFormat.jsonl:
        rendering.print_jsonl_output(shared)


def _warn_if_off(recording: bool) -> None:
    if not recording:
        rendering.print_warning(
            "History is off: nothing is added to what was recorded."
        )


def _warn_misread() -> None:
    misread = misread_history_choices()
    if misread:
        rendering.print_warning(
            f"Not understood in {tui_preferences_path()}: "
            f"{', '.join(misread)}. Recording goes on and drops nothing "
            "for it."
        )


def _nothing_yet(recording: bool, read_once: bool) -> str:
    """What to do about a history that says nothing."""
    if not recording:
        return (
            'No history: Keep History is off. Set "keep_history" to '
            f'"3months", "1year" or "3years" in {tui_preferences_path()}.'
        )
    name = selected_instance()
    option = f" --instance {name}" if name else ""
    if not read_once:
        return (
            "No history yet for this instance. "
            f"`qbit-ops tui --canvas{option}`, the preview of the next "
            "interface, records it while it is open; `qbit-ops tui` does not "
            "yet."
        )
    return (
        "Nothing measured yet: an amount takes two readings. Keep "
        f"`qbit-ops tui --canvas{option}` open a little longer."
    )


def _unusable(error: HistoryFileError) -> str:
    if error.reason == "newer":
        return (
            f"A later qbit-ops wrote {error.path}: upgrade to read it. "
            "It is left as it is."
        )
    if error.reason == "damaged":
        return (
            f"{error.path} is damaged. The next recording sets it aside "
            "and starts a new history."
        )
    return f"{error.path} cannot be read."

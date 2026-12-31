"""Register the `backup` command group (`export`, `diff`, `restore`)."""

from pathlib import Path
from typing import Annotated, Any

import typer

from qbit_core.errors import ErrorCategory
from qbit_core.features.backup import (
    BackupExportError,
    BackupRestoreResult,
    apply_backup_restore,
    diff_backup_exports,
    export_destination_problem,
    export_instance_state,
    has_backup_diff,
    load_export_file,
    plan_backup_restore,
    redact_backup_diff,
    write_export_file,
)
from qbit_core.features.status import read_server_versions
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.private_file import private_mode_note
from qbit_ops import __version__
from qbit_ops.cli import error_boundary, fleet, rendering
from qbit_ops.cli.commands._shared import (
    exit_if_no_targeted_matches,
    run_mutation,
)
from qbit_ops.cli.commands.trackers import TrackerMatchModeOption
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import (
    OUTPUT,
    ShortHelpGroup,
    start_with,
    with_examples,
)
from qbit_ops.cli.rendering import OutputFormat
from qbit_ops.cli.selector_options import (
    DryRunOption,
    VerboseOption,
    YesOption,
)
from qbit_ops.cli.validation import format_metavar, validate_format_support

backup_app = typer.Typer(
    help="Export and compare qBittorrent state; restore categories, tags, "
    "trackers and RSS rules.",
    cls=ShortHelpGroup,
    epilog=start_with(
        "qbit-ops backup export --output backup.json",
        "qbit-ops backup diff before.json after.json",
    ),
)


def _exit_if_backup_diff(report: dict[str, Any]) -> None:
    if has_backup_diff(report):
        raise typer.Exit(code=ExitCode.NO_MATCH)


@backup_app.command(
    name="export",
    **with_examples("qbit-ops backup export --output backup.json"),
)
@error_boundary.catch_internal_errors
def export_backup(
    output_format: Annotated[
        OutputFormat | None,
        typer.Option(
            "--format",
            help="Output format; --output writes json (the default) or jsonl.",
            metavar=format_metavar("backup_export"),
        ),
    ] = None,
    match: Annotated[
        TrackerMatchModeOption,
        typer.Option(
            "--match",
            help=(
                "How trackers are named: without-query drops what follows "
                "the '?'."
            ),
        ),
    ] = TrackerMatchModeOption.exact,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            metavar="FILE",
            help=(
                "Write to this file, readable by you alone, instead of "
                "the terminal."
            ),
        ),
    ] = None,
) -> None:
    """Export torrents, trackers, RSS rules and metadata.

    The file holds your passkeys, in the tracker URLs and often in the RSS feed
    addresses: keep it like a password. Prefer `--output FILE` to a redirection,
    which would create it with your default permissions. On Windows, the file
    takes the permissions of its folder either way.

    Rules that cannot be read are recorded as unknown.
    """
    if output is not None and output_format == OutputFormat.table:
        error_boundary.fail(
            "--output writes json or jsonl, not a table. "
            "Use --format json or --format jsonl, or drop --format.",
            ErrorCategory.INVALID_INPUT,
        )
    validate_format_support(
        "backup_export", output_format or OutputFormat.table
    )
    if output is not None:
        problem = export_destination_problem(output)
        if problem is not None:
            error_boundary.fail(
                f"Unable to write export file {output}: {problem}"
            )
    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )
    unread: list[str] = []
    with error_boundary.qbit_error_boundary():
        config = error_boundary.load_qbit_config()
        client = error_boundary.create_qbit_client(config=config)
        with rendering.transient_spinner(
            "Collecting backup data...", enabled=enabled
        ):
            qbittorrent_version, web_api_version = read_server_versions(client)
            state = export_instance_state(
                client=client,
                config=config,
                qbit_ops_version=__version__,
                qbittorrent_version=(
                    "unknown"
                    if qbittorrent_version is None
                    else qbittorrent_version
                ),
                web_api_version=(
                    "unknown" if web_api_version is None else web_api_version
                ),
                match_mode=match.value,
                on_rules_unread=unread.append,
            )

    summary = state["summary"]
    metadata = state["metadata"]
    summary_rows = {
        "exported_at": metadata["exported_at"],
        "torrents": summary["torrents"],
        "unique_trackers": summary["unique_trackers"],
        "tracker_match": summary["tracker_match"],
        "rss_rules": summary["rss_rules"],
    }
    table_rows = summary_rows
    if summary["rss_rules"] is None:
        table_rows = {**summary_rows, "rss_rules": "unknown"}
        rendering.print_warning(
            "The RSS rules could not be read, so this export does not hold "
            f"them: {unread[0]}"
        )

    if output is not None:
        try:
            write_export_file(
                output, state, compact=output_format == OutputFormat.jsonl
            )
        except BackupExportError as error:
            error_boundary.fail(str(error))
        report = {"output": str(output), "summary": summary_rows}
        if output_format == OutputFormat.json:
            rendering.print_json_output(report)
        elif output_format == OutputFormat.jsonl:
            rendering.print_jsonl_output(report)
        else:
            rendering.print_summary(table_rows, title="Backup Export")
            rendering.print_notice(f"Wrote {output}{private_mode_note()}")
        return

    if output_format == OutputFormat.json:
        rendering.print_json_output(state)
        return

    if output_format == OutputFormat.jsonl:
        rendering.print_jsonl_output(state)
        return

    rendering.print_summary(table_rows, title="Backup Export")
    typer.echo("Use --format json for the full backup payload.")


@backup_app.command(
    name="diff",
    **with_examples("qbit-ops backup diff before.json after.json"),
)
@error_boundary.catch_internal_errors
def diff_backup(
    baseline: Annotated[
        Path,
        typer.Argument(
            help="The export to compare from.",
        ),
    ],
    target: Annotated[
        Path,
        typer.Argument(
            help="The export to compare with it.",
        ),
    ],
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
            metavar=format_metavar("backup_diff"),
        ),
    ] = OutputFormat.table,
    reveal_sensitive: Annotated[
        bool,
        typer.Option(
            "--reveal-sensitive",
            help=(
                "Show the raw tracker URLs, passkeys included, instead of "
                "host[:port]."
            ),
        ),
    ] = False,
) -> None:
    """Compare two backup or tracker export JSON files.

    It compares trackers, categories, tags and RSS rules. What an export does
    not record is reported as unknown, not as a difference. A changed rule names
    the settings that differ, never their values.
    """
    validate_format_support("backup_diff", output_format)
    try:
        baseline_export = load_export_file(baseline)
        target_export = load_export_file(target)
        report = diff_backup_exports(
            baseline_export,
            target_export,
            baseline_source=str(baseline),
            target_source=str(target),
        )
    except BackupExportError as error:
        error_boundary.fail(str(error))

    rendered_report = report if reveal_sensitive else redact_backup_diff(report)

    if output_format == OutputFormat.table:
        rendering.print_backup_diff(rendered_report)
    elif output_format == OutputFormat.json:
        rendering.print_json_output(rendered_report)
    else:
        rendering.print_jsonl_output(rendered_report)

    _exit_if_backup_diff(report)


@backup_app.command(
    name="restore",
    **with_examples(
        "qbit-ops backup restore backup.json",
        "qbit-ops backup restore backup.json --no-dry-run",
    ),
)
@error_boundary.catch_internal_errors
def restore_backup(
    export_file: Annotated[
        Path,
        typer.Argument(help="The file `backup export` wrote."),
    ],
    dry_run: DryRunOption = True,
    assume_yes: YesOption = False,
    verbose: VerboseOption = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            rich_help_panel=OUTPUT,
            help="Output format.",
            metavar=format_metavar("backup_restore"),
        ),
    ] = OutputFormat.table,
) -> None:
    """Restore the categories, tags, trackers and RSS rules of a backup.

    It only adds, to the torrents already here: no category is overwritten, no
    tag or tracker removed, and no missing torrent added (`torrents import`
    does that).

    An RSS rule is added only under a name not already there; one there with
    other settings is reported and left as it is. The feeds, categories and
    folders a rule cites are not checked.
    """
    validate_format_support("backup_restore", output_format)
    try:
        export = load_export_file(export_file)
    except BackupExportError as error:
        error_boundary.fail(str(error))

    with error_boundary.qbit_error_boundary():
        client = error_boundary.create_qbit_client()
        try:
            plan = plan_backup_restore(client, export)
        except BackupExportError as error:
            error_boundary.fail(str(error))

    result: BackupRestoreResult | None = None

    def _apply() -> None:
        nonlocal result
        result = apply_backup_restore(client, plan)

    noted = False

    def _note(_applied: bool = False) -> None:
        # Once, and before the question when one is asked.
        nonlocal noted
        if not noted:
            rendering.print_backup_restore_notes(plan)
            noted = True

    if output_format == OutputFormat.json:
        # `details` is skipped then, and a question may still follow.
        _note()

    def _tell(applied: bool) -> None:
        if output_format == OutputFormat.table:
            # For a plan with nothing to add, which lists no details.
            _note()
            rendering.print_backup_restore_failures(result)
            if verbose:
                rendering.print_backup_restore_details(
                    plan, applied=applied, result=result
                )

    applied = run_mutation(
        operation=MutationOperation.BACKUP_RESTORE,
        dry_run=dry_run,
        assume_yes=assume_yes,
        matched=plan.matched + plan.rules_matched,
        has_changes=plan.has_changes,
        apply_fn=_apply,
        record=(client, plan),
        summary_rows=lambda status: rendering.backup_restore_summary_rows(
            plan, status=status, result=result
        ),
        confirmation_message=rendering.backup_restore_confirmation_message(
            plan
        ),
        quiet=output_format == OutputFormat.json,
        incomplete=lambda: result is not None and bool(result.failures),
        unanswered=lambda: (
            result is not None
            and any(failure.unanswered for failure in result.failures)
        ),
        details=_note,
        then=_tell,
    )

    if output_format == OutputFormat.json:
        fleet.emit_json(
            rendering.backup_restore_result_to_dict(
                plan, result, dry_run=not applied, source=str(export_file)
            )
        )

    exit_if_no_targeted_matches(plan.matched + plan.rules_matched)

    if result is not None and result.failures:
        raise typer.Exit(code=ExitCode.ERROR)

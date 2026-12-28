"""Register the `backup` command group (`export`, `diff`, `restore`)."""

import os
import stat
from pathlib import Path
from typing import Annotated, Any

import typer

from qbit_core.errors import ErrorCategory
from qbit_core.features.backup import (
    BackupExportError,
    BackupRestoreResult,
    apply_backup_restore,
    diff_backup_exports,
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
from qbit_ops.cli import error_boundary, rendering
from qbit_ops.cli.commands._shared import (
    exit_if_no_targeted_matches,
    run_mutation,
)
from qbit_ops.cli.commands.trackers import TrackerMatchModeOption
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import ShortHelpGroup, start_with, with_examples
from qbit_ops.cli.rendering import OutputFormat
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


def _check_export_destination(path: Path) -> None:
    """Refuse a destination that cannot be written, creating nothing."""
    problem: str | None = None
    try:
        # `lstat`, not `is_dir`: a symlink there is replaced, and from
        # Python 3.14 `is_dir` answers False instead of raising.
        if stat.S_ISDIR(path.lstat().st_mode):
            problem = "it is a folder"
    except (FileNotFoundError, NotADirectoryError):
        pass
    except OSError:
        problem = "the path cannot be accessed"
    if problem is None:
        if not path.parent.is_dir():
            problem = "its folder does not exist"
        elif not os.access(path.parent, os.W_OK | os.X_OK):
            problem = "its folder is not writable"
    if problem is not None:
        error_boundary.fail(f"Unable to write export file {path}: {problem}")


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
            help=(
                "Output format (table by default; json with --output, "
                "where only json and jsonl apply)."
            ),
            metavar=format_metavar("backup_export"),
        ),
    ] = None,
    match: Annotated[
        TrackerMatchModeOption,
        typer.Option(
            "--match",
            help="Tracker normalization mode for exported identities.",
        ),
    ] = TrackerMatchModeOption.exact,
    output: Annotated[
        Path | None,
        typer.Option(
            "--output",
            help=(
                "Write the export to this file (created 0600 except on "
                "Windows, replaced atomically) instead of printing it. "
                "Only a summary reaches stdout."
            ),
        ),
    ] = None,
) -> None:
    """Export torrents, trackers, RSS rules and metadata.

    The export holds the raw tracker announce URLs, including your
    personal tracker keys (passkeys), and the RSS feed addresses your
    rules name, which often hold a key too: keep the file like a
    password. Rules that cannot be read are recorded as unknown.
    Prefer `--output FILE` over redirecting stdout, which would create
    the file with your default permissions. On Windows, either way the
    file takes its folder's permissions.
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
        _check_export_destination(output)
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
            help="Baseline export JSON file.",
        ),
    ],
    target: Annotated[
        Path,
        typer.Argument(
            help="Target export JSON file.",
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
                "Show raw tracker announce URLs (including any passkey) "
                "in the diff instead of redacted host[:port] identities."
            ),
        ),
    ] = False,
) -> None:
    """Compare two backup or tracker export JSON files.

    Compares trackers, category, tags and RSS rules. A category, tags or
    rules that an export does not record are reported as unknown, not as
    a difference. A changed rule names the settings that differ, never
    their values, even with `--reveal-sensitive`.

    Redacts tracker identities to `host[:port]` by default, in every
    `--format` -- a backup export legitimately contains raw announce
    URLs (see `backup export`), but a diff of two such files is
    ordinary terminal/log output and must not echo them. Pass
    `--reveal-sensitive` to show the raw URLs instead.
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
        typer.Argument(help="Backup export JSON file (see `backup export`)."),
    ],
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run/--no-dry-run",
            help="Preview the changes only; --no-dry-run applies them.",
        ),
    ] = True,
    assume_yes: Annotated[
        bool,
        typer.Option("--yes", help="Skip confirmation for real execution."),
    ] = False,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", help="Print impacted torrent details."),
    ] = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
            metavar=format_metavar("backup_restore"),
        ),
    ] = OutputFormat.table,
) -> None:
    """Additively restore category/tags/trackers and RSS rules.

    Category, tags and trackers only affect torrents already present
    here, matched by hash -- never adds a torrent absent locally (see
    `torrents import` for that). Never overwrites an existing category,
    and never removes a tag or tracker: a field missing from an older
    export is treated as "not captured", not "must be cleared".

    An RSS rule is added only under a name not already there, spaces around
    it aside; one there with other settings is reported and left as it is.
    The feeds, categories and folders a rule cites are not checked.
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

    def _note_rules(_applied: bool = False) -> None:
        # Once, and before the question when one is asked.
        nonlocal noted
        if not noted:
            rendering.print_backup_restore_rule_notes(plan)
            noted = True

    if output_format == OutputFormat.json:
        # `details` is skipped then, and a question may still follow.
        _note_rules()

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
        details=_note_rules,
    )

    if output_format == OutputFormat.table:
        # For a plan with nothing to add, which lists no details.
        _note_rules()
        rendering.print_backup_restore_failures(result)

    if verbose:
        rendering.print_backup_restore_details(
            plan, applied=applied, result=result
        )

    if output_format == OutputFormat.json:
        rendering.print_json_output(
            rendering.backup_restore_result_to_dict(
                plan, result, dry_run=not applied, source=str(export_file)
            )
        )

    exit_if_no_targeted_matches(plan.matched + plan.rules_matched)

    if result is not None and result.failures:
        raise typer.Exit(code=ExitCode.ERROR)

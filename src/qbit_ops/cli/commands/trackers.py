"""Register the `trackers` command group."""

import sys
from dataclasses import replace as replace_dataclass_fields
from enum import StrEnum
from functools import partial
from typing import Annotated

import typer

from qbit_core.errors import ErrorCategory, InvalidInputError, require_non_blank
from qbit_core.features.tracker_status import (
    TrackerSortField,
    TrackerStatusReport,
    collect_tracker_status,
    parse_tracker_sort_field,
    sort_tracker_aggregates,
    tracker_status_exit_code,
)
from qbit_core.features.trackers import (
    PASSKEY_PLACEHOLDER,
    AmbiguousSourceError,
    apply_tracker_addition,
    apply_tracker_passkey_replacement,
    apply_tracker_removal,
    apply_tracker_replacement,
    check_passkey_pair,
    check_passkey_template,
    export_tracker_state,
    inspect_tracker,
    plan_passkey_rotation,
    plan_tracker_addition,
    plan_tracker_passkey_replacement,
    plan_tracker_removal,
    plan_tracker_replacement,
    without_keys,
)
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.sorting import SortDirection
from qbit_ops.cli import error_boundary, fleet, rendering
from qbit_ops.cli.commands._shared import (
    exit_if_no_targeted_matches,
    inspect_selection,
    resolve_tracker_target,
    run_mutation,
    tracker_selection,
)
from qbit_ops.cli.completion import complete_choices
from qbit_ops.cli.completion_cache import merge_instance_vocabulary
from qbit_ops.cli.exit_codes import TrackerStatusExitCode
from qbit_ops.cli.help_text import (
    OUTPUT,
    ShortHelpGroup,
    one_of,
    start_with,
    with_examples,
)
from qbit_ops.cli.rendering import OutputFormat
from qbit_ops.cli.selector_options import (
    ActiveOption,
    ActiveWithinOption,
    CategoryOption,
    CompletedBeforeOption,
    CompletedOption,
    CompletedWithinOption,
    DryRunOption,
    ErroredOption,
    ExcludeCategoryOption,
    ExcludeNameOption,
    ExcludeSavePathOption,
    ExcludeStateOption,
    ExcludeTagOption,
    HashesFileOption,
    HashesFromOption,
    InactiveForOption,
    InactiveOption,
    IncompleteOption,
    NameContainsOption,
    NameRegexOption,
    NewerThanOption,
    NotHardlinkedOption,
    OlderThanOption,
    PrivateOption,
    ProgressMaxOption,
    ProgressMinOption,
    RatioMaxOption,
    RatioMinOption,
    ReportTrackerOption,
    SavePathOption,
    SeededForOption,
    SeedsMaxOption,
    SeedsMinOption,
    SizeMaxOption,
    SizeMinOption,
    StalledOption,
    StateOption,
    TagAllOption,
    TagOption,
    TrackerHealthOption,
    UnregisteredOption,
    UploadedMaxOption,
    UploadedMinOption,
    VerboseOption,
    WastedMinOption,
    YesOption,
    build_filter_from_options,
)
from qbit_ops.cli.usage_errors import SecretReadingCommand
from qbit_ops.cli.validation import (
    check_inspected_tracker,
    check_passkey_tracker,
    check_tracker_source,
    format_metavar,
    read_hash_list,
    validate_format_support,
    validate_sort_option,
)
from qbit_ops.cli.wording import cli_message

trackers_app = typer.Typer(
    help="Manage qBittorrent trackers.",
    cls=ShortHelpGroup,
    epilog=start_with(
        "qbit-ops trackers list",
        "qbit-ops trackers status",
    ),
)

# `collect_tracker_status`'s own fallback for a host that failed to
# parse (`qbit_core.features.tracker_status`) -- not a real tracker
# identity, so it must never be offered as a `--tracker` completion.
_UNKNOWN_TRACKER_IDENTITY = "unknown"

_PASSKEY_ON_STDIN = "--passkey-stdin reads it"


def _fill_completion_cache_from_report(
    host: str, report: TrackerStatusReport
) -> None:
    """Feed `--tracker` completion from a report already collected.

    Called after a successful `trackers list`/`trackers status`, which
    already paid for the per-torrent tracker inspection -- never
    triggers a lookup of its own. Swallows any failure: populating the
    completion cache is a side effect of a command that already
    succeeded at its real purpose, never a reason to fail it.
    """
    try:
        tracker_hosts = {
            aggregate.identity
            for aggregate in report.trackers
            if aggregate.identity != _UNKNOWN_TRACKER_IDENTITY
        }
        merge_instance_vocabulary(host, tracker_hosts=tracker_hosts)
    except Exception:  # noqa: BLE001 - never fail the command over this
        pass


class TrackerMatchModeOption(StrEnum):
    exact = "exact"
    without_query = "without-query"


_NAMED = (
    "as host[:port], or as a URL with {passkey} when one host serves several."
)
_TARGET_HELP = (
    "The full URL to write. Put {passkey} where a secret goes: it is asked "
    "for, or read by --passkey-stdin."
)
_MatchOption = Annotated[
    TrackerMatchModeOption,
    typer.Option(
        "--match",
        metavar="MODE",
        help=(
            "How --target is compared with the URLs already there: exact, or "
            "without-query to ignore what follows the '?'."
        ),
    ),
]
_INDEX_HELP = (
    "Which one, from 1, when --source fits several URLs: the refusal lists "
    "them."
)
_STDIN_HELP = (
    "Read the passkey of --target from standard input; to apply, add "
    "--no-dry-run --yes."
)


@trackers_app.command(
    **with_examples(
        "qbit-ops trackers add-if-present --source old.example"
        " --target https://new.example/announce",
        "qbit-ops trackers add-if-present --source old.example"
        " --target https://new.example/announce --no-dry-run",
        cls=SecretReadingCommand,
    )
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def add_if_present(
    source: Annotated[
        str,
        typer.Option(
            "--source",
            metavar="TRACKER",
            help=("The tracker they already have, " + _NAMED),
            callback=check_tracker_source,
        ),
    ],
    target: Annotated[
        str,
        typer.Option(
            "--target",
            metavar="URL",
            help=_TARGET_HELP,
            callback=check_tracker_source,
        ),
    ],
    category: CategoryOption = [],  # noqa: B006
    exclude_category: ExcludeCategoryOption = [],  # noqa: B006
    tag: TagOption = [],  # noqa: B006
    tag_all: TagAllOption = [],  # noqa: B006
    exclude_tag: ExcludeTagOption = [],  # noqa: B006
    save_path: SavePathOption = [],  # noqa: B006
    exclude_save_path: ExcludeSavePathOption = [],  # noqa: B006
    name_contains: NameContainsOption = [],  # noqa: B006
    exclude_name: ExcludeNameOption = [],  # noqa: B006
    name_regex: NameRegexOption = None,
    state: StateOption = [],  # noqa: B006
    exclude_state: ExcludeStateOption = [],  # noqa: B006
    completed: CompletedOption = False,
    incomplete: IncompleteOption = False,
    active: ActiveOption = False,
    inactive: InactiveOption = False,
    stalled: StalledOption = False,
    errored: ErroredOption = False,
    private: PrivateOption = None,
    ratio_min: RatioMinOption = None,
    ratio_max: RatioMaxOption = None,
    size_min: SizeMinOption = None,
    size_max: SizeMaxOption = None,
    progress_min: ProgressMinOption = None,
    progress_max: ProgressMaxOption = None,
    uploaded_min: UploadedMinOption = None,
    uploaded_max: UploadedMaxOption = None,
    seeded_for: SeededForOption = None,
    seeds_min: SeedsMinOption = None,
    seeds_max: SeedsMaxOption = None,
    wasted_min: WastedMinOption = None,
    older_than: OlderThanOption = None,
    newer_than: NewerThanOption = None,
    completed_before: CompletedBeforeOption = None,
    completed_within: CompletedWithinOption = None,
    inactive_for: InactiveForOption = None,
    active_within: ActiveWithinOption = None,
    hashes_from: HashesFromOption = None,
    dry_run: DryRunOption = True,
    match: _MatchOption = TrackerMatchModeOption.exact,
    source_index: Annotated[
        int | None,
        typer.Option(
            "--source-index",
            metavar="N",
            help=_INDEX_HELP,
        ),
    ] = None,
    passkey_stdin: Annotated[
        bool,
        typer.Option(
            "--passkey-stdin",
            help=_STDIN_HELP,
        ),
    ] = False,
    assume_yes: YesOption = False,
    verbose: VerboseOption = False,
) -> None:
    """Add a tracker to every torrent that already has another one.

    A secret in the new URL is written {passkey}, and never typed in the
    command:
    'https://new.example/announce/{passkey}' or
    'https://new.example/announce?passkey={passkey}'.
    """
    # Read before the target's passkey: standard input may carry either.
    listed = read_hash_list(
        hashes_from,
        dry_run=dry_run,
        assume_yes=assume_yes,
        stdin_taken_by=_PASSKEY_ON_STDIN if passkey_stdin else None,
    )
    target = fleet.once(
        "target",
        partial(
            resolve_tracker_target,
            target,
            passkey_stdin=passkey_stdin,
            dry_run=dry_run,
            assume_yes=assume_yes,
        ),
    )

    try:
        filters = build_filter_from_options(
            category=category,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            state=state,
            exclude_state=exclude_state,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            private=private,
            ratio_min=ratio_min,
            ratio_max=ratio_max,
            size_min=size_min,
            size_max=size_max,
            progress_min=progress_min,
            progress_max=progress_max,
            uploaded_min=uploaded_min,
            uploaded_max=uploaded_max,
            seeded_for=seeded_for,
            seeds_min=seeds_min,
            seeds_max=seeds_max,
            wasted_min=wasted_min,
            older_than=older_than,
            newer_than=newer_than,
            completed_before=completed_before,
            completed_within=completed_within,
            inactive_for=inactive_for,
            active_within=active_within,
        )
    except ValueError as error:
        error_boundary.fail(cli_message(error))
    request = tracker_selection(filters, listed)

    enabled = rendering.progress_enabled(
        interactive=rendering.is_interactive_terminal()
    )
    with error_boundary.qbit_error_boundary():
        client = error_boundary.create_qbit_client()
        with rendering.transient_progress(
            "Scanning torrents...", enabled=enabled
        ) as advance:
            inspection = inspect_selection(
                client,
                request,
                on_progress=advance,
            )
            try:
                plan = plan_tracker_addition(
                    inspection,
                    source_tracker=source,
                    target_tracker=target,
                    match_mode=match.value,
                    source_index=source_index,
                )
            except AmbiguousSourceError as error:
                error_boundary.fail(cli_message(error), keep_layout=True)
            except RuntimeError as error:
                error_boundary.fail(cli_message(error))

    def _apply() -> None:
        try:
            apply_tracker_addition(client, plan)
        except RuntimeError as error:
            error_boundary.fail(cli_message(error))

    run_mutation(
        operation=MutationOperation.TRACKERS_ADD_IF_PRESENT,
        dry_run=dry_run,
        assume_yes=assume_yes,
        matched=plan.matched_source,
        targets=len(plan.changes),
        has_changes=bool(plan.changes),
        apply_fn=_apply,
        record=(client, plan),
        summary_rows=lambda status: rendering.addition_summary_rows(
            plan, status=status
        ),
        confirmation_message=rendering.addition_confirmation_message(plan),
        then=(
            (
                lambda applied: rendering.print_addition_details(
                    plan, applied=applied
                )
            )
            if verbose
            else None
        ),
    )

    exit_if_no_targeted_matches(plan.matched_source)


@trackers_app.command(
    name="list",
    **with_examples(
        "qbit-ops trackers list",
        "qbit-ops trackers list --verbose --format json",
    ),
)
@error_boundary.catch_internal_errors
@fleet.reads_several
def list_trackers(
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: ReportTrackerOption = None,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
    completed: CompletedOption = False,
    incomplete: IncompleteOption = False,
    active: ActiveOption = False,
    inactive: InactiveOption = False,
    stalled: StalledOption = False,
    errored: ErroredOption = False,
    exclude_category: ExcludeCategoryOption = [],  # noqa: B006
    tag: TagOption = [],  # noqa: B006
    tag_all: TagAllOption = [],  # noqa: B006
    exclude_tag: ExcludeTagOption = [],  # noqa: B006
    save_path: SavePathOption = [],  # noqa: B006
    exclude_save_path: ExcludeSavePathOption = [],  # noqa: B006
    name_contains: NameContainsOption = [],  # noqa: B006
    exclude_name: ExcludeNameOption = [],  # noqa: B006
    name_regex: NameRegexOption = None,
    exclude_state: ExcludeStateOption = [],  # noqa: B006
    private: PrivateOption = None,
    ratio_min: RatioMinOption = None,
    ratio_max: RatioMaxOption = None,
    size_min: SizeMinOption = None,
    size_max: SizeMaxOption = None,
    progress_min: ProgressMinOption = None,
    progress_max: ProgressMaxOption = None,
    uploaded_min: UploadedMinOption = None,
    uploaded_max: UploadedMaxOption = None,
    seeded_for: SeededForOption = None,
    seeds_min: SeedsMinOption = None,
    seeds_max: SeedsMaxOption = None,
    wasted_min: WastedMinOption = None,
    older_than: OlderThanOption = None,
    newer_than: NewerThanOption = None,
    completed_before: CompletedBeforeOption = None,
    completed_within: CompletedWithinOption = None,
    inactive_for: InactiveForOption = None,
    active_within: ActiveWithinOption = None,
    verbose: Annotated[
        bool,
        typer.Option(
            "--verbose",
            rich_help_panel=OUTPUT,
            help="Show every column.",
        ),
    ] = False,
    sort: Annotated[
        str | None,
        typer.Option(
            "--sort",
            metavar="FIELD",
            rich_help_panel=OUTPUT,
            help=f"Sort the table by {one_of(TrackerSortField)}.",
            autocompletion=complete_choices(
                field.value for field in TrackerSortField
            ),
        ),
    ] = None,
    desc: Annotated[
        bool,
        typer.Option(
            "--desc",
            rich_help_panel=OUTPUT,
            help="Reverse the order of --sort.",
        ),
    ] = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            rich_help_panel=OUTPUT,
            help="Output format.",
        ),
    ] = OutputFormat.table,
) -> None:
    """List your trackers, with what each one carries.

    A torrent on several trackers counts in each, so the columns add up to more
    than your library. Buffer is what you sent minus what you received.

    A tracker is shown as `host[:port]`, never as an announce URL; the table
    writes `<key>` for a part that looks like a key. Their health never changes
    the exit code: `trackers status` tells it.
    """
    validate_format_support("trackers_list", output_format)
    resolved_sort = validate_sort_option(
        sort, desc, output_format, parse_field=parse_tracker_sort_field
    )
    try:
        filters = build_filter_from_options(
            category=category,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            state=state,
            exclude_state=exclude_state,
            tracker=[] if tracker is None else [tracker],
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            private=private,
            ratio_min=ratio_min,
            ratio_max=ratio_max,
            size_min=size_min,
            size_max=size_max,
            progress_min=progress_min,
            progress_max=progress_max,
            uploaded_min=uploaded_min,
            uploaded_max=uploaded_max,
            seeded_for=seeded_for,
            seeds_min=seeds_min,
            seeds_max=seeds_max,
            wasted_min=wasted_min,
            older_than=older_than,
            newer_than=newer_than,
            completed_before=completed_before,
            completed_within=completed_within,
            inactive_for=inactive_for,
            active_within=active_within,
        )
    except ValueError as error:
        error_boundary.fail(cli_message(error))

    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )

    def _read() -> tuple[str, TrackerStatusReport]:
        with error_boundary.qbit_error_boundary():
            config = error_boundary.load_qbit_config()
            client = error_boundary.create_qbit_client(config=config)
            with rendering.transient_progress(
                "Scanning torrent trackers...", enabled=enabled
            ) as advance:
                return config.host, collect_tracker_status(
                    client, filters, on_progress=advance
                )

    def _show(read: tuple[str, TrackerStatusReport]) -> None:
        host, report = read
        _fill_completion_cache_from_report(host, report)

        # Busiest tracker first by default. `collect_tracker_status`'s own
        # order stays hostname-ascending: `trackers status` renders that
        # same report unsorted, and must not inherit this command's default.
        sort_field, sort_direction = resolved_sort or (
            TrackerSortField.TORRENTS,
            SortDirection.DESCENDING,
        )
        report = replace_dataclass_fields(
            report,
            trackers=sort_tracker_aggregates(
                report.trackers, sort_field, sort_direction
            ),
        )

        rendering.render_tracker_inventory(
            report, output_format, verbose=verbose
        )
        rendering.print_unreported_wasted(report.wasted_unreported)

    exit_code = fleet.report_each(output_format, _read, _show)
    if exit_code:
        raise typer.Exit(code=exit_code)


@trackers_app.command(
    name="status",
    **with_examples(
        "qbit-ops trackers status",
        "qbit-ops trackers status --tracker tracker.example --verbose",
    ),
)
@error_boundary.catch_internal_errors
@fleet.reads_several
def trackers_status_command(
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: ReportTrackerOption = None,
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
    completed: CompletedOption = False,
    incomplete: IncompleteOption = False,
    active: ActiveOption = False,
    inactive: InactiveOption = False,
    stalled: StalledOption = False,
    errored: ErroredOption = False,
    exclude_category: ExcludeCategoryOption = [],  # noqa: B006
    tag: TagOption = [],  # noqa: B006
    tag_all: TagAllOption = [],  # noqa: B006
    exclude_tag: ExcludeTagOption = [],  # noqa: B006
    save_path: SavePathOption = [],  # noqa: B006
    exclude_save_path: ExcludeSavePathOption = [],  # noqa: B006
    name_contains: NameContainsOption = [],  # noqa: B006
    exclude_name: ExcludeNameOption = [],  # noqa: B006
    name_regex: NameRegexOption = None,
    exclude_state: ExcludeStateOption = [],  # noqa: B006
    private: PrivateOption = None,
    ratio_min: RatioMinOption = None,
    ratio_max: RatioMaxOption = None,
    size_min: SizeMinOption = None,
    size_max: SizeMaxOption = None,
    progress_min: ProgressMinOption = None,
    progress_max: ProgressMaxOption = None,
    uploaded_min: UploadedMinOption = None,
    uploaded_max: UploadedMaxOption = None,
    seeded_for: SeededForOption = None,
    seeds_min: SeedsMinOption = None,
    seeds_max: SeedsMaxOption = None,
    wasted_min: WastedMinOption = None,
    older_than: OlderThanOption = None,
    newer_than: NewerThanOption = None,
    completed_before: CompletedBeforeOption = None,
    completed_within: CompletedWithinOption = None,
    inactive_for: InactiveForOption = None,
    active_within: ActiveWithinOption = None,
    verbose: Annotated[
        bool,
        typer.Option(
            "--verbose",
            rich_help_panel=OUTPUT,
            help="Show the message of each tracker, in the table.",
        ),
    ] = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            rich_help_panel=OUTPUT,
            help="Output format.",
        ),
    ] = OutputFormat.table,
) -> None:
    """Show which of your trackers are in trouble.

    Exit code: 0 healthy, 1 warning, 2 critical, 3 when no tracker could be
    read. A command that fails exits 1 too, or 4 for a wrong option or
    configuration.

    A tracker is shown as `host[:port]`, never as an announce URL; the table
    writes `<key>` for a part that looks like a key.
    """
    validate_format_support("trackers_status", output_format)
    try:
        filters = build_filter_from_options(
            category=category,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            state=state,
            exclude_state=exclude_state,
            tracker=[] if tracker is None else [tracker],
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            private=private,
            ratio_min=ratio_min,
            ratio_max=ratio_max,
            size_min=size_min,
            size_max=size_max,
            progress_min=progress_min,
            progress_max=progress_max,
            uploaded_min=uploaded_min,
            uploaded_max=uploaded_max,
            seeded_for=seeded_for,
            seeds_min=seeds_min,
            seeds_max=seeds_max,
            wasted_min=wasted_min,
            older_than=older_than,
            newer_than=newer_than,
            completed_before=completed_before,
            completed_within=completed_within,
            inactive_for=inactive_for,
            active_within=active_within,
        )
    except ValueError as error:
        rendering.print_error(cli_message(error))
        raise typer.Exit(code=TrackerStatusExitCode.INVALID_USAGE) from None

    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )

    def _read() -> tuple[str, TrackerStatusReport]:
        with error_boundary.qbit_error_boundary():
            config = error_boundary.load_qbit_config()
            client = error_boundary.create_qbit_client(config=config)
            with rendering.transient_progress(
                "Scanning torrent trackers...", enabled=enabled
            ) as advance:
                return config.host, collect_tracker_status(
                    client, filters, on_progress=advance
                )

    codes: list[int] = []

    def _show(read: tuple[str, TrackerStatusReport]) -> None:
        host, report = read
        _fill_completion_cache_from_report(host, report)
        rendering.render_tracker_status(report, output_format, verbose=verbose)
        rendering.print_unreported_wasted(report.wasted_unreported)
        codes.append(tracker_status_exit_code(report.overall_health))

    codes.append(fleet.report_each(output_format, _read, _show))
    exit_code = max(codes)
    raise typer.Exit(code=exit_code)


@trackers_app.command(
    name="inspect",
    **with_examples("qbit-ops trackers inspect --tracker tracker.example"),
)
@error_boundary.catch_internal_errors
def inspect_tracker_usage(
    tracker: Annotated[
        str,
        typer.Option(
            "--tracker",
            metavar="HOST",
            help="The tracker, as host[:port].",
            callback=check_inspected_tracker,
        ),
    ],
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
        ),
    ] = OutputFormat.table,
) -> None:
    """Show the torrents that use a tracker.

    Announce URLs are never shown; the table writes `<key>` for a part of the
    host that looks like a key.
    """
    validate_format_support("trackers_inspect", output_format)
    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )
    with error_boundary.qbit_error_boundary():
        client = error_boundary.create_qbit_client()
        with rendering.transient_progress(
            "Scanning torrent trackers...", enabled=enabled
        ) as advance:
            report = inspect_tracker(
                client=client,
                tracker=tracker,
                on_progress=advance,
            )

    if output_format == OutputFormat.json:
        rendering.print_json_output(report)
        exit_if_no_targeted_matches(report["matched_tracker"])
        return

    if output_format == OutputFormat.jsonl:
        rendering.print_jsonl_output(report)
        exit_if_no_targeted_matches(report["matched_tracker"])
        return

    if output_format == OutputFormat.csv:
        rendering.print_csv_rows(
            [*rendering.TORRENT_CSV_FIELDNAMES, "matching_endpoints"],
            [
                (
                    *rendering.torrent_csv_row(
                        torrent,
                        tracker_count_field="active_tracker_count",
                    ),
                    "; ".join(
                        rendering.format_endpoint_summary(endpoint)
                        for endpoint in torrent["matching_endpoints"]
                    ),
                )
                for torrent in report["torrents"]
            ],
        )
        exit_if_no_targeted_matches(report["matched_tracker"])
        return

    if not report["torrents"]:
        typer.echo("No matching torrents found.")
    else:
        rendering.print_table(
            "Matching Torrents",
            [
                "Name",
                "Hash",
                "Category",
                "State",
                "Progress",
                "Ratio",
                "Trackers",
                "Matching Endpoints",
            ],
            [
                [
                    *rendering.torrent_audit_row(
                        torrent,
                        tracker_count_field="active_tracker_count",
                    ),
                    [
                        rendering.format_endpoint_summary(endpoint)
                        for endpoint in torrent["matching_endpoints"]
                    ],
                ]
                for torrent in report["torrents"]
            ],
        )

    rendering.print_summary(
        {
            "tracker": without_keys(report["tracker"]),
            "scanned": report["scanned"],
            "matched_tracker": report["matched_tracker"],
        }
    )
    exit_if_no_targeted_matches(report["matched_tracker"])


@trackers_app.command(
    **with_examples(
        "qbit-ops trackers replace --source old.example"
        ' --target "https://new.example/announce/{passkey}"',
        "qbit-ops trackers replace --source old.example"
        ' --target "https://new.example/announce/{passkey}" --no-dry-run',
        cls=SecretReadingCommand,
    )
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def replace(
    source: Annotated[
        str,
        typer.Option(
            "--source",
            metavar="TRACKER",
            help=("The tracker to replace, " + _NAMED),
            callback=check_tracker_source,
        ),
    ],
    target: Annotated[
        str,
        typer.Option(
            "--target",
            metavar="URL",
            help=_TARGET_HELP,
            callback=check_tracker_source,
        ),
    ],
    dry_run: DryRunOption = True,
    match: _MatchOption = TrackerMatchModeOption.exact,
    source_index: Annotated[
        int | None,
        typer.Option(
            "--source-index",
            metavar="N",
            help=_INDEX_HELP,
        ),
    ] = None,
    passkey_stdin: Annotated[
        bool,
        typer.Option(
            "--passkey-stdin",
            help=_STDIN_HELP,
        ),
    ] = False,
    assume_yes: YesOption = False,
    verbose: VerboseOption = False,
    category: CategoryOption = [],  # noqa: B006
    exclude_category: ExcludeCategoryOption = [],  # noqa: B006
    tag: TagOption = [],  # noqa: B006
    tag_all: TagAllOption = [],  # noqa: B006
    exclude_tag: ExcludeTagOption = [],  # noqa: B006
    save_path: SavePathOption = [],  # noqa: B006
    exclude_save_path: ExcludeSavePathOption = [],  # noqa: B006
    name_contains: NameContainsOption = [],  # noqa: B006
    exclude_name: ExcludeNameOption = [],  # noqa: B006
    name_regex: NameRegexOption = None,
    state: StateOption = [],  # noqa: B006
    exclude_state: ExcludeStateOption = [],  # noqa: B006
    completed: CompletedOption = False,
    incomplete: IncompleteOption = False,
    active: ActiveOption = False,
    inactive: InactiveOption = False,
    stalled: StalledOption = False,
    errored: ErroredOption = False,
    private: PrivateOption = None,
    ratio_min: RatioMinOption = None,
    ratio_max: RatioMaxOption = None,
    size_min: SizeMinOption = None,
    size_max: SizeMaxOption = None,
    progress_min: ProgressMinOption = None,
    progress_max: ProgressMaxOption = None,
    uploaded_min: UploadedMinOption = None,
    uploaded_max: UploadedMaxOption = None,
    seeded_for: SeededForOption = None,
    seeds_min: SeedsMinOption = None,
    seeds_max: SeedsMaxOption = None,
    wasted_min: WastedMinOption = None,
    older_than: OlderThanOption = None,
    newer_than: NewerThanOption = None,
    completed_before: CompletedBeforeOption = None,
    completed_within: CompletedWithinOption = None,
    inactive_for: InactiveForOption = None,
    active_within: ActiveWithinOption = None,
    hashes_from: HashesFromOption = None,
) -> None:
    """Replace a tracker on every torrent using it.

    A secret in the new URL is written {passkey}, and never typed in the
    command:
    'https://new.example/announce/{passkey}' or
    'https://new.example/announce?passkey={passkey}'.
    """
    target_templated = PASSKEY_PLACEHOLDER in target
    # Read before the target's passkey: standard input may carry either.
    listed = read_hash_list(
        hashes_from,
        dry_run=dry_run,
        assume_yes=assume_yes,
        stdin_taken_by=_PASSKEY_ON_STDIN if passkey_stdin else None,
    )
    target = fleet.once(
        "target",
        partial(
            resolve_tracker_target,
            target,
            passkey_stdin=passkey_stdin,
            dry_run=dry_run,
            assume_yes=assume_yes,
        ),
    )

    try:
        filters = build_filter_from_options(
            category=category,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            state=state,
            exclude_state=exclude_state,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            private=private,
            ratio_min=ratio_min,
            ratio_max=ratio_max,
            size_min=size_min,
            size_max=size_max,
            progress_min=progress_min,
            progress_max=progress_max,
            uploaded_min=uploaded_min,
            uploaded_max=uploaded_max,
            seeded_for=seeded_for,
            seeds_min=seeds_min,
            seeds_max=seeds_max,
            wasted_min=wasted_min,
            older_than=older_than,
            newer_than=newer_than,
            completed_before=completed_before,
            completed_within=completed_within,
            inactive_for=inactive_for,
            active_within=active_within,
        )
    except ValueError as error:
        error_boundary.fail(cli_message(error))
    request = tracker_selection(filters, listed)

    enabled = rendering.progress_enabled(
        interactive=rendering.is_interactive_terminal()
    )
    with error_boundary.qbit_error_boundary():
        client = error_boundary.create_qbit_client()
        with rendering.transient_progress(
            "Scanning torrents...", enabled=enabled
        ) as advance:
            inspection = inspect_selection(
                client,
                request,
                on_progress=advance,
            )
            try:
                plan = plan_tracker_replacement(
                    inspection,
                    source_tracker=source,
                    target_tracker=target,
                    match_mode=match.value,
                    source_index=source_index,
                    target_templated=target_templated,
                )
            except AmbiguousSourceError as error:
                error_boundary.fail(cli_message(error), keep_layout=True)
            except RuntimeError as error:
                error_boundary.fail(cli_message(error))

    def _apply() -> None:
        if assume_yes and not fleet.planning():
            # No preview ran: say it before a change that may fail halfway.
            rendering.print_replacement_key_warning(plan, applied=False)
        try:
            apply_tracker_replacement(client, plan)
        except RuntimeError as error:
            error_boundary.fail(cli_message(error))

    run_mutation(
        operation=MutationOperation.TRACKERS_REPLACE,
        dry_run=dry_run,
        assume_yes=assume_yes,
        matched=plan.matched_source,
        targets=len(plan.changes),
        has_changes=bool(plan.changes),
        apply_fn=_apply,
        record=(client, plan),
        summary_rows=lambda status: rendering.replacement_summary_rows(
            plan, status=status
        ),
        confirmation_message=rendering.replacement_confirmation_message(plan),
        details=lambda applied: rendering.print_replacement_key_warning(
            plan, applied=applied
        ),
        then=(
            (
                lambda applied: rendering.print_replacement_details(
                    plan, applied=applied
                )
            )
            if verbose
            else None
        ),
    )

    exit_if_no_targeted_matches(plan.matched_source)


def _read_passkey_line() -> str | None:
    """Read one line of stdin without its line break; `None` at its end."""
    try:
        line = sys.stdin.readline()
    except UnicodeDecodeError:
        error_boundary.fail(
            "The passkey read from stdin is not text.",
            ErrorCategory.INVALID_INPUT,
        )
    if line == "":
        return None
    return line.removesuffix("\n").removesuffix("\r")


def _refuse_more_passkey_lines(expected: str) -> None:
    """Refuse a stdin holding more than the lines it was read for.

    A secret manager entry may carry a user name under the key: read by
    position, another line would be taken for a passkey.
    """
    while (line := _read_passkey_line()) is not None:
        if line:
            error_boundary.fail(
                f"--passkey-stdin reads {expected} here, and more was sent. "
                "To send only the first line of an entry, pipe it through "
                "'head -n 1'.",
                ErrorCategory.INVALID_INPUT,
            )


def _read_passkey_pair(*, passkey_stdin: bool) -> tuple[str, str]:
    """Read the old passkey then the new one, piped or typed hidden."""
    if not passkey_stdin:
        old_passkey = rendering.prompt_secret("Old passkey")
        new_passkey = rendering.prompt_secret("New passkey")
    else:
        old_line = _read_passkey_line()
        new_line = _read_passkey_line()
        if old_line is None or new_line is None:
            error_boundary.fail(
                "Without --tracker, --passkey-stdin reads two lines: the "
                "old passkey, then the new one.",
                ErrorCategory.INVALID_INPUT,
            )
        _refuse_more_passkey_lines("two lines")
        old_passkey, new_passkey = old_line, new_line

    try:
        check_passkey_pair(old_passkey, new_passkey)
    except InvalidInputError as error:
        error_boundary.fail(str(error), ErrorCategory.INVALID_INPUT)
    return old_passkey, new_passkey


def _read_new_passkey(*, passkey_stdin: bool) -> str:
    """Read the one passkey a `--tracker` template needs."""
    if passkey_stdin:
        new_passkey = _read_passkey_line() or ""
        _refuse_more_passkey_lines("one line")
    else:
        new_passkey = rendering.prompt_secret("New passkey")

    try:
        new_passkey = require_non_blank(
            new_passkey, field_name="the new passkey"
        )
    except InvalidInputError as error:
        error_boundary.fail(str(error), ErrorCategory.INVALID_INPUT)
    # Any of these would cut or rewrite the URL the key is written into.
    if (
        not new_passkey.isprintable()
        or set(new_passkey) & set(" /?#&%")
        or new_passkey in {".", ".."}
    ):
        error_boundary.fail(
            "The new passkey must not hold a blank, a control character, "
            "'%' or a URL separator, nor be '.' or '..'.",
            ErrorCategory.INVALID_INPUT,
        )
    return new_passkey


@trackers_app.command(
    name="replace-passkey",
    **with_examples(
        "qbit-ops trackers replace-passkey",
        "qbit-ops trackers replace-passkey --no-dry-run",
        cls=SecretReadingCommand,
    ),
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def replace_tracker_passkey_command(
    tracker: Annotated[
        str | None,
        typer.Option(
            "--tracker",
            metavar="URL",
            help=(
                "Only the URLs of this shape, with {passkey} where the "
                "key sits; any key there is replaced."
            ),
            callback=check_passkey_tracker,
        ),
    ] = None,
    passkey_stdin: Annotated[
        bool,
        typer.Option(
            "--passkey-stdin",
            help=(
                "Read the old key, then the new one, one per line (the "
                "new one alone with --tracker); to apply, add --no-dry-run "
                "--yes."
            ),
        ),
    ] = False,
    dry_run: DryRunOption = True,
    assume_yes: YesOption = False,
    verbose: VerboseOption = False,
    category: CategoryOption = [],  # noqa: B006
    exclude_category: ExcludeCategoryOption = [],  # noqa: B006
    tag: TagOption = [],  # noqa: B006
    tag_all: TagAllOption = [],  # noqa: B006
    exclude_tag: ExcludeTagOption = [],  # noqa: B006
    save_path: SavePathOption = [],  # noqa: B006
    exclude_save_path: ExcludeSavePathOption = [],  # noqa: B006
    name_contains: NameContainsOption = [],  # noqa: B006
    exclude_name: ExcludeNameOption = [],  # noqa: B006
    name_regex: NameRegexOption = None,
    state: StateOption = [],  # noqa: B006
    exclude_state: ExcludeStateOption = [],  # noqa: B006
    completed: CompletedOption = False,
    incomplete: IncompleteOption = False,
    active: ActiveOption = False,
    inactive: InactiveOption = False,
    stalled: StalledOption = False,
    errored: ErroredOption = False,
    private: PrivateOption = None,
    ratio_min: RatioMinOption = None,
    ratio_max: RatioMaxOption = None,
    size_min: SizeMinOption = None,
    size_max: SizeMaxOption = None,
    progress_min: ProgressMinOption = None,
    progress_max: ProgressMaxOption = None,
    uploaded_min: UploadedMinOption = None,
    uploaded_max: UploadedMaxOption = None,
    seeded_for: SeededForOption = None,
    seeds_min: SeedsMinOption = None,
    seeds_max: SeedsMaxOption = None,
    wasted_min: WastedMinOption = None,
    older_than: OlderThanOption = None,
    newer_than: NewerThanOption = None,
    completed_before: CompletedBeforeOption = None,
    completed_within: CompletedWithinOption = None,
    inactive_for: InactiveForOption = None,
    active_within: ActiveWithinOption = None,
    hashes_from: HashesFileOption = None,
) -> None:
    """Replace a tracker's passkey wherever it sits in the tracker URLs.

    The old key is replaced where it stands alone between separators; the rest
    of the URL stays. A key is never typed in the command: it is asked for, or
    read from standard input.
    """
    if tracker is not None:
        try:
            check_passkey_template(tracker)
        except InvalidInputError as error:
            error_boundary.fail(str(error), ErrorCategory.INVALID_INPUT)

    # The passkeys come from standard input or need it to be a terminal.
    listed = read_hash_list(
        hashes_from,
        dry_run=dry_run,
        assume_yes=assume_yes,
        stdin_taken_by="the passkeys use it",
    )
    if passkey_stdin:
        if not assume_yes and not dry_run:
            # The confirmation prompt reads from the same stdin the
            # passkeys already consumed -- refuse before any read.
            error_boundary.fail(
                "--passkey-stdin with --no-dry-run also needs --yes: "
                "the confirmation prompt cannot read stdin a second time.",
                ErrorCategory.INVALID_INPUT,
            )
    elif not (
        rendering.is_interactive_terminal() and rendering.input_is_a_terminal()
    ):
        error_boundary.fail(
            "No terminal to prompt for the passkeys. Pipe them instead "
            "with --passkey-stdin.",
            ErrorCategory.INVALID_INPUT,
        )

    old_passkey = ""
    if tracker is None:
        old_passkey, new_passkey = fleet.once(
            "passkeys",
            partial(_read_passkey_pair, passkey_stdin=passkey_stdin),
        )
    else:
        new_passkey = fleet.once(
            "new passkey",
            partial(_read_new_passkey, passkey_stdin=passkey_stdin),
        )

    try:
        filters = build_filter_from_options(
            category=category,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            state=state,
            exclude_state=exclude_state,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            private=private,
            ratio_min=ratio_min,
            ratio_max=ratio_max,
            size_min=size_min,
            size_max=size_max,
            progress_min=progress_min,
            progress_max=progress_max,
            uploaded_min=uploaded_min,
            uploaded_max=uploaded_max,
            seeded_for=seeded_for,
            seeds_min=seeds_min,
            seeds_max=seeds_max,
            wasted_min=wasted_min,
            older_than=older_than,
            newer_than=newer_than,
            completed_before=completed_before,
            completed_within=completed_within,
            inactive_for=inactive_for,
            active_within=active_within,
        )
    except ValueError as error:
        error_boundary.fail(cli_message(error))
    request = tracker_selection(filters, listed)

    enabled = rendering.progress_enabled(
        interactive=rendering.is_interactive_terminal()
    )
    with error_boundary.qbit_error_boundary():
        client = error_boundary.create_qbit_client()
        with rendering.transient_progress(
            "Scanning torrents...", enabled=enabled
        ) as advance:
            inspection = inspect_selection(
                client,
                request,
                on_progress=advance,
            )
            if tracker is None:
                plan = plan_passkey_rotation(
                    inspection, old_passkey, new_passkey
                )
            else:
                plan = plan_tracker_passkey_replacement(
                    inspection,
                    tracker_template=tracker,
                    new_passkey=new_passkey,
                )

    rendering.print_passkey_forms(plan)

    def _apply() -> None:
        try:
            apply_tracker_passkey_replacement(client, plan)
        except RuntimeError as error:
            error_boundary.fail(cli_message(error))
        except KeyboardInterrupt as interrupt:
            rendering.print_warning(str(interrupt))
            raise

    run_mutation(
        operation=MutationOperation.TRACKERS_REPLACE_PASSKEY,
        dry_run=dry_run,
        assume_yes=assume_yes,
        matched=plan.matched_source,
        targets=len(plan.changes),
        has_changes=bool(plan.changes),
        apply_fn=_apply,
        record=(client, plan),
        summary_rows=lambda status: rendering.passkey_summary_rows(
            plan, status=status
        ),
        confirmation_message=rendering.passkey_confirmation_message(plan),
        then=(
            (
                lambda applied: rendering.print_passkey_details(
                    plan, applied=applied
                )
            )
            if verbose
            else None
        ),
    )

    exit_if_no_targeted_matches(plan.matched_source)


@trackers_app.command(
    name="export",
    **with_examples(
        "qbit-ops trackers export",
        "qbit-ops trackers export --format json",
    ),
)
@error_boundary.catch_internal_errors
def export_trackers(
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
            metavar=format_metavar("trackers_export"),
        ),
    ] = OutputFormat.table,
) -> None:
    """Export the trackers of each torrent, as `host[:port]`.

    No announce URL is written. For a backup you can restore, use `backup
    export`.
    """
    validate_format_support("trackers_export", output_format)
    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )
    with error_boundary.qbit_error_boundary():
        client = error_boundary.create_qbit_client()
        with rendering.transient_progress(
            "Scanning torrent trackers...", enabled=enabled
        ) as advance:
            state = export_tracker_state(client=client, on_progress=advance)

    if output_format == OutputFormat.json:
        rendering.print_json_output(state)
        return

    if output_format == OutputFormat.jsonl:
        rendering.print_jsonl_output(state)
        return

    rendering.print_summary(state["summary"], title="Tracker Export")
    typer.echo("Use --format json for the full export payload.")


@trackers_app.command(
    **with_examples(
        "qbit-ops trackers remove --tracker old.example",
        "qbit-ops trackers remove --tracker old.example --no-dry-run",
    )
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def remove(
    tracker: Annotated[
        str,
        typer.Option(
            "--tracker",
            metavar="TRACKER",
            help=("The tracker to remove, " + _NAMED),
            callback=check_tracker_source,
        ),
    ],
    dry_run: DryRunOption = True,
    assume_yes: YesOption = False,
    verbose: VerboseOption = False,
    category: CategoryOption = [],  # noqa: B006
    exclude_category: ExcludeCategoryOption = [],  # noqa: B006
    tag: TagOption = [],  # noqa: B006
    tag_all: TagAllOption = [],  # noqa: B006
    exclude_tag: ExcludeTagOption = [],  # noqa: B006
    save_path: SavePathOption = [],  # noqa: B006
    exclude_save_path: ExcludeSavePathOption = [],  # noqa: B006
    name_contains: NameContainsOption = [],  # noqa: B006
    exclude_name: ExcludeNameOption = [],  # noqa: B006
    name_regex: NameRegexOption = None,
    state: StateOption = [],  # noqa: B006
    exclude_state: ExcludeStateOption = [],  # noqa: B006
    completed: CompletedOption = False,
    incomplete: IncompleteOption = False,
    active: ActiveOption = False,
    inactive: InactiveOption = False,
    stalled: StalledOption = False,
    errored: ErroredOption = False,
    private: PrivateOption = None,
    ratio_min: RatioMinOption = None,
    ratio_max: RatioMaxOption = None,
    size_min: SizeMinOption = None,
    size_max: SizeMaxOption = None,
    progress_min: ProgressMinOption = None,
    progress_max: ProgressMaxOption = None,
    uploaded_min: UploadedMinOption = None,
    uploaded_max: UploadedMaxOption = None,
    seeded_for: SeededForOption = None,
    seeds_min: SeedsMinOption = None,
    seeds_max: SeedsMaxOption = None,
    wasted_min: WastedMinOption = None,
    older_than: OlderThanOption = None,
    newer_than: NewerThanOption = None,
    completed_before: CompletedBeforeOption = None,
    completed_within: CompletedWithinOption = None,
    inactive_for: InactiveForOption = None,
    active_within: ActiveWithinOption = None,
    hashes_from: HashesFromOption = None,
) -> None:
    """Remove a tracker from every torrent using it."""
    listed = read_hash_list(hashes_from, dry_run=dry_run, assume_yes=assume_yes)
    try:
        filters = build_filter_from_options(
            category=category,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            state=state,
            exclude_state=exclude_state,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            private=private,
            ratio_min=ratio_min,
            ratio_max=ratio_max,
            size_min=size_min,
            size_max=size_max,
            progress_min=progress_min,
            progress_max=progress_max,
            uploaded_min=uploaded_min,
            uploaded_max=uploaded_max,
            seeded_for=seeded_for,
            seeds_min=seeds_min,
            seeds_max=seeds_max,
            wasted_min=wasted_min,
            older_than=older_than,
            newer_than=newer_than,
            completed_before=completed_before,
            completed_within=completed_within,
            inactive_for=inactive_for,
            active_within=active_within,
        )
    except ValueError as error:
        error_boundary.fail(cli_message(error))
    request = tracker_selection(filters, listed)

    enabled = rendering.progress_enabled(
        interactive=rendering.is_interactive_terminal()
    )
    with error_boundary.qbit_error_boundary():
        client = error_boundary.create_qbit_client()
        with rendering.transient_progress(
            "Scanning torrents...", enabled=enabled
        ) as advance:
            inspection = inspect_selection(
                client,
                request,
                on_progress=advance,
            )
            plan = plan_tracker_removal(
                inspection,
                tracker=tracker,
            )

    def _apply() -> None:
        try:
            apply_tracker_removal(client, plan)
        except RuntimeError as error:
            error_boundary.fail(cli_message(error))

    run_mutation(
        operation=MutationOperation.TRACKERS_REMOVE,
        dry_run=dry_run,
        assume_yes=assume_yes,
        matched=plan.matched_tracker,
        targets=len(plan.changes),
        has_changes=bool(plan.changes),
        apply_fn=_apply,
        record=(client, plan),
        summary_rows=lambda status: rendering.removal_summary_rows(
            plan, status=status
        ),
        confirmation_message=rendering.removal_confirmation_message(plan),
        then=(
            (
                lambda applied: rendering.print_removal_details(
                    plan, applied=applied
                )
            )
            if verbose
            else None
        ),
    )

    exit_if_no_targeted_matches(plan.matched_tracker)

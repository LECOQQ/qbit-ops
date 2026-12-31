"""Register the `torrents` command group."""

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer

from qbit_core.errors import ErrorCategory
from qbit_core.features.link_filter import NoFileFoundError
from qbit_core.features.shared_files import estimate_freed_bytes
from qbit_core.features.stats import (
    TorrentStatsReport,
    collect_torrent_stats,
    validate_stats_request,
)
from qbit_core.features.torrent_import import (
    TorrentImportError,
    TorrentImportResult,
    apply_torrent_import,
    plan_torrent_import,
)
from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
    CategoryNotFoundError,
    LinksChangedError,
    PartialDeleteError,
    TorrentBulkAction,
    apply_bulk_torrent_action,
    inspect_filtered_torrents,
    inspect_torrent,
    list_category_usage,
    plan_bulk_torrent_action,
    read_categories,
    resolve_category_availability,
    search_torrents,
    select_torrents,
)
from qbit_core.shared.execution import MutationOperation, MutationStatus
from qbit_core.shared.search import SearchMode, SearchResults
from qbit_core.shared.selection import (
    AmbiguousTorrentHashError,
    HashListError,
    ListedHash,
    SelectionRequest,
    validate_selection_request,
)
from qbit_core.shared.sorting import (
    TorrentSortField,
    parse_torrent_sort_field,
    sort_torrent_snapshots,
)
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.cli import error_boundary, fleet, rendering
from qbit_ops.cli.commands._shared import (
    exit_if_no_targeted_matches,
    fail_selection,
    run_mutation,
)
from qbit_ops.cli.completion import complete_choices
from qbit_ops.cli.completion_cache import merge_instance_vocabulary
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import ShortHelpGroup, start_with, with_examples
from qbit_ops.cli.rendering import ListFormat, OutputFormat
from qbit_ops.cli.selector_options import (
    ActiveOption,
    ActiveWithinOption,
    CategoryClearAllOption,
    CategoryClearHashOption,
    CategoryOption,
    CategorySetAllOption,
    CategorySetHashOption,
    CompletedBeforeOption,
    CompletedOption,
    CompletedWithinOption,
    DeleteAllOption,
    DeleteHashOption,
    DownloadLimitOption,
    DryRunOption,
    ErroredOption,
    ExcludeCategoryOption,
    ExcludeNameOption,
    ExcludeSavePathOption,
    ExcludeStateOption,
    ExcludeTagOption,
    ExcludeTrackerOption,
    HashesFromOption,
    InactiveForOption,
    InactiveOption,
    IncompleteOption,
    ListConfirmOption,
    NameContainsOption,
    NameRegexOption,
    NewerThanOption,
    NotHardlinkedOption,
    NoTrackerOption,
    OlderThanOption,
    PauseAllOption,
    PauseHashOption,
    PrivateOption,
    ProgressMaxOption,
    ProgressMinOption,
    RatioMaxOption,
    RatioMinOption,
    ReannounceAllOption,
    ReannounceHashOption,
    ResumeAllOption,
    ResumeHashOption,
    SavePathOption,
    SeededForOption,
    SeedsMaxOption,
    SeedsMinOption,
    SizeMaxOption,
    SizeMinOption,
    StalledOption,
    StartAllOption,
    StartCompletedOption,
    StartHashOption,
    StateOption,
    StatsAllOption,
    StatsHashOption,
    TagAddAllOption,
    TagAddHashOption,
    TagAllOption,
    TagOption,
    TagRemoveAllOption,
    TagRemoveHashOption,
    ThrottleAllOption,
    ThrottleHashOption,
    TrackerHealthOption,
    TrackerOption,
    UnregisteredOption,
    UploadedMaxOption,
    UploadedMinOption,
    UploadLimitOption,
    VerboseOption,
    WastedMinOption,
    build_filter_from_options,
)
from qbit_ops.cli.usage_errors import names_an_address
from qbit_ops.cli.validation import (
    format_metavar,
    one_hash_option,
    read_hash_list,
    validate_added_with,
    validate_category_name,
    validate_format_support,
    validate_hash_option,
    validate_rate_limits,
    validate_sort_option,
    validate_tag_names,
)
from qbit_ops.cli.wording import cli_message
from qbit_ops.config import selected_instances

_TABLE_JSON = format_metavar("torrents_pause")

torrents_app = typer.Typer(
    help="Inspect torrents; change their run state, category, tags and "
    "rate limits; add, import or delete them.",
    cls=ShortHelpGroup,
    epilog=start_with(
        "qbit-ops torrents list --limit 20",
        "qbit-ops torrents search debian",
    ),
)
category_app = typer.Typer(
    help="Bulk category assignment.",
    cls=ShortHelpGroup,
    epilog=start_with(
        "qbit-ops torrents categories",
        "qbit-ops torrents category set linux --name-contains debian",
    ),
)
tag_app = typer.Typer(
    help="Bulk tag assignment.",
    cls=ShortHelpGroup,
    epilog=start_with(
        "qbit-ops torrents tag add keep --ratio-min 2",
        "qbit-ops torrents tag remove keep --category linux",
    ),
)
torrents_app.add_typer(category_app, name="category")
torrents_app.add_typer(tag_app, name="tag")


def _build_selection_request(
    *,
    torrent_hash: list[str] | None = None,
    category: list[str],
    state: list[str],
    tracker: list[str],
    completed: bool,
    incomplete: bool,
    active: bool,
    inactive: bool,
    stalled: bool,
    errored: bool,
    exclude_category: list[str],
    tag: list[str],
    tag_all: list[str],
    exclude_tag: list[str],
    save_path: list[str],
    exclude_save_path: list[str],
    name_contains: list[str],
    exclude_name: list[str],
    name_regex: str | None,
    exclude_state: list[str],
    exclude_tracker: list[str],
    no_tracker: bool,
    tracker_health: list[str],
    unregistered: bool,
    not_hardlinked: bool,
    private: bool | None,
    ratio_min: str | None,
    ratio_max: str | None,
    size_min: str | None,
    size_max: str | None,
    progress_min: str | None,
    progress_max: str | None,
    uploaded_min: str | None,
    uploaded_max: str | None,
    seeded_for: str | None,
    seeds_min: str | None,
    seeds_max: str | None,
    wasted_min: str | None,
    older_than: str | None,
    newer_than: str | None,
    completed_before: str | None,
    completed_within: str | None,
    inactive_for: str | None,
    active_within: str | None,
    select_all: bool = False,
    listed: tuple[ListedHash, ...] | None = None,
) -> SelectionRequest:
    """Fold raw CLI selector inputs into one validated `SelectionRequest`.

    Every rejection happens here, before any qBittorrent call: a blank
    `--hash`, a contradictory filter combination, and an unsafe
    selector (`--hash` with `--all`, or no selector at all).
    """
    hashes = [validate_hash_option(value) or "" for value in torrent_hash or ()]
    if len(hashes) > 1 and selected_instances():
        error_boundary.fail(
            "Several --hash name torrents of one instance: give "
            "--instance NAME.",
            ErrorCategory.INVALID_INPUT,
            exit_code=ExitCode.INVALID_USAGE,
        )
    try:
        filters = build_filter_from_options(
            category=category,
            state=state,
            tracker=tracker,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            exclude_state=exclude_state,
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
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

    alone = listed is None and not select_all and filters.is_empty
    if len(hashes) > 1 and alone:
        # As in a list: one that matches no torrent refuses them all.
        return SelectionRequest(
            listed=tuple(ListedHash(None, value) for value in hashes)
        )
    return SelectionRequest(
        torrent_hash=hashes[0] if hashes else None,
        select_all=select_all,
        filters=filters,
        listed=listed,
    )


@contextmanager
def _reading_progress(
    inspecting: bool, enabled: bool
) -> Iterator[rendering.ProgressCallback | None]:
    """One spinner or progress bar, new for each instance read."""
    if inspecting:
        with rendering.transient_progress(
            "Scanning torrent trackers...", enabled=enabled
        ) as advance:
            yield advance
    else:
        with rendering.transient_spinner(
            "Loading torrents...", enabled=enabled
        ):
            yield None


def _fill_completion_cache_from_torrents(
    host: str, torrents: Sequence[TorrentSnapshot]
) -> None:
    """Feed `--category`/`--tag` completion from torrents already fetched.

    Called after a successful read that already paid for `torrents_info()`
    -- never triggers a call of its own. A merge, so a filtered selection
    only ever adds to what a broader run already learned (see
    `completion_cache.merge_instance_vocabulary`). Swallows any failure:
    populating the completion cache is a side effect of a command that
    already succeeded at its real purpose, never a reason to fail it.
    """
    try:
        categories = {
            snapshot.category for snapshot in torrents if snapshot.category
        }
        tags = {tag for snapshot in torrents for tag in snapshot.tags}
        merge_instance_vocabulary(host, categories=categories, tags=tags)
    except Exception:  # noqa: BLE001 - never fail the command over this
        pass


def _run_bulk_torrent_action(
    *,
    operation: MutationOperation,
    action: TorrentBulkAction,
    request: SelectionRequest,
    dry_run: bool,
    verbose: bool,
    assume_yes: bool = False,
    delete_files: bool = False,
    delete_shared_files: bool = False,
    category: str | None = None,
    tags: Sequence[str] = (),
    create_category: bool = False,
    download_limit: int | None = None,
    upload_limit: int | None = None,
    output_format: OutputFormat = OutputFormat.table,
) -> None:
    validate_format_support(f"torrents_{action}", output_format)
    if delete_shared_files and not delete_files:
        error_boundary.fail("--delete-shared-files needs --with-data.")
    try:
        validate_selection_request(request)
    except ValueError as error:
        error_boundary.fail(cli_message(error))

    enabled = rendering.progress_enabled(
        interactive=rendering.is_interactive_terminal()
    )
    category_needs_creation = False
    categories = None
    try:
        with error_boundary.qbit_error_boundary():
            client = error_boundary.create_qbit_client()
            if action == "category_set":
                categories = read_categories(client)
                category_needs_creation = resolve_category_availability(
                    client,
                    category or "",
                    create=create_category,
                    existing=categories,
                )
            with rendering.transient_progress(
                f"Scanning torrents to {action}...", enabled=enabled
            ) as advance:
                plan = plan_bulk_torrent_action(
                    client=client,
                    action=action,
                    torrent_hash=request.torrent_hash,
                    select_all=request.select_all,
                    filters=request.filters,
                    delete_files=delete_files,
                    category=category,
                    tags=tags,
                    category_needs_creation=category_needs_creation,
                    download_limit=download_limit,
                    upload_limit=upload_limit,
                    on_progress=advance,
                    delete_shared_files=delete_shared_files,
                    categories=categories,
                    listed=request.listed,
                )
    except AmbiguousTorrentHashError as error:
        error_boundary.fail_ambiguous_hash(error)
    except CategoryNotFoundError as error:
        error_boundary.fail(f"{error} Use --create to create it.")
    except ValueError as error:
        fail_selection(error)

    machine_readable = output_format == OutputFormat.json

    def _apply() -> object:
        nonlocal plan
        with rendering.transient_spinner(
            "Reading hardlinks again before deleting...",
            enabled=enabled
            and delete_files
            and plan.filters.not_hardlinked is not None,
        ):
            plan = _applied_or_stopped(
                client,
                plan,
                unattended=assume_yes,
                machine_readable=machine_readable,
                verbose=verbose,
            )
        return plan

    # `run_mutation` owns the status: it is the only thing that knows
    # whether a plan previewed, applied, or matched nothing. Capturing it
    # as it renders keeps one source of truth rather than re-deriving the
    # same decision here, where it could drift.
    captured: dict[str, MutationStatus] = {}
    listed: list[bool] = []

    def _summary_rows(status: MutationStatus) -> dict[str, Any]:
        captured["status"] = status
        return rendering.bulk_torrent_summary_rows(plan, status=status)

    def _delete_details(applied: bool) -> None:
        listed.append(applied)
        rendering.print_bulk_delete_listing(
            plan, applied=applied, verbose=verbose
        )

    def _finish(applied: bool) -> None:
        status = captured.get("status", MutationStatus.PREVIEW)
        _tell_bulk_result(
            plan,
            status=status if machine_readable else None,
            dry_run=dry_run,
            applied=applied,
            details=verbose and not listed,
        )

    def _mutate() -> None:
        run_mutation(
            operation=operation,
            dry_run=dry_run,
            assume_yes=assume_yes,
            matched=plan.matched,
            targets=len(plan.changes),
            then=_finish,
            has_changes=bool(plan.changes),
            apply_fn=_apply,
            record=(client, plan),
            summary_rows=_summary_rows,
            quiet=machine_readable,
            confirmation_message=(
                rendering.bulk_delete_confirmation_message(plan)
                if action == "delete"
                else None
            ),
            question_start=(
                rendering.bulk_delete_question_start(plan)
                if action == "delete"
                else "Apply to"
            ),
            details=(
                _delete_details
                if action == "delete"
                else lambda _applied: rendering.print_category_moves(plan)
            ),
        )

    def _adopt(now: BulkTorrentActionPlan) -> None:
        nonlocal plan
        plan = now

    _until_confirmed(_mutate, _adopt)
    exit_if_no_targeted_matches(plan.matched)


def _until_confirmed(
    mutate: Callable[[], None],
    adopt: Callable[[BulkTorrentActionPlan], None],
) -> None:
    """Run `mutate` again as long as what it was confirmed for no longer
    holds: the new plan is shown and asked about like the first."""
    while True:
        try:
            mutate()
            return
        except LinksChangedError as error:
            adopt(error.plan)
            rendering.print_warning(str(error))


def _applied_or_stopped(
    client: Any,
    plan: BulkTorrentActionPlan,
    *,
    unattended: bool,
    machine_readable: bool,
    verbose: bool,
) -> BulkTorrentActionPlan:
    """Apply `plan`, or stop saying why not."""
    try:
        return apply_bulk_torrent_action(client, plan)
    except LinksChangedError as error:
        _stop_unless_askable(
            error,
            unattended=unattended,
            machine_readable=machine_readable,
            verbose=verbose,
        )
    except PartialDeleteError as error:
        if machine_readable:
            _print_partial_delete(error)
        error_boundary.fail(cli_message(error))
    except NoFileFoundError as error:
        error_boundary.fail_no_file_found(error, " Nothing was deleted.")
    except RuntimeError as error:
        error_boundary.fail(cli_message(error))


def _stop_unless_askable(
    error: LinksChangedError,
    *,
    unattended: bool,
    machine_readable: bool,
    verbose: bool,
) -> NoReturn:
    """Raise `error` for a new question when one can be put: one instance, a
    person there and something left to delete. Else stop, showing what would
    have gone."""
    if error.plan.changes and not (
        unattended or machine_readable or fleet.planning()
    ):
        raise error
    if not machine_readable:
        rendering.print_bulk_delete_listing(
            error.plan, applied=False, verbose=verbose
        )
    error_boundary.fail(cli_message(error))


def _tell_bulk_result(
    plan: Any,
    *,
    status: MutationStatus | None,
    dry_run: bool,
    applied: bool,
    details: bool,
) -> None:
    """What follows the summary; `status` is given to print JSON."""
    if status is not None:
        fleet.emit_json(
            rendering.bulk_torrent_result_to_dict(
                plan, status=status, dry_run=dry_run, applied=applied
            )
        )
    elif details:
        rendering.print_bulk_torrent_details(plan, applied=applied)
    rendering.print_unreported_wasted(plan.wasted_unreported)


def _print_partial_delete(error: PartialDeleteError) -> None:
    payload = rendering.bulk_torrent_result_to_dict(
        error.plan,
        status=MutationStatus.INCOMPLETE,
        dry_run=False,
        applied=True,
    )
    payload["modified"] = len(error.removed)
    payload["removed_hashes"] = [change.hash for change in error.removed]
    payload["unconfirmed_hashes"] = [
        change.hash for change in error.unconfirmed
    ]
    fleet.emit_json(payload)


@torrents_app.command(
    name="list",
    **with_examples(
        "qbit-ops torrents list --category linux --sort size --desc",
        "qbit-ops torrents list --tracker tracker.example --format json",
    ),
)
@error_boundary.catch_internal_errors
@fleet.reads_several
def list_qbit_torrents(
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: TrackerOption = [],  # noqa: B006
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
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    limit: Annotated[
        int,
        typer.Option(
            "--limit", help="Maximum number of results. Use 0 for no limit."
        ),
    ] = 0,
    sort: Annotated[
        str | None,
        typer.Option(
            "--sort",
            help=(
                "Sort rendered rows by this field, applied before "
                "--limit. Refused with a machine --format -- sort at "
                "the caller there instead."
            ),
            autocompletion=complete_choices(
                field.value for field in TorrentSortField
            ),
        ),
    ] = None,
    desc: Annotated[
        bool,
        typer.Option("--desc", help="Reverse --sort's direction."),
    ] = False,
    output_format: Annotated[
        ListFormat,
        typer.Option(
            "--format",
            help=(
                "Output format. `lines` prints one torrent per line, hash "
                "first, for a picker to pipe into --hashes-from."
            ),
        ),
    ] = ListFormat.table,
) -> None:
    """List torrents, optionally restricted by one or more filters.

    Different filter types combine with AND; repeated `--category`/
    `--state` values combine with OR. No filter means every torrent. See
    docs/FILTERS.md for the full vocabulary and combination rules.

    `--limit` caps the rows rendered, `0` meaning no limit -- the same
    vocabulary `torrents search` uses. It never changes what is
    selected: `summary.matched` still counts every match, alongside
    `returned` and `truncated`. `--sort` is applied before `--limit`,
    so `--sort size --desc --limit 20` renders the twenty largest
    matches, not twenty arbitrary ones truncated afterwards. Without
    `--sort`, rows are ordered by name.

    `--sort freed` orders by the space a delete with data of each torrent
    alone would free, and adds that column. Hardlinks are not detected.
    """
    validate_format_support("torrents_list", output_format)
    resolved_sort = validate_sort_option(
        sort, desc, output_format, parse_field=parse_torrent_sort_field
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
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
            tracker=tracker,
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

    def _read() -> fleet.Listed:
        freed = None
        with error_boundary.qbit_error_boundary():
            config = error_boundary.load_qbit_config()
            client = error_boundary.create_qbit_client(config=config)
            with _reading_progress(
                filters.requires_inspection, enabled
            ) as advance:
                selection, tracker_counts = select_torrents(
                    client, filters, on_progress=advance
                )
                if resolved_sort and resolved_sort[0] is TorrentSortField.FREED:
                    freed = estimate_freed_bytes(client)

        _fill_completion_cache_from_torrents(config.host, selection.matched)
        return selection, tracker_counts, freed

    instances = None
    failed: list[str] = []
    unreported: list[str] = []
    if not selected_instances():
        selection, tracker_counts, freed = _read()
    else:
        if output_format is ListFormat.lines:
            error_boundary.fail(
                "--format lines feeds --hashes-from, which reads one "
                "instance: give --instance NAME.",
                ErrorCategory.INVALID_INPUT,
                exit_code=ExitCode.INVALID_USAGE,
            )
        answers, failed = fleet.gather(_read)
        if not answers:
            raise typer.Exit(code=ExitCode.ERROR)
        selection, tracker_counts, freed = fleet.merged_selections(answers)
        instances = fleet.answered(failed)
        unreported = [
            name for name, (one, *_) in answers if one.wasted_unreported
        ]

    if resolved_sort is not None:
        sort_field, sort_direction = resolved_sort
        selection = replace(
            selection,
            matched=sort_torrent_snapshots(
                selection.matched,
                sort_field,
                sort_direction,
                freed=None if freed is None else freed.freed,
            ),
        )

    if output_format is ListFormat.lines:
        rendering.print_torrent_lines(selection, limit=limit)
    else:
        rendering.print_torrent_selection(
            selection,
            OutputFormat(output_format.value),
            tracker_counts=tracker_counts,
            limit=limit,
            freed=freed,
            sorted_by_seeds=bool(
                resolved_sort and resolved_sort[0] is TorrentSortField.SEEDS
            ),
            sorted_by_wasted=bool(
                resolved_sort and resolved_sort[0] is TorrentSortField.WASTED
            ),
            instances=instances,
        )
    if instances is None:
        rendering.print_unreported_wasted(selection.wasted_unreported)
    for name in unreported:
        rendering.print_unreported_wasted(True, name)
    if failed:
        raise typer.Exit(code=ExitCode.ERROR)
    if not filters.is_empty:
        exit_if_no_targeted_matches(len(selection.matched))


@torrents_app.command(
    name="stats",
    **with_examples(
        "qbit-ops torrents stats --all",
        "qbit-ops torrents stats --category linux --format json",
    ),
)
@error_boundary.catch_internal_errors
@fleet.reads_several
def show_torrent_stats(
    torrent_hash: StatsHashOption = None,
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: TrackerOption = [],  # noqa: B006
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
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    select_all: StatsAllOption = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
        ),
    ] = OutputFormat.table,
) -> None:
    """Report volume, transfer and time aggregates over a torrent selection.

    Read-only, and accepts every filter `torrents list` does, with the
    same semantics. Without any selector -- no filter, no `--hash`, no
    `--all` -- the report also carries qBittorrent's own all-time
    counters, which include torrents since deleted and cannot be
    filtered. Any selector drops that block rather than inviting a
    comparison between a filtered total and a global one. An empty
    selection is an answer, not an error: it exits 0.
    """
    validate_format_support("torrents_stats", output_format)
    request = _build_selection_request(
        torrent_hash=torrent_hash,
        category=category,
        state=state,
        tracker=tracker,
        completed=completed,
        incomplete=incomplete,
        active=active,
        inactive=inactive,
        stalled=stalled,
        errored=errored,
        exclude_category=exclude_category,
        tag=tag,
        tag_all=tag_all,
        exclude_tag=exclude_tag,
        save_path=save_path,
        exclude_save_path=exclude_save_path,
        name_contains=name_contains,
        exclude_name=exclude_name,
        name_regex=name_regex,
        exclude_state=exclude_state,
        exclude_tracker=exclude_tracker,
        no_tracker=no_tracker,
        tracker_health=tracker_health,
        unregistered=unregistered,
        not_hardlinked=not_hardlinked,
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
        select_all=select_all,
    )

    # Validated here, outside the boundary below, so a `ValueError` from
    # a defect can never be reported as bad operator input -- the same
    # split the bulk mutations use.
    try:
        validate_stats_request(request)
    except ValueError as error:
        error_boundary.fail(cli_message(error))

    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )

    def _read() -> TorrentStatsReport:
        try:
            with error_boundary.qbit_error_boundary():
                client = error_boundary.create_qbit_client()
                with _reading_progress(
                    request.requires_inspection, enabled
                ) as advance:
                    return collect_torrent_stats(
                        client, request, on_progress=advance
                    )
        except AmbiguousTorrentHashError as error:
            error_boundary.fail_ambiguous_hash(error)
        except HashListError as error:
            fail_selection(error)

    def _show(report: TorrentStatsReport) -> None:
        rendering.render_torrent_stats(report, output_format)
        rendering.print_unreported_wasted(report.wasted_unreported)

    exit_code = fleet.report_each(output_format, _read, _show)
    if exit_code:
        raise typer.Exit(code=exit_code)


@torrents_app.command(
    name="categories",
    **with_examples(
        "qbit-ops torrents categories",
        "qbit-ops torrents categories --format json",
    ),
)
@error_boundary.catch_internal_errors
@fleet.reads_several
def list_qbit_categories(
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
        ),
    ] = OutputFormat.table,
) -> None:
    """List torrent categories and usage counts."""
    validate_format_support("torrents_categories", output_format)
    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )

    def _read() -> dict[str, int]:
        with error_boundary.qbit_error_boundary():
            client = error_boundary.create_qbit_client()
            with rendering.transient_spinner(
                "Loading torrents...", enabled=enabled
            ):
                return list_category_usage(client)

    exit_code = fleet.report_each(
        output_format, _read, partial(_show_categories, output_format)
    )
    if exit_code:
        raise typer.Exit(code=exit_code)


def _show_categories(
    output_format: OutputFormat, category_usage: dict[str, int]
) -> None:
    payload = {
        "summary": {"categories": len(category_usage)},
        "categories": category_usage,
    }

    if output_format == OutputFormat.json:
        rendering.print_json_output(payload)
        return

    if output_format == OutputFormat.jsonl:
        rendering.print_jsonl_output(payload)
        return

    if output_format == OutputFormat.csv:
        rendering.print_csv_rows(
            ["category", "torrents"],
            [
                (category_name, str(torrent_count))
                for category_name, torrent_count in category_usage.items()
            ],
        )
        return

    if not category_usage:
        typer.echo("No categories found.")
        return

    rendering.print_table(
        "Categories",
        ["Category", "Torrents"],
        [
            [category_name, str(torrent_count)]
            for category_name, torrent_count in category_usage.items()
        ],
    )
    rendering.print_summary({"categories": len(category_usage)})


@torrents_app.command(
    name="inspect",
    **with_examples(
        "qbit-ops torrents inspect --hash"
        " 0123456789abcdef0123456789abcdef01234567",
        "qbit-ops torrents inspect --name-contains debian",
    ),
)
@error_boundary.catch_internal_errors
def inspect_qbit_torrent(
    torrent_hash: Annotated[
        list[str] | None,
        typer.Option(
            "--hash",
            help=(
                "Full infohash or unique leading prefix to inspect "
                "(case-insensitive)."
            ),
        ),
    ] = None,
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
    tracker: TrackerOption = [],  # noqa: B006
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
            metavar=format_metavar("torrents_inspect"),
        ),
    ] = OutputFormat.table,
) -> None:
    """Inspect torrents by hash or by filter.

    Exactly one selector: `--hash` for one torrent, or any combination
    of filters for every matching torrent. Filtered mode reports the
    same per-torrent detail as `--hash`: never a full announce URL; the
    table writes `<key>` for a part of a tracker host that looks like a
    key. To *find* a torrent by name first, use `torrents search` --
    read-only and ranked, but a cul-de-sac: it never doubles as a
    selector here or anywhere else.
    """
    validate_format_support("torrents_inspect", output_format)
    wanted_hash = one_hash_option(torrent_hash)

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
            tracker=tracker,
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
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

    selectors = [
        wanted_hash is not None,
        not filters.is_empty,
    ]
    if sum(selectors) != 1:
        error_boundary.fail(
            "Provide exactly one of --hash or one or more filters."
        )

    if not filters.is_empty:
        enabled = rendering.progress_enabled(
            output_format=output_format,
            interactive=rendering.is_interactive_terminal(),
        )
        with error_boundary.qbit_error_boundary():
            client = error_boundary.create_qbit_client()
            with rendering.transient_progress(
                "Inspecting torrents...", enabled=enabled
            ) as advance:
                report = inspect_filtered_torrents(
                    client, filters, on_progress=advance
                )
        wasted_unreported = report.pop("wasted_unreported", False)
        rendering.print_filtered_torrent_inspection(
            report,
            output_format,
            description=rendering.describe_shown_filter(filters),
        )
        rendering.print_unreported_wasted(wasted_unreported)
        exit_if_no_targeted_matches(report["summary"]["matched"])
        return

    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )
    try:
        with error_boundary.qbit_error_boundary():
            client = error_boundary.create_qbit_client()
            with rendering.transient_spinner(
                "Loading torrent...", enabled=enabled
            ):
                report = inspect_torrent(client, wanted_hash or "")
    except AmbiguousTorrentHashError as error:
        error_boundary.fail_ambiguous_hash(error)

    if report is None:
        if output_format == OutputFormat.json:
            rendering.print_json_output({"torrent": None, "hash": wanted_hash})
        elif output_format == OutputFormat.jsonl:
            rendering.print_jsonl_output({"torrent": None, "hash": wanted_hash})
        else:
            rendering.print_line(
                f"No torrent found for hash prefix: {wanted_hash}"
            )

        exit_if_no_targeted_matches(0)
        return

    if output_format == OutputFormat.json:
        rendering.print_json_output({"torrent": report})
        return

    if output_format == OutputFormat.jsonl:
        rendering.print_jsonl_output({"torrent": report})
        return

    rendering.print_torrent_details(report)


@torrents_app.command(
    name="search",
    **with_examples(
        "qbit-ops torrents search debian",
        "qbit-ops torrents search debian --limit 5 --verbose",
    ),
)
@error_boundary.catch_internal_errors
@fleet.reads_several
def search_qbit_torrents(
    query: Annotated[
        str,
        typer.Argument(
            help=(
                "Free-text query. Tolerant of case, accents, punctuation, "
                "word order and (in --mode fuzzy) typos. Never a mutation "
                "selector -- see `torrents pause --hash` and friends."
            )
        ),
    ],
    mode: Annotated[
        SearchMode,
        typer.Option(
            "--mode",
            help=(
                "Ladder ceiling: exact, contains, tokens, or fuzzy "
                "(default -- adds typo tolerance). Raising the mode only "
                "ever adds results, never reorders or drops one."
            ),
        ),
    ] = "fuzzy",
    limit: Annotated[
        int,
        typer.Option(
            "--limit", help="Maximum number of results. Use 0 for no limit."
        ),
    ] = 20,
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
    tracker: TrackerOption = [],  # noqa: B006
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            help="Output format.",
        ),
    ] = OutputFormat.table,
    verbose: Annotated[
        bool,
        typer.Option(
            "--verbose",
            help=(
                "Show each fuzzy match's similarity score. Table only -- "
                "never part of json/jsonl/csv, which never carry a "
                "numeric score."
            ),
        ),
    ] = False,
) -> None:
    """Search torrents by name, ranked -- read-only, never a selector.

    A filter narrows the corpus searched; it never widens it. The tracker
    filters (`--tracker`, `--exclude-tracker`, `--tracker-health`,
    `--unregistered`) are refused before any qBittorrent call -- use
    `torrents list` for those criteria instead.
    Costs exactly one `torrents_info()` regardless of corpus size. To
    act on a result, copy its hash and pass it to the mutating command
    you want (`torrents pause --hash ...`); `search` never produces a
    selector itself.
    """
    validate_format_support("torrents_search", output_format)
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
            tracker=tracker,
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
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
    names = selected_instances()

    def _read() -> SearchResults:
        try:
            with error_boundary.qbit_error_boundary():
                client = error_boundary.create_qbit_client()
                with rendering.transient_spinner(
                    "Loading torrents...", enabled=enabled
                ):
                    return search_torrents(
                        client,
                        query,
                        mode=mode,
                        # Several are ranked together, then limited.
                        limit=0 if names else limit,
                        filters=filters,
                    )
        except ValueError as error:
            # A refused query is refused once, not once per instance.
            error_boundary.fail(cli_message(error), ErrorCategory.INVALID_INPUT)

    instances = None
    failed: list[str] = []
    unreported: list[str] = []
    if not names:
        results = _read()
    else:
        answers, failed = fleet.gather(_read)
        if not answers:
            raise typer.Exit(code=ExitCode.ERROR)
        results = fleet.merged_search(answers, query, mode=mode, limit=limit)
        instances = fleet.answered(failed)
        unreported = [name for name, one in answers if one.wasted_unreported]

    rendering.print_search_results(
        results,
        output_format,
        mode=mode,
        limit=limit,
        verbose=verbose,
        instances=instances,
    )
    if instances is None:
        rendering.print_unreported_wasted(results.wasted_unreported)
    for name in unreported:
        rendering.print_unreported_wasted(True, name)
    if failed:
        raise typer.Exit(code=ExitCode.ERROR)
    exit_if_no_targeted_matches(results.matched)


@torrents_app.command(
    **with_examples(
        "qbit-ops torrents pause --category linux",
        "qbit-ops torrents pause --category linux --no-dry-run",
    )
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def pause(
    torrent_hash: PauseHashOption = None,
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: TrackerOption = [],  # noqa: B006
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
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    select_all: PauseAllOption = False,
    hashes_from: HashesFromOption = None,
    dry_run: DryRunOption = True,
    assume_yes: ListConfirmOption = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help="Output format.", metavar=_TABLE_JSON),
    ] = OutputFormat.table,
    verbose: VerboseOption = False,
) -> None:
    """Pause torrents matching a hash, one or more filters, or all."""
    _run_bulk_torrent_action(
        operation=MutationOperation.TORRENTS_PAUSE,
        action="pause",
        request=_build_selection_request(
            torrent_hash=torrent_hash,
            category=category,
            state=state,
            tracker=tracker,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            exclude_state=exclude_state,
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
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
            select_all=select_all,
            listed=read_hash_list(
                hashes_from, dry_run=dry_run, assume_yes=assume_yes
            ),
        ),
        dry_run=dry_run,
        assume_yes=assume_yes,
        verbose=verbose,
        output_format=output_format,
    )


@torrents_app.command(
    **with_examples(
        "qbit-ops torrents resume --errored",
        "qbit-ops torrents resume --errored --no-dry-run",
    )
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def resume(
    torrent_hash: ResumeHashOption = None,
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: TrackerOption = [],  # noqa: B006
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
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    select_all: ResumeAllOption = False,
    hashes_from: HashesFromOption = None,
    dry_run: DryRunOption = True,
    assume_yes: ListConfirmOption = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help="Output format.", metavar=_TABLE_JSON),
    ] = OutputFormat.table,
    verbose: VerboseOption = False,
) -> None:
    """Resume stopped or errored torrents matching a hash, filters, or all."""
    _run_bulk_torrent_action(
        operation=MutationOperation.TORRENTS_RESUME,
        action="resume",
        request=_build_selection_request(
            torrent_hash=torrent_hash,
            category=category,
            state=state,
            tracker=tracker,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            exclude_state=exclude_state,
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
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
            select_all=select_all,
            listed=read_hash_list(
                hashes_from, dry_run=dry_run, assume_yes=assume_yes
            ),
        ),
        dry_run=dry_run,
        assume_yes=assume_yes,
        verbose=verbose,
        output_format=output_format,
    )


@torrents_app.command(
    **with_examples(
        "qbit-ops torrents start --category linux",
        "qbit-ops torrents start --category linux --no-dry-run",
    )
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def start(
    torrent_hash: StartHashOption = None,
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: TrackerOption = [],  # noqa: B006
    completed: StartCompletedOption = False,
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
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    select_all: StartAllOption = False,
    hashes_from: HashesFromOption = None,
    dry_run: DryRunOption = True,
    assume_yes: ListConfirmOption = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help="Output format.", metavar=_TABLE_JSON),
    ] = OutputFormat.table,
    verbose: VerboseOption = False,
) -> None:
    """Start stopped or errored torrents matching a hash, filters, or all."""
    _run_bulk_torrent_action(
        operation=MutationOperation.TORRENTS_START,
        action="start",
        request=_build_selection_request(
            torrent_hash=torrent_hash,
            category=category,
            state=state,
            tracker=tracker,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            exclude_state=exclude_state,
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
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
            select_all=select_all,
            listed=read_hash_list(
                hashes_from, dry_run=dry_run, assume_yes=assume_yes
            ),
        ),
        dry_run=dry_run,
        assume_yes=assume_yes,
        verbose=verbose,
        output_format=output_format,
    )


@torrents_app.command(
    **with_examples(
        "qbit-ops torrents reannounce --tracker tracker.example",
        "qbit-ops torrents reannounce --tracker tracker.example --no-dry-run",
    )
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def reannounce(
    torrent_hash: ReannounceHashOption = None,
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: TrackerOption = [],  # noqa: B006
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
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    select_all: ReannounceAllOption = False,
    hashes_from: HashesFromOption = None,
    dry_run: DryRunOption = True,
    assume_yes: ListConfirmOption = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help="Output format.", metavar=_TABLE_JSON),
    ] = OutputFormat.table,
    verbose: VerboseOption = False,
) -> None:
    """Reannounce torrents matching a hash, one or more filters, or all."""
    _run_bulk_torrent_action(
        operation=MutationOperation.TORRENTS_REANNOUNCE,
        action="reannounce",
        request=_build_selection_request(
            torrent_hash=torrent_hash,
            category=category,
            state=state,
            tracker=tracker,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            exclude_state=exclude_state,
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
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
            select_all=select_all,
            listed=read_hash_list(
                hashes_from, dry_run=dry_run, assume_yes=assume_yes
            ),
        ),
        dry_run=dry_run,
        assume_yes=assume_yes,
        verbose=verbose,
        output_format=output_format,
    )


@torrents_app.command(
    **with_examples(
        "qbit-ops torrents delete --category linux --older-than 30d",
        "qbit-ops torrents delete --category linux --older-than 30d"
        " --no-dry-run",
    )
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def delete(
    torrent_hash: DeleteHashOption = None,
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: TrackerOption = [],  # noqa: B006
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
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    select_all: DeleteAllOption = False,
    hashes_from: HashesFromOption = None,
    with_data: Annotated[
        bool,
        typer.Option(
            "--with-data",
            help=(
                "Also delete the torrent's downloaded files. Without "
                "this, only the torrent is removed from qBittorrent; "
                "its data stays on disk. Files a torrent outside the "
                "selection uses, or may use, are kept."
            ),
        ),
    ] = False,
    delete_shared_files: Annotated[
        bool,
        typer.Option(
            "--delete-shared-files",
            help=(
                "With --with-data, also delete the files that torrents "
                "outside the selection use or may use. They lose them."
            ),
        ),
    ] = False,
    dry_run: DryRunOption = True,
    assume_yes: Annotated[
        bool,
        typer.Option("--yes", help="Skip confirmation for real execution."),
    ] = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help="Output format.", metavar=_TABLE_JSON),
    ] = OutputFormat.table,
    verbose: VerboseOption = False,
) -> None:
    """Permanently delete torrents matching a hash, one or more filters, or all.

    Irreversible. Never skipped as a no-op: every matched torrent is
    always a change, unlike pause/resume/start. `--with-data` also
    deletes the downloaded files -- omitted, the torrent is only
    removed from qBittorrent and its data stays on disk. Files a torrent
    outside the selection uses, or may use, are kept unless
    `--delete-shared-files`.
    """
    _run_bulk_torrent_action(
        operation=MutationOperation.TORRENTS_DELETE,
        action="delete",
        request=_build_selection_request(
            torrent_hash=torrent_hash,
            category=category,
            state=state,
            tracker=tracker,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            exclude_state=exclude_state,
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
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
            select_all=select_all,
            listed=read_hash_list(
                hashes_from, dry_run=dry_run, assume_yes=assume_yes
            ),
        ),
        dry_run=dry_run,
        assume_yes=assume_yes,
        verbose=verbose,
        output_format=output_format,
        delete_files=with_data,
        delete_shared_files=delete_shared_files,
    )


@category_app.command(
    name="set",
    **with_examples(
        "qbit-ops torrents category set linux --name-contains debian",
        "qbit-ops torrents category set linux --name-contains debian"
        " --no-dry-run",
    ),
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def category_set(
    category_name: Annotated[
        str,
        typer.Argument(help="Category name to assign to matched torrents."),
    ],
    create: Annotated[
        bool,
        typer.Option(
            "--create",
            help="Create the category first if it does not already exist.",
        ),
    ] = False,
    torrent_hash: CategorySetHashOption = None,
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: TrackerOption = [],  # noqa: B006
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
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    select_all: CategorySetAllOption = False,
    hashes_from: HashesFromOption = None,
    dry_run: DryRunOption = True,
    assume_yes: ListConfirmOption = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help="Output format.", metavar=_TABLE_JSON),
    ] = OutputFormat.table,
    verbose: VerboseOption = False,
) -> None:
    """Assign a category to torrents matching a hash, one or more filters,
    or all.

    The category must already exist -- refused before any mutation, in
    dry-run exactly as in real execution -- unless `--create` is given.
    """
    validated_category = validate_category_name(category_name)
    _run_bulk_torrent_action(
        operation=MutationOperation.TORRENTS_CATEGORY_SET,
        action="category_set",
        request=_build_selection_request(
            torrent_hash=torrent_hash,
            category=category,
            state=state,
            tracker=tracker,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            exclude_state=exclude_state,
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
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
            select_all=select_all,
            listed=read_hash_list(
                hashes_from, dry_run=dry_run, assume_yes=assume_yes
            ),
        ),
        dry_run=dry_run,
        assume_yes=assume_yes,
        verbose=verbose,
        output_format=output_format,
        category=validated_category,
        create_category=create,
    )


@category_app.command(
    name="clear",
    **with_examples(
        "qbit-ops torrents category clear --category linux",
        "qbit-ops torrents category clear --category linux --no-dry-run",
    ),
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def category_clear(
    torrent_hash: CategoryClearHashOption = None,
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: TrackerOption = [],  # noqa: B006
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
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    select_all: CategoryClearAllOption = False,
    hashes_from: HashesFromOption = None,
    dry_run: DryRunOption = True,
    assume_yes: ListConfirmOption = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help="Output format.", metavar=_TABLE_JSON),
    ] = OutputFormat.table,
    verbose: VerboseOption = False,
) -> None:
    """Clear the category from torrents matching a hash, one or more
    filters, or all."""
    _run_bulk_torrent_action(
        operation=MutationOperation.TORRENTS_CATEGORY_CLEAR,
        action="category_clear",
        request=_build_selection_request(
            torrent_hash=torrent_hash,
            category=category,
            state=state,
            tracker=tracker,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            exclude_state=exclude_state,
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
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
            select_all=select_all,
            listed=read_hash_list(
                hashes_from, dry_run=dry_run, assume_yes=assume_yes
            ),
        ),
        dry_run=dry_run,
        assume_yes=assume_yes,
        verbose=verbose,
        output_format=output_format,
    )


@tag_app.command(
    name="add",
    **with_examples(
        "qbit-ops torrents tag add keep --ratio-min 2",
        "qbit-ops torrents tag add keep --ratio-min 2 --no-dry-run",
    ),
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def tag_add(
    tag_names: Annotated[
        list[str],
        typer.Argument(help="Tag name(s) to add to matched torrents."),
    ],
    torrent_hash: TagAddHashOption = None,
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: TrackerOption = [],  # noqa: B006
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
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    select_all: TagAddAllOption = False,
    hashes_from: HashesFromOption = None,
    dry_run: DryRunOption = True,
    assume_yes: ListConfirmOption = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help="Output format.", metavar=_TABLE_JSON),
    ] = OutputFormat.table,
    verbose: VerboseOption = False,
) -> None:
    """Add one or more tags to torrents matching a hash, one or more
    filters, or all.

    Unlike `category set`, a tag is created implicitly by being applied
    -- qBittorrent's own behavior -- so there is no `--create` flag and
    no existence check.
    """
    validated_tags = validate_tag_names(tag_names)
    _run_bulk_torrent_action(
        operation=MutationOperation.TORRENTS_TAG_ADD,
        action="tag_add",
        request=_build_selection_request(
            torrent_hash=torrent_hash,
            category=category,
            state=state,
            tracker=tracker,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            exclude_state=exclude_state,
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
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
            select_all=select_all,
            listed=read_hash_list(
                hashes_from, dry_run=dry_run, assume_yes=assume_yes
            ),
        ),
        dry_run=dry_run,
        assume_yes=assume_yes,
        verbose=verbose,
        output_format=output_format,
        tags=validated_tags,
    )


@tag_app.command(
    name="remove",
    **with_examples(
        "qbit-ops torrents tag remove keep --category linux",
        "qbit-ops torrents tag remove keep --category linux --no-dry-run",
    ),
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def tag_remove(
    tag_names: Annotated[
        list[str],
        typer.Argument(help="Tag name(s) to remove from matched torrents."),
    ],
    torrent_hash: TagRemoveHashOption = None,
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: TrackerOption = [],  # noqa: B006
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
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    select_all: TagRemoveAllOption = False,
    hashes_from: HashesFromOption = None,
    dry_run: DryRunOption = True,
    assume_yes: ListConfirmOption = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help="Output format.", metavar=_TABLE_JSON),
    ] = OutputFormat.table,
    verbose: VerboseOption = False,
) -> None:
    """Remove one or more tags from torrents matching a hash, one or more
    filters, or all.

    A torrent not carrying a given tag is left alone; if none of the
    matched torrents carry any of the listed tags, the result is
    `NO_CHANGES`, not `NO_MATCH` -- the selection matched, there was
    just nothing to change.
    """
    validated_tags = validate_tag_names(tag_names)
    _run_bulk_torrent_action(
        operation=MutationOperation.TORRENTS_TAG_REMOVE,
        action="tag_remove",
        request=_build_selection_request(
            torrent_hash=torrent_hash,
            category=category,
            state=state,
            tracker=tracker,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            exclude_state=exclude_state,
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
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
            select_all=select_all,
            listed=read_hash_list(
                hashes_from, dry_run=dry_run, assume_yes=assume_yes
            ),
        ),
        dry_run=dry_run,
        assume_yes=assume_yes,
        verbose=verbose,
        output_format=output_format,
        tags=validated_tags,
    )


@torrents_app.command(
    **with_examples(
        "qbit-ops torrents throttle --up 1MiB --category linux",
        "qbit-ops torrents throttle --up 1MiB --category linux --no-dry-run",
    )
)
@error_boundary.catch_internal_errors
@fleet.changes_several
def throttle(
    down: DownloadLimitOption = None,
    up: UploadLimitOption = None,
    torrent_hash: ThrottleHashOption = None,
    category: CategoryOption = [],  # noqa: B006 - Typer requires a literal default to detect list options
    state: StateOption = [],  # noqa: B006
    tracker: TrackerOption = [],  # noqa: B006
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
    exclude_tracker: ExcludeTrackerOption = [],  # noqa: B006
    no_tracker: NoTrackerOption = False,
    tracker_health: TrackerHealthOption = [],  # noqa: B006
    unregistered: UnregisteredOption = False,
    not_hardlinked: NotHardlinkedOption = False,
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
    select_all: ThrottleAllOption = False,
    hashes_from: HashesFromOption = None,
    dry_run: DryRunOption = True,
    assume_yes: ListConfirmOption = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help="Output format.", metavar=_TABLE_JSON),
    ] = OutputFormat.table,
    verbose: VerboseOption = False,
) -> None:
    """Set per-torrent rate limits on torrents matching a hash, one or
    more filters, or all.

    `--down`/`--up` take a size with a unit (`500KB`, `1MiB/s`) or
    `unlimited` to remove the limit. A bare number is refused: `500`
    would be 500 bytes per second. Each direction is independent --
    leaving one out leaves that limit untouched.

    Nothing is remembered: `--down unlimited` removes a limit, it does
    not restore a previous one, so a torrent's own limit is lost if a
    library-wide throttle covers it.
    """
    download_limit, upload_limit = validate_rate_limits(down, up)
    _run_bulk_torrent_action(
        operation=MutationOperation.TORRENTS_THROTTLE,
        action="throttle",
        request=_build_selection_request(
            torrent_hash=torrent_hash,
            category=category,
            state=state,
            tracker=tracker,
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            exclude_category=exclude_category,
            tag=tag,
            tag_all=tag_all,
            exclude_tag=exclude_tag,
            save_path=save_path,
            exclude_save_path=exclude_save_path,
            name_contains=name_contains,
            exclude_name=exclude_name,
            name_regex=name_regex,
            exclude_state=exclude_state,
            exclude_tracker=exclude_tracker,
            no_tracker=no_tracker,
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=not_hardlinked,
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
            select_all=select_all,
            listed=read_hash_list(
                hashes_from, dry_run=dry_run, assume_yes=assume_yes
            ),
        ),
        dry_run=dry_run,
        assume_yes=assume_yes,
        verbose=verbose,
        output_format=output_format,
        download_limit=download_limit,
        upload_limit=upload_limit,
    )


@torrents_app.command(
    name="import",
    **with_examples(
        "qbit-ops torrents import ./torrents --category linux",
        "qbit-ops torrents import ./torrents --category linux --no-dry-run",
    ),
)
@error_boundary.catch_internal_errors
def import_torrents(
    source: Annotated[
        Path,
        typer.Argument(help="A .torrent file, a directory, or a .zip archive."),
    ],
    dry_run: DryRunOption = True,
    assume_yes: Annotated[
        bool,
        typer.Option("--yes", help="Skip confirmation for real execution."),
    ] = False,
    save_path: Annotated[
        str | None,
        typer.Option(
            "--save-path", help="Absolute save path of the imported torrents."
        ),
    ] = None,
    category: Annotated[
        str | None,
        typer.Option(
            "--category", help="Category to assign to imported torrents."
        ),
    ] = None,
    tags: Annotated[
        list[str],
        typer.Option("--tag", help="Tag to assign (repeatable)."),
    ] = [],  # noqa: B006
    start: Annotated[
        bool,
        typer.Option(
            "--start",
            help="Start torrents immediately instead of adding them paused.",
        ),
    ] = False,
    recursive: Annotated[
        bool,
        typer.Option(
            "--recursive",
            help="Recurse into subdirectories when SOURCE is a directory.",
        ),
    ] = False,
    skip_existing: Annotated[
        bool,
        typer.Option(
            "--skip-existing",
            help="Silence the already-present notice.",
        ),
    ] = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", help="Output format.", metavar=_TABLE_JSON),
    ] = OutputFormat.table,
) -> None:
    """Import .torrent files from a file, directory, or .zip archive.

    Torrents already present in qBittorrent are never re-sent, whether
    or not `--skip-existing` is given -- the flag only silences the
    notice about them. Added paused unless `--start` is given. A failed or
    refused torrent may still have reached qBittorrent: check
    `torrents list`.
    """
    validate_format_support("torrents_import", output_format)
    category, validated_tags = validate_added_with(save_path, category, tags)
    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )
    with error_boundary.qbit_error_boundary():
        client = error_boundary.create_qbit_client()
        try:
            with rendering.transient_spinner(
                "Scanning source and qBittorrent...", enabled=enabled
            ):
                plan = plan_torrent_import(client, source, recursive=recursive)
        except TorrentImportError as error:
            if names_an_address(str(source)):
                error_boundary.fail(
                    "The source is an address, not a file: 'torrents add' "
                    "takes an address."
                )
            error_boundary.fail(cli_message(error))

    result: TorrentImportResult | None = None

    def _apply() -> object:
        nonlocal result
        result = apply_torrent_import(
            client,
            plan,
            save_path=save_path,
            category=category,
            tags=validated_tags,
            paused=not start,
        )
        return result

    applied = run_mutation(
        operation=MutationOperation.TORRENTS_IMPORT,
        dry_run=dry_run,
        assume_yes=assume_yes,
        matched=len(plan.ready),
        has_changes=len(plan.ready) > 0,
        apply_fn=_apply,
        record=(client, plan),
        summary_rows=lambda status: rendering.import_summary_rows(
            plan,
            status=status,
            save_path=save_path,
            category=category,
            tags=validated_tags,
            paused=not start,
        ),
        confirmation_message=rendering.import_confirmation_message(plan),
        quiet=output_format == OutputFormat.json,
        incomplete=lambda: result is not None
        and bool(result.failed or result.pending_hashes),
    )

    if not skip_existing and plan.existing_hashes:
        rendering.print_existing_notice(len(plan.existing_hashes))

    if output_format == OutputFormat.json:
        fleet.emit_json(
            rendering.import_result_to_dict(
                plan, result, dry_run=not applied, source=str(source)
            )
        )
    else:
        rendering.print_import_outcome(result)

    exit_if_no_targeted_matches(len(plan.ready))

    if (
        result is not None and (result.failed or result.pending_hashes)
    ) or plan.invalid_entries:
        raise typer.Exit(code=ExitCode.ERROR)

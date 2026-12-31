"""Register the `peers` command."""

from typing import Annotated

import typer

from qbit_core.features.peers import (
    PeerBreakdown,
    PeerGrouping,
    collect_peer_breakdown,
)
from qbit_core.features.stats import validate_stats_request
from qbit_core.shared.selection import AmbiguousTorrentHashError, HashListError
from qbit_ops.cli import error_boundary, fleet, rendering
from qbit_ops.cli.commands._shared import fail_selection
from qbit_ops.cli.commands.torrents import _build_selection_request
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import OUTPUT, WHICH_TORRENTS, with_examples
from qbit_ops.cli.rendering import OutputFormat
from qbit_ops.cli.selector_options import (
    ActiveOption,
    ActiveWithinOption,
    CategoryOption,
    CompletedBeforeOption,
    CompletedOption,
    CompletedWithinOption,
    ErroredOption,
    ExcludeCategoryOption,
    ExcludeNameOption,
    ExcludeSavePathOption,
    ExcludeStateOption,
    ExcludeTagOption,
    ExcludeTrackerOption,
    InactiveForOption,
    InactiveOption,
    IncompleteOption,
    NameContainsOption,
    NameRegexOption,
    NewerThanOption,
    NotHardlinkedOption,
    NoTrackerOption,
    OlderThanOption,
    PrivateOption,
    ProgressMaxOption,
    ProgressMinOption,
    RatioMaxOption,
    RatioMinOption,
    SavePathOption,
    SeededForOption,
    SeedsMaxOption,
    SeedsMinOption,
    SizeMaxOption,
    SizeMinOption,
    StalledOption,
    StateOption,
    StatsHashOption,
    TagAllOption,
    TagOption,
    TrackerHealthOption,
    TrackerOption,
    UnregisteredOption,
    UploadedMaxOption,
    UploadedMinOption,
    WastedMinOption,
)
from qbit_ops.cli.validation import validate_format_support
from qbit_ops.cli.wording import cli_message

PeersAllOption = Annotated[
    bool,
    typer.Option(
        "--all",
        rich_help_panel=WHICH_TORRENTS,
        help="Read every torrent exchanging data.",
    ),
]


@error_boundary.catch_internal_errors
@fleet.reads_several
def show_peers(
    by: Annotated[
        PeerGrouping,
        typer.Option("--by", help="What the peers are grouped by."),
    ] = PeerGrouping.country,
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
    select_all: PeersAllOption = False,
    output_format: Annotated[
        OutputFormat,
        typer.Option(
            "--format",
            rich_help_panel=OUTPUT,
            help="Output format.",
        ),
    ] = OutputFormat.table,
) -> None:
    """Count the peers of the torrents exchanging data.

    Read-only, and accepts every filter `torrents list` does. Without a
    selector, the whole library is read. No peer address is shown.
    """
    validate_format_support("peers", output_format)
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
    # Validated outside the boundary, as `torrents stats` does.
    try:
        validate_stats_request(request)
    except ValueError as error:
        error_boundary.fail(cli_message(error))

    enabled = rendering.progress_enabled(
        output_format=output_format,
        interactive=rendering.is_interactive_terminal(),
    )

    def _read() -> PeerBreakdown:
        if request.requires_inspection:
            progress_cm = rendering.transient_progress(
                "Scanning torrent trackers...", enabled=enabled
            )
        else:
            progress_cm = rendering.transient_spinner(
                "Reading peers...", enabled=enabled
            )
        try:
            with error_boundary.qbit_error_boundary():
                client = error_boundary.create_qbit_client()
                with progress_cm as advance:
                    return collect_peer_breakdown(
                        client, request, by, on_progress=advance
                    )
        except AmbiguousTorrentHashError as error:
            error_boundary.fail_ambiguous_hash(error)
        except HashListError as error:
            fail_selection(error)

    def _show(report: PeerBreakdown) -> None:
        rendering.render_peer_breakdown(report, output_format)
        rendering.print_unreported_wasted(report.wasted_unreported)

    exit_code = fleet.report_each(output_format, _read, _show)
    if exit_code != ExitCode.SUCCESS:
        raise typer.Exit(code=exit_code)


def register(app: typer.Typer) -> None:
    """Register `peers` on the root application."""
    app.command(
        name="peers",
        **with_examples(
            "qbit-ops peers --by client",
            "qbit-ops peers --by source --category films --format json",
        ),
    )(show_peers)

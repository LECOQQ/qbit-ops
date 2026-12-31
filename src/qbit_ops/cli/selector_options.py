"""Declare the torrent-selector CLI options exactly once.

The `torrents` commands that select by filters, from `list` to the bulk
mutation commands, expose the same selector vocabulary. Every option has
one definition here, reused as an `Annotated` alias, so that help text,
flag spelling and ordering cannot drift between commands.

Only genuinely per-command wording stays per command: `--hash` and
`--all` name the action they perform, so they get one alias each, built
from a shared template where the wording allows it.

Also assembles those raw option values into one `TorrentFilter`
(`build_filter_from_options`): `qbit_core` parses them, and what stays
here is how a refusal reaches the terminal.

Consumed by every command group exposing a selector; kept apart from
them so a command module reads as a list of commands rather than a wall
of option declarations.
"""

from datetime import UTC, datetime
from typing import Annotated

import typer

from qbit_core.errors import ErrorCategory, InvalidInputError, RefusalCode
from qbit_core.features.torrents import (
    TRACKER_HEALTH_FILTER_VALUES,
    build_torrent_filter,
)
from qbit_core.shared.selection import (
    STATE_FILTER_VALUES,
    TorrentFilter,
    parse_selector_ranges,
)
from qbit_ops.cli import error_boundary, link_filter
from qbit_ops.cli.completion import complete_choices
from qbit_ops.cli.completion_live import complete_live_choices
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.help_text import (
    APPLY,
    BY_FILES,
    BY_NAME,
    BY_NUMBER,
    BY_STATE,
    BY_TIME,
    BY_TRACKER,
    OUTPUT,
    WHICH_TORRENTS,
    one_of,
)
from qbit_ops.cli.validation import (
    check_tracker_host,
    check_tracker_hosts,
)
from qbit_ops.cli.wording import cli_message

_HEALTH_VALUES = one_of(sorted(TRACKER_HEALTH_FILTER_VALUES))


def _hash_help(verb: str) -> str:
    """Build the `--hash` help text for one action."""
    return (
        f"{verb} this torrent: its hash, or the start of it. Repeat it for "
        "several."
    )


# --- shared filter options --------------------------------------------------

CategoryOption = Annotated[
    list[str],
    typer.Option(
        "--category",
        metavar="NAME",
        rich_help_panel=BY_NAME,
        help="Only this category, or 'uncategorized'.",
        autocompletion=complete_live_choices("categories"),
    ),
]
StateOption = Annotated[
    list[str],
    typer.Option(
        "--state",
        metavar="STATE",
        rich_help_panel=BY_STATE,
        help=f"Only this state: {one_of(sorted(STATE_FILTER_VALUES))}.",
        autocompletion=complete_choices(STATE_FILTER_VALUES),
    ),
]
TrackerOption = Annotated[
    list[str],
    typer.Option(
        "--tracker",
        metavar="HOST",
        rich_help_panel=BY_TRACKER,
        help="Only this tracker, as host[:port].",
        autocompletion=complete_live_choices("tracker_hosts"),
        callback=check_tracker_hosts,
    ),
]
# The `trackers` report commands take a single `--tracker` and apply it
# *after* aggregation, restricting the report rather than the selection.
# One declaration, so `trackers list` inherits `trackers status`'s
# arity and wording instead of imitating them.
ReportTrackerOption = Annotated[
    str | None,
    typer.Option(
        "--tracker",
        metavar="HOST",
        rich_help_panel=BY_TRACKER,
        help="Only this tracker, as host[:port].",
        autocompletion=complete_live_choices("tracker_hosts"),
        callback=check_tracker_host,
    ),
]
CompletedOption = Annotated[
    bool,
    typer.Option(
        "--completed",
        rich_help_panel=BY_STATE,
        help="Only finished downloads.",
    ),
]
IncompleteOption = Annotated[
    bool,
    typer.Option(
        "--incomplete",
        rich_help_panel=BY_STATE,
        help="Only unfinished downloads.",
    ),
]
ActiveOption = Annotated[
    bool,
    typer.Option(
        "--active",
        rich_help_panel=BY_STATE,
        help="Only torrents that are not stopped.",
    ),
]
InactiveOption = Annotated[
    bool,
    typer.Option(
        "--inactive",
        rich_help_panel=BY_STATE,
        help="Only stopped torrents.",
    ),
]
StalledOption = Annotated[
    bool,
    typer.Option(
        "--stalled",
        rich_help_panel=BY_STATE,
        help="Only stalled torrents.",
    ),
]
ErroredOption = Annotated[
    bool,
    typer.Option(
        "--errored",
        rich_help_panel=BY_STATE,
        help="Only torrents in error or with missing files.",
    ),
]

# --- shared mutation options ------------------------------------------------

DryRunOption = Annotated[
    bool,
    typer.Option(
        "--dry-run/--no-dry-run",
        show_default=False,
        rich_help_panel=APPLY,
        help="Preview only (default); --no-dry-run applies.",
    ),
]
YesOption = Annotated[
    bool,
    typer.Option(
        "--yes",
        rich_help_panel=APPLY,
        help="With --no-dry-run, apply without asking.",
    ),
]
VerboseOption = Annotated[
    bool,
    typer.Option(
        "--verbose",
        rich_help_panel=OUTPUT,
        help="Print impacted torrent details.",
    ),
]
HashesFromOption = Annotated[
    str | None,
    typer.Option(
        "--hashes-from",
        metavar="FILE",
        rich_help_panel=WHICH_TORRENTS,
        help=(
            "The torrents listed in this file, one hash per line; - for "
            "standard input."
        ),
    ),
]
# For `replace-passkey`, whose passkeys use standard input.
HashesFileOption = Annotated[
    str | None,
    typer.Option(
        "--hashes-from",
        metavar="FILE",
        rich_help_panel=WHICH_TORRENTS,
        help="The torrents listed in this file, one hash per line.",
    ),
]
# For the commands that otherwise never ask for confirmation.
ListConfirmOption = Annotated[
    bool,
    typer.Option(
        "--yes",
        rich_help_panel=APPLY,
        help="Needed with --no-dry-run for hashes read on standard input.",
    ),
]

# --- per-action options -----------------------------------------------------

PauseHashOption = Annotated[
    list[str] | None,
    typer.Option(
        "--hash",
        metavar="HASH",
        rich_help_panel=WHICH_TORRENTS,
        help=_hash_help("Pause"),
    ),
]
ResumeHashOption = Annotated[
    list[str] | None,
    typer.Option(
        "--hash",
        metavar="HASH",
        rich_help_panel=WHICH_TORRENTS,
        help=_hash_help("Resume"),
    ),
]
StartHashOption = Annotated[
    list[str] | None,
    typer.Option(
        "--hash",
        metavar="HASH",
        rich_help_panel=WHICH_TORRENTS,
        help=_hash_help("Start"),
    ),
]
ReannounceHashOption = Annotated[
    list[str] | None,
    typer.Option(
        "--hash",
        metavar="HASH",
        rich_help_panel=WHICH_TORRENTS,
        help=_hash_help("Reannounce"),
    ),
]
DeleteHashOption = Annotated[
    list[str] | None,
    typer.Option(
        "--hash",
        metavar="HASH",
        rich_help_panel=WHICH_TORRENTS,
        help=_hash_help("Delete"),
    ),
]
StatsHashOption = Annotated[
    list[str] | None,
    typer.Option(
        "--hash",
        metavar="HASH",
        rich_help_panel=WHICH_TORRENTS,
        help=_hash_help("Report on"),
    ),
]

PauseAllOption = Annotated[
    bool,
    typer.Option(
        "--all",
        rich_help_panel=WHICH_TORRENTS,
        help="Pause all torrents.",
    ),
]
ResumeAllOption = Annotated[
    bool,
    typer.Option(
        "--all",
        rich_help_panel=WHICH_TORRENTS,
        help="Resume all stopped or errored torrents.",
    ),
]
StartAllOption = Annotated[
    bool,
    typer.Option(
        "--all",
        rich_help_panel=WHICH_TORRENTS,
        help="Start all stopped or errored torrents.",
    ),
]
ReannounceAllOption = Annotated[
    bool,
    typer.Option(
        "--all",
        rich_help_panel=WHICH_TORRENTS,
        help="Reannounce all torrents.",
    ),
]
DeleteAllOption = Annotated[
    bool,
    typer.Option(
        "--all",
        rich_help_panel=WHICH_TORRENTS,
        help="Delete all torrents.",
    ),
]
StatsAllOption = Annotated[
    bool,
    typer.Option(
        "--all",
        rich_help_panel=WHICH_TORRENTS,
        help="Report on every torrent, without qBittorrent's all-time totals.",
    ),
]
CategorySetHashOption = Annotated[
    list[str] | None,
    typer.Option(
        "--hash",
        metavar="HASH",
        rich_help_panel=WHICH_TORRENTS,
        help=_hash_help("Set the category for"),
    ),
]
CategoryClearHashOption = Annotated[
    list[str] | None,
    typer.Option(
        "--hash",
        metavar="HASH",
        rich_help_panel=WHICH_TORRENTS,
        help=_hash_help("Clear the category for"),
    ),
]
TagAddHashOption = Annotated[
    list[str] | None,
    typer.Option(
        "--hash",
        metavar="HASH",
        rich_help_panel=WHICH_TORRENTS,
        help=_hash_help("Add the tag(s) to"),
    ),
]
TagRemoveHashOption = Annotated[
    list[str] | None,
    typer.Option(
        "--hash",
        metavar="HASH",
        rich_help_panel=WHICH_TORRENTS,
        help=_hash_help("Remove the tag(s) from"),
    ),
]
ThrottleHashOption = Annotated[
    list[str] | None,
    typer.Option(
        "--hash",
        metavar="HASH",
        rich_help_panel=WHICH_TORRENTS,
        help=_hash_help("Set the rate limit for"),
    ),
]

CategorySetAllOption = Annotated[
    bool,
    typer.Option(
        "--all",
        rich_help_panel=WHICH_TORRENTS,
        help="Set the category for all torrents.",
    ),
]
CategoryClearAllOption = Annotated[
    bool,
    typer.Option(
        "--all",
        rich_help_panel=WHICH_TORRENTS,
        help="Clear the category for all torrents.",
    ),
]
TagAddAllOption = Annotated[
    bool,
    typer.Option(
        "--all",
        rich_help_panel=WHICH_TORRENTS,
        help="Add the tag(s) to all torrents.",
    ),
]
TagRemoveAllOption = Annotated[
    bool,
    typer.Option(
        "--all",
        rich_help_panel=WHICH_TORRENTS,
        help="Remove the tag(s) from all torrents.",
    ),
]
ThrottleAllOption = Annotated[
    bool,
    typer.Option(
        "--all",
        rich_help_panel=WHICH_TORRENTS,
        help="Set the rate limit for all torrents.",
    ),
]


# --- rate limits ------------------------------------------------------------

# A unit is mandatory here, unlike the size filters: `--down 500` would
# be 500 bytes per second where the operator meant 500 KB/s. See
# `qbit_core.shared.parsers.parse_rate`.
_RATE_HELP = "%s limit, with its unit: 500KB, 1MiB or 'unlimited'."

DownloadLimitOption = Annotated[
    str | None,
    typer.Option("--down", metavar="RATE", help=_RATE_HELP % "Download"),
]
UploadLimitOption = Annotated[
    str | None,
    typer.Option("--up", metavar="RATE", help=_RATE_HELP % "Upload"),
]


# --- exclusions -------------------------------------------------------------

ExcludeCategoryOption = Annotated[
    list[str],
    typer.Option(
        "--exclude-category",
        metavar="NAME",
        rich_help_panel=BY_NAME,
        help="Leave out this category.",
        autocompletion=complete_live_choices("categories"),
    ),
]
ExcludeStateOption = Annotated[
    list[str],
    typer.Option(
        "--exclude-state",
        metavar="STATE",
        rich_help_panel=BY_STATE,
        help="Leave out this state.",
        autocompletion=complete_choices(STATE_FILTER_VALUES),
    ),
]

# --- tags -------------------------------------------------------------------

TagOption = Annotated[
    list[str],
    typer.Option(
        "--tag",
        metavar="TAG",
        rich_help_panel=BY_NAME,
        help="Only torrents with this tag.",
        autocompletion=complete_live_choices("tags"),
    ),
]
TagAllOption = Annotated[
    list[str],
    typer.Option(
        "--tag-all",
        metavar="TAG",
        rich_help_panel=BY_NAME,
        help="Only torrents with every tag you repeat.",
        autocompletion=complete_live_choices("tags"),
    ),
]
ExcludeTagOption = Annotated[
    list[str],
    typer.Option(
        "--exclude-tag",
        metavar="TAG",
        rich_help_panel=BY_NAME,
        help="Leave out torrents with this tag.",
        autocompletion=complete_live_choices("tags"),
    ),
]

# --- storage ----------------------------------------------------------------

SavePathOption = Annotated[
    list[str],
    typer.Option(
        "--save-path",
        metavar="PATH",
        rich_help_panel=BY_NAME,
        help="Only this folder and those below.",
    ),
]
ExcludeSavePathOption = Annotated[
    list[str],
    typer.Option(
        "--exclude-save-path",
        metavar="PATH",
        rich_help_panel=BY_NAME,
        help="Leave out this folder and those below.",
    ),
]

# --- name -------------------------------------------------------------------

NameContainsOption = Annotated[
    list[str],
    typer.Option(
        "--name-contains",
        metavar="TEXT",
        rich_help_panel=BY_NAME,
        help="Only names with this text, in any case.",
    ),
]
ExcludeNameOption = Annotated[
    list[str],
    typer.Option(
        "--exclude-name",
        metavar="TEXT",
        rich_help_panel=BY_NAME,
        help="Leave out names with this text.",
    ),
]
NameRegexOption = Annotated[
    str | None,
    typer.Option(
        "--name-regex",
        metavar="REGEX",
        rich_help_panel=BY_NAME,
        help="Only names it matches; (?i) ignores case.",
    ),
]

# --- trackers ---------------------------------------------------------------

ExcludeTrackerOption = Annotated[
    list[str],
    typer.Option(
        "--exclude-tracker",
        metavar="HOST",
        rich_help_panel=BY_TRACKER,
        help="Leave out torrents of this tracker.",
        autocompletion=complete_live_choices("tracker_hosts"),
        callback=check_tracker_hosts,
    ),
]
NoTrackerOption = Annotated[
    bool,
    typer.Option(
        "--no-tracker",
        rich_help_panel=BY_TRACKER,
        help="Only torrents with no tracker.",
    ),
]
TrackerHealthOption = Annotated[
    list[str],
    typer.Option(
        "--tracker-health",
        metavar="HEALTH",
        rich_help_panel=BY_TRACKER,
        help=f"Only this health: {_HEALTH_VALUES}.",
        autocompletion=complete_choices(TRACKER_HEALTH_FILTER_VALUES),
    ),
]
UnregisteredOption = Annotated[
    bool,
    typer.Option(
        "--unregistered",
        rich_help_panel=BY_TRACKER,
        help=(
            "Only torrents their trackers no longer register; with "
            "--tracker, that one alone is judged, and another may still work."
        ),
    ),
]
NotHardlinkedOption = Annotated[
    bool,
    typer.Option(
        "--not-hardlinked",
        rich_help_panel=BY_FILES,
        help=(
            "Only torrents with no hardlink outside your torrents, as read "
            "on this machine."
        ),
    ),
]

# --- privacy ----------------------------------------------------------------

PrivateOption = Annotated[
    bool | None,
    typer.Option(
        "--private/--public",
        rich_help_panel=BY_TRACKER,
        help="Only private, or only public (qBittorrent 5.0+).",
    ),
]

# --- bounded measures -------------------------------------------------------

RatioMinOption = Annotated[
    str | None,
    typer.Option(
        "--ratio-min",
        metavar="RATIO",
        rich_help_panel=BY_NUMBER,
        help="At least this share ratio.",
    ),
]
RatioMaxOption = Annotated[
    str | None,
    typer.Option(
        "--ratio-max",
        metavar="RATIO",
        rich_help_panel=BY_NUMBER,
        help="At most this share ratio.",
    ),
]
SizeMinOption = Annotated[
    str | None,
    typer.Option(
        "--size-min",
        metavar="SIZE",
        rich_help_panel=BY_NUMBER,
        help="At least this size, such as 500MB or 4GiB.",
    ),
]
SizeMaxOption = Annotated[
    str | None,
    typer.Option(
        "--size-max",
        metavar="SIZE",
        rich_help_panel=BY_NUMBER,
        help="At most this size.",
    ),
]
ProgressMinOption = Annotated[
    str | None,
    typer.Option(
        "--progress-min",
        metavar="PERCENT",
        rich_help_panel=BY_NUMBER,
        help="At least this progress, such as 95% or 0.95.",
    ),
]
ProgressMaxOption = Annotated[
    str | None,
    typer.Option(
        "--progress-max",
        metavar="PERCENT",
        rich_help_panel=BY_NUMBER,
        help="At most this progress.",
    ),
]
UploadedMinOption = Annotated[
    str | None,
    typer.Option(
        "--uploaded-min",
        metavar="SIZE",
        rich_help_panel=BY_NUMBER,
        help="At least this much uploaded.",
    ),
]
UploadedMaxOption = Annotated[
    str | None,
    typer.Option(
        "--uploaded-max",
        metavar="SIZE",
        rich_help_panel=BY_NUMBER,
        help="At most this much uploaded.",
    ),
]
SeededForOption = Annotated[
    str | None,
    typer.Option(
        "--seeded-for",
        metavar="TIME",
        rich_help_panel=BY_TIME,
        help="Seeded for this long or more, such as 12h.",
    ),
]
SeedsMinOption = Annotated[
    str | None,
    typer.Option(
        "--seeds-min",
        metavar="N",
        rich_help_panel=BY_NUMBER,
        help="At least N seeders, as trackers last told.",
    ),
]
SeedsMaxOption = Annotated[
    str | None,
    typer.Option(
        "--seeds-max",
        metavar="N",
        rich_help_panel=BY_NUMBER,
        help="At most N seeders, as trackers last told.",
    ),
]
WastedMinOption = Annotated[
    str | None,
    typer.Option(
        "--wasted-min",
        metavar="SIZE",
        rich_help_panel=BY_NUMBER,
        help="At least this much wasted (qBittorrent 5.2+).",
    ),
]
OlderThanOption = Annotated[
    str | None,
    typer.Option(
        "--older-than",
        metavar="TIME",
        rich_help_panel=BY_TIME,
        help="Added longer ago than this, such as 30d.",
    ),
]
CompletedBeforeOption = Annotated[
    str | None,
    typer.Option(
        "--completed-before",
        metavar="TIME",
        rich_help_panel=BY_TIME,
        help="Finished longer ago than this.",
    ),
]
CompletedWithinOption = Annotated[
    str | None,
    typer.Option(
        "--completed-within",
        metavar="TIME",
        rich_help_panel=BY_TIME,
        help="Finished more recently than this.",
    ),
]
InactiveForOption = Annotated[
    str | None,
    typer.Option(
        "--inactive-for",
        metavar="TIME",
        rich_help_panel=BY_TIME,
        help="Moved no data for at least this long.",
    ),
]
ActiveWithinOption = Annotated[
    str | None,
    typer.Option(
        "--active-within",
        metavar="TIME",
        rich_help_panel=BY_TIME,
        help="Moved data within this time.",
    ),
]
NewerThanOption = Annotated[
    str | None,
    typer.Option(
        "--newer-than",
        metavar="TIME",
        rich_help_panel=BY_TIME,
        help="Added more recently than this.",
    ),
]


def build_filter_from_options(
    *,
    category: list[str] = [],  # noqa: B006 - mirrors the Typer option shape
    exclude_category: list[str] = [],  # noqa: B006
    tag: list[str] = [],  # noqa: B006
    tag_all: list[str] = [],  # noqa: B006
    exclude_tag: list[str] = [],  # noqa: B006
    save_path: list[str] = [],  # noqa: B006
    exclude_save_path: list[str] = [],  # noqa: B006
    name_contains: list[str] = [],  # noqa: B006
    exclude_name: list[str] = [],  # noqa: B006
    name_regex: str | None = None,
    state: list[str] = [],  # noqa: B006
    exclude_state: list[str] = [],  # noqa: B006
    tracker: list[str] = [],  # noqa: B006
    exclude_tracker: list[str] = [],  # noqa: B006
    no_tracker: bool = False,
    tracker_health: list[str] = [],  # noqa: B006
    unregistered: bool = False,
    not_hardlinked: bool = False,
    completed: bool = False,
    incomplete: bool = False,
    active: bool = False,
    inactive: bool = False,
    stalled: bool = False,
    errored: bool = False,
    private: bool | None = None,
    ratio_min: str | None = None,
    ratio_max: str | None = None,
    size_min: str | None = None,
    size_max: str | None = None,
    progress_min: str | None = None,
    progress_max: str | None = None,
    uploaded_min: str | None = None,
    uploaded_max: str | None = None,
    seeded_for: str | None = None,
    seeds_min: str | None = None,
    seeds_max: str | None = None,
    wasted_min: str | None = None,
    older_than: str | None = None,
    newer_than: str | None = None,
    completed_before: str | None = None,
    completed_within: str | None = None,
    inactive_for: str | None = None,
    active_within: str | None = None,
    now: datetime | None = None,
) -> TorrentFilter:
    """Parse raw option values and assemble one validated `TorrentFilter`.

    Raises `InvalidInputError` (a `ValueError`) on any unparsable value
    or contradictory combination, always before a qBittorrent call. A
    value out of range exits as a usage error instead.

    `now` is injectable so a test can pin the moment `--older-than`
    resolves against; production always passes the real clock.
    """
    moment = now or datetime.now(tz=UTC)

    try:
        return build_torrent_filter(
            categories=category,
            categories_excluded=exclude_category,
            tags_any=tag,
            tags_all=tag_all,
            tags_excluded=exclude_tag,
            save_paths=save_path,
            save_paths_excluded=exclude_save_path,
            name_contains=name_contains,
            name_excluded=exclude_name,
            name_regex=name_regex,
            states=state,
            states_excluded=exclude_state,
            trackers=tracker,
            trackers_excluded=exclude_tracker,
            has_trackers=False if no_tracker else None,
            tracker_health=tracker_health,
            unregistered=unregistered,
            not_hardlinked=(
                link_filter.not_hardlinked() if not_hardlinked else None
            ),
            completed=completed,
            incomplete=incomplete,
            active=active,
            inactive=inactive,
            stalled=stalled,
            errored=errored,
            private=private,
            **parse_selector_ranges(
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
                now=moment,
            ),
        )
    except OverflowError as error:
        error_boundary.fail(
            str(error),
            ErrorCategory.INVALID_INPUT,
            exit_code=ExitCode.INVALID_USAGE,
        )
    except InvalidInputError as error:
        if error.code is not RefusalCode.BLANK_TEXT:
            raise
        error_boundary.fail(
            cli_message(error),
            ErrorCategory.INVALID_INPUT,
            exit_code=ExitCode.INVALID_USAGE,
        )

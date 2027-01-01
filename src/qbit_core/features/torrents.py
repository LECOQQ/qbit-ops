"""List and select qBittorrent torrents.

Turns the pure SELECT stage (`qbit_core.shared.selection`) into
client-facing use cases: fetching torrents, resolving a
`SelectionRequest` against them, and planning/applying bulk actions.
"""

import re
from collections.abc import (
    Callable,
    Collection,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, replace
from datetime import datetime
from difflib import get_close_matches
from enum import StrEnum
from typing import Any, Literal, assert_never

from qbit_core.errors import InvalidInputError, RefusalCode, require_non_blank
from qbit_core.features.category_moves import (
    CategoryMoves,
    judge_category_moves,
)
from qbit_core.features.link_filter import NoFileFoundError, NotHardlinked
from qbit_core.features.shared_files import (
    DeleteFilesReport,
    judge_delete_files,
)
from qbit_core.features.trackers import (
    SafeTrackerIdentity,
    TrackerHealth,
    _read_tracker_url,
    classify_raw_tracker_status,
    compute_tracker_aggregate_health,
    describe_tracker_url,
    has_tracker_host,
    is_link,
    normalize_tracker_host,
    tracker_message_sanitizer,
)
from qbit_core.features.unregistered import are_unregistered
from qbit_core.qbit.client import (
    failed_change_text,
    failure_text,
    send_once,
    went_unanswered,
)
from qbit_core.qbit.fields import (
    get_active_tracker_urls,
    get_field_as_float,
    get_field_as_int,
    get_field_as_string,
    get_field_as_tag_list,
    get_raw_tracker_status,
    is_disabled_tracker,
    is_pseudo_tracker_marker,
    pseudo_tracker_label,
)
from qbit_core.qbit.protocols import QbitBulkTorrentMutator
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.inspection import (
    has_seed_report,
    read_trackers_with_discovery,
    select_and_inspect,
)
from qbit_core.shared.search import (
    SearchMode,
    SearchResults,
    search_snapshots,
    validate_search_query,
)
from qbit_core.shared.selection import (
    EMPTY_TORRENT_FILTER,
    STATE_FILTER_VALUES,
    TRACKER_DATA_FILTER_FIELDS,
    InvalidTorrentSelectorError,
    ListedHash,
    Range,
    Selection,
    SelectionRequest,
    TagCriterion,
    TorrentFilter,
    TorrentNotFoundError,
    format_category_label,
    matches_cheap_filters,
    normalize_tags,
    normalize_tokens,
    resolve_torrent_hash,
    select_from_items,
    torrent_filter_to_dict,
    validate_selection_request,
    validate_torrent_filter,
    whole_hash,
    without_inspection_criteria,
)
from qbit_core.shared.torrent_states import (
    TorrentSnapshot,
    TorrentStateGroup,
    build_torrent_snapshot,
    is_errored_state,
    is_stopped_state,
)

__all__ = [
    "BulkHashActionResult",
    "BulkTorrentActionPlan",
    "BulkTorrentChange",
    "CategoryNotFoundError",
    "HashActionOutcome",
    "HashActionStatus",
    "LinksChangedError",
    "NO_RATE_LIMIT_MESSAGE",
    "NO_TAG_NAME_MESSAGE",
    "PartialDeleteError",
    "TRACKER_HEALTH_FILTER_VALUES",
    "TorrentBulkAction",
    "apply_bulk_torrent_action",
    "build_bulk_action_plan_from_snapshot",
    "build_torrent_filter",
    "compute_torrent_tracker_health",
    "find_torrent",
    "get_peer_discovery_details",
    "get_safe_tracker_details",
    "inspect_filtered_torrents",
    "inspect_torrent",
    "known_categories",
    "known_tags",
    "list_category_usage",
    "list_torrent_snapshots",
    "pause_torrents_by_hash",
    "plan_bulk_torrent_action",
    "read_categories",
    "read_torrent_items",
    "read_torrent_trackers",
    "resolve_category_availability",
    "resume_torrents_by_hash",
    "search_torrents",
    "select_torrents",
    "select_torrents_from_items",
    "with_category_moves",
]

TorrentBulkAction = Literal[
    "pause",
    "resume",
    "start",
    "reannounce",
    "delete",
    "category_set",
    "category_clear",
    "tag_add",
    "tag_remove",
    "throttle",
]

# The public `--tracker-health` vocabulary: exactly the verdicts
# `compute_torrent_tracker_health` can produce for one torrent.
# UNAVAILABLE is excluded because it is not one of them -- it only ever
# describes a whole `trackers status` report whose collection failed,
# never a single torrent.
TRACKER_HEALTH_FILTER_VALUES: frozenset[TrackerHealth] = frozenset(
    TrackerHealth
) - {TrackerHealth.UNAVAILABLE}

# Refusals of a mutation's arguments, worded once for every surface.
NO_TAG_NAME_MESSAGE = "Provide at least one non-blank tag name."
NO_RATE_LIMIT_MESSAGE = (
    "Name at least one direction. Use 'unlimited' to remove a limit."
)

_CATEGORY_ACTIONS = ("category_set", "category_clear")

_WHOLE_HASH = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")

# Shared unbounded defaults. `Range` is frozen, so one instance per type
# is safe to share -- and it keeps a constructor call out of the
# argument defaults below.
_UNBOUNDED_FLOAT: Range[float] = Range()
_UNBOUNDED_INT: Range[int] = Range()
_UNBOUNDED_TIME: Range[datetime] = Range()


def build_torrent_filter(
    *,
    categories: Sequence[str] = (),
    categories_excluded: Sequence[str] = (),
    tags_any: Sequence[str] = (),
    tags_all: Sequence[str] = (),
    tags_excluded: Sequence[str] = (),
    save_paths: Sequence[str] = (),
    save_paths_excluded: Sequence[str] = (),
    name_contains: Sequence[str] = (),
    name_excluded: Sequence[str] = (),
    name_regex: str | None = None,
    states: Sequence[str] = (),
    states_excluded: Sequence[str] = (),
    trackers: Sequence[str] = (),
    trackers_excluded: Sequence[str] = (),
    has_trackers: bool | None = None,
    tracker_health: Sequence[str] = (),
    unregistered: bool = False,
    completed: bool = False,
    incomplete: bool = False,
    active: bool = False,
    inactive: bool = False,
    stalled: bool = False,
    errored: bool = False,
    private: bool | None = None,
    ratio: Range[float] = _UNBOUNDED_FLOAT,
    size: Range[int] = _UNBOUNDED_INT,
    progress: Range[float] = _UNBOUNDED_FLOAT,
    uploaded: Range[int] = _UNBOUNDED_INT,
    seeding_time: Range[int] = _UNBOUNDED_INT,
    swarm_seeds: Range[int] = _UNBOUNDED_INT,
    wasted: Range[int] = _UNBOUNDED_INT,
    added: Range[datetime] = _UNBOUNDED_TIME,
    completed_at: Range[datetime] = _UNBOUNDED_TIME,
    last_activity: Range[datetime] = _UNBOUNDED_TIME,
    not_hardlinked: NotHardlinked | None = None,
) -> TorrentFilter:
    """Validate and build a `TorrentFilter` from raw CLI-style inputs.

    The single validated construction point: it normalizes the token
    vocabularies (categories, states, tracker host), then hands the
    assembled filter to `validate_torrent_filter` for every
    cross-family contradiction. Callers therefore never have to
    remember to validate separately.

    Bounded families arrive as `Range` objects holding resolved values.
    """
    for first, second, both in (
        ("completed", "incomplete", completed and incomplete),
        ("active", "inactive", active and inactive),
    ):
        if both:
            raise InvalidInputError(
                f"A torrent filter cannot ask for both {first} and {second} "
                "torrents.",
                code=RefusalCode.EXCLUSIVE_CRITERIA,
                first=first,
                second=second,
            )

    # `normalize_tokens` drops a blank, which would widen the selection.
    for criterion, texts in (
        ("category", categories),
        ("exclude-category", categories_excluded),
        ("tag", tags_any),
        ("tag-all", tags_all),
        ("exclude-tag", tags_excluded),
        ("save-path", save_paths),
        ("exclude-save-path", save_paths_excluded),
        ("name-contains", name_contains),
        ("exclude-name", name_excluded),
        ("name-regex", () if name_regex is None else (name_regex,)),
    ):
        kept = normalize_tags if "tag" in criterion else normalize_tokens
        if any(not kept((text,)) for text in texts):
            raise InvalidInputError(
                f"The {criterion} filter was given an empty text.",
                code=RefusalCode.BLANK_TEXT,
                criterion=criterion,
            )
        names = criterion.endswith(("category", "tag", "tag-all"))
        if names and any(map(is_link, kept(texts))):
            raise InvalidInputError(
                f"The {criterion} filter was given a link.",
                code=RefusalCode.LINK_AS_NAME,
                criterion=criterion,
            )

    filters = TorrentFilter(
        categories=normalize_tokens(categories),
        categories_excluded=normalize_tokens(categories_excluded),
        tags=TagCriterion(
            any_of=normalize_tags(tags_any),
            all_of=normalize_tags(tags_all),
            none_of=normalize_tags(tags_excluded),
        ),
        save_path_prefixes=normalize_tokens(save_paths),
        save_paths_excluded=normalize_tokens(save_paths_excluded),
        name_contains=normalize_tokens(name_contains),
        name_excluded=normalize_tokens(name_excluded),
        name_regex=name_regex,
        states=_normalize_states(states, excluded=False),
        states_excluded=_normalize_states(states_excluded, excluded=True),
        trackers=tuple(
            dict.fromkeys(
                _normalize_tracker_host_filter(wanted, excluded=False)
                for wanted in trackers
            )
        ),
        trackers_excluded=tuple(
            dict.fromkeys(
                _normalize_tracker_host_filter(unwanted, excluded=True)
                for unwanted in trackers_excluded
            )
        ),
        has_trackers=has_trackers,
        tracker_health=_normalize_tracker_health(tracker_health),
        unregistered=unregistered,
        completed=True if completed else (False if incomplete else None),
        active=True if active else (False if inactive else None),
        stalled=True if stalled else None,
        errored=True if errored else None,
        private=private,
        ratio=ratio,
        size=size,
        progress=progress,
        uploaded=uploaded,
        seeding_time=seeding_time,
        swarm_seeds=swarm_seeds,
        wasted=wasted,
        added=added,
        completed_at=completed_at,
        last_activity=last_activity,
        not_hardlinked=not_hardlinked,
    )
    validate_torrent_filter(filters)
    return filters


def _normalize_states(
    states: Sequence[str], *, excluded: bool
) -> tuple[TorrentStateGroup, ...]:
    """Validate state tokens against the one public vocabulary."""
    normalized: list[TorrentStateGroup] = []
    for state in states:
        candidate = state.strip().lower()
        if candidate not in STATE_FILTER_VALUES:
            supported = ", ".join(sorted(STATE_FILTER_VALUES))
            kind = "excluded torrent state" if excluded else "torrent state"
            raise InvalidInputError(
                f"Unknown {kind} '{state}'. Supported values: {supported}.",
                code=RefusalCode.UNKNOWN_STATE,
                value=state,
                excluded=excluded,
                supported=supported,
            )
        if candidate not in normalized:
            normalized.append(candidate)  # type: ignore[arg-type]
    return tuple(normalized)


def _normalize_tracker_health(values: Sequence[str]) -> tuple[str, ...]:
    """Validate health tokens against the one per-torrent vocabulary.

    Rejects `unavailable` like any other unsupported value, and before
    any qBittorrent call: it names a whole report whose collection
    failed, so no torrent can ever carry it.
    """
    supported = {health.value for health in TRACKER_HEALTH_FILTER_VALUES}
    normalized: list[str] = []
    for value in values:
        candidate = value.strip().lower()
        if candidate not in supported:
            listed = ", ".join(sorted(supported))
            raise InvalidInputError(
                f"Unknown tracker health '{value}'. Supported values: "
                f"{listed}.",
                code=RefusalCode.UNKNOWN_TRACKER_HEALTH,
                value=value,
                supported=listed,
            )
        if candidate not in normalized:
            normalized.append(candidate)
    return tuple(normalized)


def _normalize_tracker_host_filter(value: str, *, excluded: bool) -> str:
    """Reduce one tracker filter value to a bare `host[:port]`.

    Accepting a full announce URL is a convenience, but only its host
    and port survive -- which also keeps a passkey in its path or query
    out of the filter, and of every summary built from it.
    """
    normalized = normalize_tracker_host(value)
    if normalized == "":
        kind = "excluded tracker" if excluded else "tracker to match"
        raise InvalidInputError(
            f"The {kind} must not be empty or whitespace-only.",
            code=RefusalCode.BLANK_TRACKER,
            excluded=excluded,
        )
    return normalized


def select_torrents(
    client: Any,
    filters: TorrentFilter,
    on_progress: Callable[[int, int], None] | None = None,
) -> tuple[Selection, dict[str, int] | None]:
    """Select torrents by structured filter criteria.

    Loads once via `torrents_info()` and applies every cheap filter
    first. A tracker filter or a seeder bound reads the trackers from that
    same call (`select_and_inspect`), with one `torrents_trackers()` per
    surviving candidate only on a server that does not embed them.
    `on_progress` reports real progress over the candidates.

    Returns the selection plus, when the INSPECT stage ran, the active
    tracker count per infohash. `None` means no inspection happened at
    all -- never confuse it with an empty mapping, which would mean
    "inspected, nothing found".
    """
    if not filters.requires_inspection:
        all_torrents = list(client.torrents_info())
        selection = select_torrents_from_items(all_torrents, filters)
        if on_progress is not None:
            on_progress(selection.scanned, selection.scanned)
        return selection, None

    # SELECT on the cheap criteria first, INSPECT only the survivors:
    # this ordering is what bounds the per-torrent fallback. The disk is
    # read last, so that the unread count is over what matches the rest.
    recorder = _ListingRecorder(client)
    inspection = select_and_inspect(
        recorder,
        SelectionRequest(
            filters=replace(
                without_inspection_criteria(filters), not_hardlinked=None
            )
        ),
        on_progress=on_progress,
    )

    matched = [
        torrent
        for torrent in inspection.torrents
        if _matches_tracker_hosts(list(torrent.active_tracker_urls), filters)
        and matches_tracker_health(
            filters,
            torrent.raw_trackers,
            lookup_failed=torrent.lookup_failed,
        )
    ]
    if filters.not_hardlinked is not None:
        unlinked = set(
            filters.not_hardlinked(
                recorder.listing,
                [torrent.snapshot.hash for torrent in matched],
            )
        )
        matched = [t for t in matched if t.snapshot.hash in unlinked]

    return (
        Selection(
            scanned=inspection.selection.scanned,
            matched=tuple(torrent.snapshot for torrent in matched),
            request=SelectionRequest(filters=filters),
            wasted_unreported=inspection.selection.wasted_unreported,
            unknown_figures=inspection.selection.unknown_figures,
        ),
        {torrent.snapshot.hash: torrent.tracker_count for torrent in matched},
    )


def _matches_tracker_hosts(
    active_tracker_urls: list[str], filters: TorrentFilter
) -> bool:
    """Apply the tracker-host criteria to one inspected torrent.

    Runs after INSPECT, in memory: `has_tracker_host` interprets a
    tracker URL, which is feature knowledge the shared stages
    deliberately do not carry.
    """
    if filters.trackers and not any(
        has_tracker_host(active_tracker_urls, wanted)
        for wanted in filters.trackers
    ):
        return False

    return not any(
        has_tracker_host(active_tracker_urls, excluded)
        for excluded in filters.trackers_excluded
    )


def compute_torrent_tracker_health(
    endpoints: Sequence[dict[str, Any]] | None,
) -> TrackerHealth | None:
    """Aggregate one torrent's own endpoints into a single verdict.

    `endpoints` is the structural view `get_safe_tracker_details`
    returns -- disabled endpoints included, since the operator disabled
    one rather than removing it. `None` means tracker data could not be
    collected; an empty sequence means it was, and the torrent reported
    no endpoint. Both yield `None`: with no usable observation there is
    no verdict, and a non-answer must never select a torrent.

    The single verdict path. `explain torrent` and the
    `--tracker-health` filter both call this, over the same endpoint
    set, so what an operator filters on and what `explain` reports can
    never disagree.
    """
    if not endpoints:
        return None

    counts: dict[TrackerHealth, int] = {health: 0 for health in TrackerHealth}
    for endpoint in endpoints:
        # Dispatch on `health` alone, never on `enabled`, which is
        # `None` for an unclassifiable status and would miscount an
        # unknown endpoint as disabled.
        counts[TrackerHealth(endpoint["health"])] += 1

    return compute_tracker_aggregate_health(
        healthy=counts[TrackerHealth.HEALTHY],
        warning=counts[TrackerHealth.WARNING],
        critical=counts[TrackerHealth.CRITICAL],
        disabled=counts[TrackerHealth.DISABLED],
        unknown=counts[TrackerHealth.UNKNOWN],
    )


def matches_tracker_health(
    filters: TorrentFilter,
    raw_trackers: Any,
    *,
    lookup_failed: bool = False,
) -> bool:
    """Apply the criteria on tracker answers to one inspected torrent.

    Runs after INSPECT, in memory: the report a seeder bound needs,
    `--tracker-health` and `--unregistered`. A torrent with no verdict
    -- lookup failed, or no endpoint reported -- matches none of them:
    knowing nothing about a torrent must never be enough to pause it.

    `--unregistered` judges every tracker of the torrent, or only the
    named ones when `--tracker` is given.
    """
    if not filters.swarm_seeds.is_unset and not has_seed_report(raw_trackers):
        return False

    if not filters.tracker_health and not filters.unregistered:
        return True

    if lookup_failed:
        return False

    trackers = list(raw_trackers)
    if filters.unregistered:
        judged = [
            tracker
            for tracker in trackers
            if not filters.trackers
            or any(
                has_tracker_host([get_field_as_string(tracker, "url")], host)
                for host in filters.trackers
            )
        ]
        if not are_unregistered(get_safe_tracker_details(judged)):
            return False

    if not filters.tracker_health:
        return True

    endpoints = get_safe_tracker_details(trackers)
    health = compute_torrent_tracker_health(endpoints)
    return health is not None and health.value in filters.tracker_health


def select_torrents_from_items(
    torrents: Sequence[Any],
    filters: TorrentFilter,
    *,
    snapshots: Sequence[TorrentSnapshot] | None = None,
) -> Selection:
    """Apply only the cheap, `torrents_info()`-shaped filters in memory.

    Never calls the qBittorrent API -- for callers re-applying filters to
    an already-fetched snapshot. Cannot resolve any
    `TRACKER_DATA_FILTER_FIELDS` criterion (each needs the torrent's
    trackers); use `select_torrents` instead when one is required.
    """
    if filters.requires_inspection:
        raise ValueError(
            "select_torrents_from_items cannot resolve a tracker-derived "
            f"filter ({', '.join(TRACKER_DATA_FILTER_FIELDS)}) without a "
            "qBittorrent client; use select_torrents instead."
        )

    return select_from_items(
        torrents, SelectionRequest(filters=filters), snapshots=snapshots
    )


def search_torrents(
    client: Any,
    query: str,
    *,
    mode: SearchMode = "fuzzy",
    hash_min_length: int = 8,
    limit: int = 20,
    filters: TorrentFilter = EMPTY_TORRENT_FILTER,
) -> SearchResults:
    """Search torrents by name, ranked -- a cul-de-sac, never a selector.

    Rejects a query that is blank or normalizes to blank, and any
    `TRACKER_DATA_FILTER_FIELDS` filter, before any qBittorrent call
    (see "Finding a torrent by name" in
    `docs/reference/lists-and-search.md`). Costs
    exactly one `torrents_info()`: filters are applied via
    `select_torrents_from_items`, never `select_torrents`, whose
    conditional `torrents_trackers()` INSPECT pass this command must
    never pay for.
    """
    validate_search_query(query)
    if filters.requires_inspection:
        fields = ", ".join(TRACKER_DATA_FILTER_FIELDS)
        raise InvalidInputError(
            "Searching by name does not support tracker-derived filters "
            f"({fields}); use select_torrents for those criteria instead.",
            code=RefusalCode.SEARCH_NEEDS_NO_TRACKER,
            fields=fields,
        )

    all_torrents = list(client.torrents_info())
    selection = select_torrents_from_items(all_torrents, filters)

    results = search_snapshots(
        selection.matched,
        query,
        mode=mode,
        hash_min_length=hash_min_length,
        limit=limit,
        scanned=selection.scanned,
    )
    return replace(results, wasted_unreported=selection.wasted_unreported)


def list_torrent_snapshots(
    client: Any,
    *,
    hashes: Collection[str] | None = None,
) -> tuple[TorrentSnapshot, ...]:
    """List torrents as `TorrentSnapshot`s, one `torrents_info()` call.

    The non-CLI counterpart to `select_torrents`. `hashes` narrows the
    request upstream instead of fetching the whole library and filtering
    locally -- which matters for a caller that only wants one torrent,
    where the difference is a full library transfer per lookup.
    """
    if hashes is None:
        items = client.torrents_info()
    else:
        items = _read_by_hash(client, hashes)
    return tuple(build_torrent_snapshot(torrent) for torrent in items)


def _read_by_hash(client: Any, hashes: Collection[str]) -> list[Any]:
    """The torrents these whole hashes name, and no other one read."""
    wanted = {value.strip().lower() for value in hashes} - {""}
    if not wanted:
        return []
    # qBittorrent finds a v2 torrent by the first 40 characters alone.
    asked = sorted({value[:40] for value in wanted})
    return [
        torrent
        for torrent in client.torrents_info(torrent_hashes=asked)
        if wanted
        & {get_field_as_string(torrent, "hash").lower(), whole_hash(torrent)}
    ]


def read_torrent_items(client: Any) -> list[Any]:
    """The library as qBittorrent lists it, unreduced: what
    `build_bulk_action_plan_from_snapshot` takes. One `torrents_info()` call.
    """
    return list(client.torrents_info())


def read_torrent_trackers(client: Any, torrent_hash: str) -> Any:
    """One torrent's trackers as qBittorrent answers them, announce URLs
    included: `get_safe_tracker_details` reduces them before display.
    """
    return client.torrents_trackers(torrent_hash)


def list_category_usage(client: Any) -> dict[str, int]:
    """List categories and count torrents in each one."""
    category_usage: dict[str, int] = {}

    for torrent in client.torrents_info():
        category = format_category_label(
            get_field_as_string(torrent, "category")
        )
        category_usage[category] = category_usage.get(category, 0) + 1

    return dict(sorted(category_usage.items()))


def list_torrents_with_trackers(
    client: Any,
    on_progress: Callable[[int, int], None] | None = None,
) -> list[dict[str, Any]]:
    """List torrents with tracker details for export and audit.

    Reads the trackers from the one `torrents_info()` call, with one
    `torrents_trackers()` per torrent only on a server that does not
    embed them. `on_progress(completed, total)` fires once per torrent.
    """
    all_torrents = list(client.torrents_info(include_trackers=True))
    total = len(all_torrents)
    torrents: list[dict[str, Any]] = []

    for index, (torrent, raw_trackers) in enumerate(
        read_trackers_with_discovery(client, all_torrents), start=1
    ):
        torrent_hash = get_field_as_string(torrent, "hash")
        trackers = _get_tracker_details(raw_trackers)
        torrents.append(
            {
                "hash": torrent_hash,
                "name": get_field_as_string(torrent, "name"),
                "state": get_field_as_string(torrent, "state"),
                "size": get_field_as_int(torrent, "size"),
                "progress": get_field_as_float(torrent, "progress"),
                "ratio": get_field_as_float(torrent, "ratio"),
                "save_path": get_field_as_string(torrent, "save_path"),
                "category": get_field_as_string(torrent, "category"),
                "tags": get_field_as_tag_list(torrent),
                "added_on": _epoch_seconds(
                    build_torrent_snapshot(torrent).added_at
                ),
                "trackers": trackers,
                "peer_discovery": get_peer_discovery_details(raw_trackers),
                "active_tracker_count": len(
                    get_active_tracker_urls(raw_trackers)
                ),
            }
        )
        if on_progress is not None:
            on_progress(index, total)

    return torrents


def _list_for_hash(client: Any, torrent_hash: str) -> list[Any]:
    """The torrents to look for a hash or prefix in.

    A whole hash asks qBittorrent for its torrent alone. The library is
    listed for a prefix, or when nothing comes back.
    """
    found: list[Any] = []
    if _WHOLE_HASH.fullmatch(torrent_hash.strip().lower()):
        found = _read_by_hash(client, [torrent_hash])
    return found or list(client.torrents_info())


def find_torrent(client: Any, torrent_hash: str) -> Any | None:
    """Return the listed torrent a hash or unique prefix names, or `None`.

    Reads what `_list_for_hash` does. Propagates
    `AmbiguousTorrentHashError` (and `InvalidTorrentSelectorError` for an
    empty selector) so the caller can present candidates instead of
    silently picking one torrent.
    """
    listed = _list_for_hash(client, torrent_hash)

    try:
        resolved = resolve_torrent_hash(listed, torrent_hash)
    except TorrentNotFoundError:
        return None
    return next(
        torrent
        for torrent in listed
        if get_field_as_string(torrent, "hash") == resolved.hash
    )


def inspect_torrent(client: Any, torrent_hash: str) -> dict[str, Any] | None:
    """Return detailed torrent information for a hash or unique prefix, read
    as `find_torrent` does."""
    torrent = find_torrent(client, torrent_hash)
    if torrent is None:
        return None
    found = get_field_as_string(torrent, "hash")
    return _build_torrent_details(
        client.torrents_trackers(found), torrent, found
    )


@dataclass(frozen=True)
class BulkTorrentChange:
    """One torrent that a bulk action will act on."""

    hash: str
    name: str


@dataclass(frozen=True)
class BulkTorrentSkip:
    """One torrent excluded from a bulk action because it would be a no-op."""

    hash: str
    name: str
    reason: str


@dataclass(frozen=True)
class BulkTorrentActionPlan:
    """The result of planning a bulk torrent action, before it is applied.

    `changes`/`skipped` are always collected in full -- the CLI needs
    full detail for a confirmation preview, and whether to print it is a
    rendering decision, not a planning one. `torrent_hash` is the
    resolved full hash when `--hash` selected the target, or the text
    asked for when no torrent has it, `None` otherwise; `filters` is empty
    when `--hash` or `--all` was used. `delete_files` only matters for
    `action == "delete"`; ignored by every other action. `category` is the
    target category (`action in ("category_set",)`; `None` for every other
    action, including `"category_clear"`, which always clears to `""`).
    `tags` is the target tag set (`action in ("tag_add", "tag_remove")`).
    `category_needs_creation` is only ever `True` for `"category_set"`,
    and only once real changes exist -- creating a category with no
    torrent to attach it to is out of scope.

    `download_limit`/`upload_limit` are bytes per second for
    `action == "throttle"`, where `0` means unlimited (qBittorrent's own
    encoding) and `None` means the caller did not ask to touch that
    direction. `None` is never "unlimited": conflating the two would
    turn a one-sided throttle into a two-sided one.

    `files` is set only for a delete with data: whose files are used
    outside the selection, and so kept unless `delete_shared_files`.

    `moves` is set only for a category action: which of `changes` have
    their files moved by it.
    """

    action: TorrentBulkAction
    torrent_hash: str | None
    select_all: bool
    filters: TorrentFilter
    scanned: int
    matched: int
    changes: tuple[BulkTorrentChange, ...]
    skipped: tuple[BulkTorrentSkip, ...]
    delete_files: bool = False
    category: str | None = None
    tags: tuple[str, ...] = ()
    category_needs_creation: bool = False
    download_limit: int | None = None
    upload_limit: int | None = None
    delete_shared_files: bool = False
    files: DeleteFilesReport | None = None
    moves: CategoryMoves | None = None
    # The selection came from a list of hashes.
    from_list: bool = False
    # See `Selection.wasted_unreported`.
    wasted_unreported: bool = False
    # A delete filtered on hardlinks: `files` counts them in what is freed,
    # and these left the selection when the links were read again.
    links_counted: bool = False
    left_out_by_links: tuple[BulkTorrentChange, ...] = ()

    @property
    def operation(self) -> MutationOperation:
        return MutationOperation(f"torrents_{self.action}")


class _ListingRecorder:
    """Keeps the library listing the selection reads, so that judging what
    happens to files costs no second one."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self.listing: list[Any] = []

    def torrents_info(self, **kwargs: Any) -> list[Any]:
        self.listing = list(self._client.torrents_info(**kwargs))
        return self.listing

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)


def select_torrents_for_mutation(
    client: Any,
    *,
    torrent_hash: str | None,
    select_all: bool,
    filters: TorrentFilter,
    on_progress: Callable[[int, int], None] | None = None,
    listed: tuple[ListedHash, ...] | None = None,
    whole_library: bool = False,
) -> Selection:
    """Resolve a full bulk-mutation selector to a `Selection`.

    Validates the selector first (see `validate_selection_request`), so
    an unsafe combination is rejected before any qBittorrent API call.
    `Selection.resolved_hash` carries the complete infohash when
    `--hash` was used, and is `None` for `--all`, a filter-based
    selection, or a hash matching nothing.

    One whole hash reads its torrent alone, unless the caller judges
    `whole_library` from the same listing.
    """
    request = SelectionRequest(
        torrent_hash=torrent_hash,
        select_all=select_all,
        filters=filters,
        listed=listed,
    )
    validate_selection_request(request)

    if torrent_hash is not None or listed is not None:
        if torrent_hash is None or whole_library:
            read = list(client.torrents_info())
        else:
            read = _list_for_hash(client, torrent_hash)
        if on_progress is not None:
            on_progress(len(read), len(read))
        return select_from_items(read, request)

    effective_filters = TorrentFilter() if select_all else filters
    selection, _ = select_torrents(
        client, effective_filters, on_progress=on_progress
    )
    return selection


def _refuse_unnamed(
    action: TorrentBulkAction, category: str | None, tags: tuple[str, ...]
) -> None:
    """Refuse a change which names no tag or category: qBittorrent takes no
    tag for every tag, and a blank category for none."""
    if action in ("tag_add", "tag_remove") and not tags:
        raise InvalidInputError(NO_TAG_NAME_MESSAGE)
    if action == "category_set":
        require_non_blank(category or "", field_name="category")


def plan_bulk_torrent_action(
    client: Any,
    action: TorrentBulkAction,
    *,
    torrent_hash: str | None = None,
    select_all: bool = False,
    filters: TorrentFilter = EMPTY_TORRENT_FILTER,
    delete_files: bool = False,
    category: str | None = None,
    tags: Sequence[str] = (),
    category_needs_creation: bool = False,
    download_limit: int | None = None,
    upload_limit: int | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    delete_shared_files: bool = False,
    categories: Mapping[str, Any] | None = None,
    listed: tuple[ListedHash, ...] | None = None,
) -> BulkTorrentActionPlan:
    """Plan a bulk torrent action against a filtered torrent selection.

    Read-only: never mutates the qBittorrent instance. `listed` stands
    alone and raises `HashListError` as a whole. `torrent_hash`
    accepts a complete hash or an unambiguous prefix; an ambiguous
    prefix raises `AmbiguousTorrentHashError` before any plan is built,
    while an unmatched hash resolves to zero selected torrents, same as
    any other filter that matches nothing. `delete_files` is only
    meaningful for `action="delete"`; `category` for `"category_set"`;
    `tags` for `"tag_add"`/`"tag_remove"`. Each of these three raises
    `InvalidInputError` before any request when its value is missing.

    `category_needs_creation` is the caller's answer from
    `resolve_category_availability`; planning does not work it out. See
    `BulkTorrentActionPlan.category_needs_creation` for when it survives
    into the returned plan.

    A category action also judges which files it moves (see
    `judge_category_moves` for what that reads); pass the caller's own
    `categories` read to save a second one.

    For `"tag_add"`/`"tag_remove"`/`"throttle"`, current tag membership
    and rate limits are both read from `TorrentSnapshot` -- the same
    bulk listing SELECT already fetched, no second scan.

    `download_limit`/`upload_limit` are only meaningful for
    `"throttle"`, in bytes per second, `0` being unlimited and `None`
    "leave this direction alone".

    A delete with data also judges which files are used outside the
    selection, from the listing SELECT read plus the file lists
    `judge_delete_files` bounds. `delete_shared_files` overrides the
    keeping; it must be asked for by name.
    """
    normalized_tags = normalize_tags(tags)
    _refuse_unnamed(action, category, normalized_tags)
    with_data = action == "delete" and delete_files
    needs_listing = with_data or action in _CATEGORY_ACTIONS
    recorder = _ListingRecorder(client) if needs_listing else None
    selection = select_torrents_for_mutation(
        recorder or client,
        torrent_hash=torrent_hash,
        select_all=select_all,
        filters=filters,
        on_progress=on_progress,
        listed=listed,
        whole_library=with_data,
    )

    changes: list[BulkTorrentChange] = []
    skips: list[BulkTorrentSkip] = []

    for torrent in selection.matched:
        skip_reason = _bulk_action_skip_reason(
            action,
            torrent.state,
            current_category=torrent.category,
            target_category=category,
            current_tags=torrent.tags,
            target_tags=normalized_tags,
            current_limits=(torrent.download_limit, torrent.upload_limit),
            target_download_limit=download_limit,
            target_upload_limit=upload_limit,
        )
        if skip_reason is not None:
            skips.append(
                BulkTorrentSkip(
                    hash=torrent.hash, name=torrent.name, reason=skip_reason
                )
            )
            continue

        changes.append(BulkTorrentChange(hash=torrent.hash, name=torrent.name))

    files = None
    links_counted = False
    if with_data and recorder is not None:
        files = judge_delete_files(
            client,
            recorder.listing,
            [change.hash for change in changes],
            delete_shared_files=delete_shared_files,
        )
        if filters.not_hardlinked is not None:
            files, links_counted = filters.not_hardlinked.count_links(
                files,
                _going(changes, files, delete_shared_files),
            )

    plan = BulkTorrentActionPlan(
        action=action,
        torrent_hash=selection.resolved_hash or torrent_hash,
        select_all=select_all,
        filters=filters,
        from_list=listed is not None,
        scanned=selection.scanned,
        matched=len(selection.matched),
        changes=tuple(changes),
        skipped=tuple(skips),
        delete_files=delete_files,
        category=category,
        tags=normalized_tags,
        category_needs_creation=category_needs_creation and bool(changes),
        download_limit=download_limit,
        upload_limit=upload_limit,
        delete_shared_files=with_data and delete_shared_files,
        files=files,
        wasted_unreported=selection.wasted_unreported,
        links_counted=links_counted,
    )
    if recorder is None:
        return plan
    return with_category_moves(
        client, plan, recorder.listing, categories=categories
    )


def with_category_moves(
    client: Any,
    plan: BulkTorrentActionPlan,
    library: Sequence[Any],
    *,
    categories: Mapping[str, Any] | None = None,
) -> BulkTorrentActionPlan:
    """`plan` with the file moves it causes, judged from the `library`
    listing it was built on. Unchanged unless it is a category action."""
    if plan.action not in _CATEGORY_ACTIONS:
        return plan
    hashes = {change.hash.lower() for change in plan.changes}
    changed = [
        build_torrent_snapshot(item)
        for item in library
        if get_field_as_string(item, "hash").lower() in hashes
    ]
    # `category_clear` carries no target, whatever the caller passed.
    target = (plan.category or "") if plan.action == "category_set" else ""
    return replace(
        plan,
        moves=judge_category_moves(
            client, changed, target, categories=categories
        ),
    )


def read_categories(client: Any) -> Mapping[str, Any]:
    """Every category with its settings, keyed by name. One
    `torrents_categories()` call."""
    return client.torrents_categories()


def resolve_category_availability(
    client: Any,
    category: str,
    *,
    create: bool,
    existing: Mapping[str, Any] | None = None,
) -> bool:
    """Check `category` against `client.torrents_categories()`, or against
    `existing`, the caller's own read of it.

    Returns whether it still needs creating. Raises
    `CategoryNotFoundError` when it is unknown and `create` is `False` --
    called before any plan is built, so `category set` on an unknown name
    refuses the same way in dry-run and in real execution.
    """
    names = client.torrents_categories() if existing is None else existing
    if category in names:
        return False
    if not create:
        raise CategoryNotFoundError(category, names)
    return True


def known_categories(client: Any) -> tuple[str, ...]:
    """Every category declared on the instance, used or not. One
    `torrents_categories()` call."""
    return tuple(sorted(client.torrents_categories()))


def known_tags(client: Any) -> tuple[str, ...]:
    """Every tag declared on the instance, including one no torrent
    currently carries -- what `TorrentSnapshot.tags` cannot give, since
    it only ever reports a torrent's own tags. One `torrents_tags()`
    call.
    """
    return tuple(sorted(client.torrents_tags()))


class CategoryNotFoundError(ValueError):
    """An unknown category, naming the closest existing one if any.

    The message names no flag and no control: each surface appends how to
    create the category.
    """

    def __init__(self, category: str, existing: Iterable[str]) -> None:
        suggestion = get_close_matches(
            category, list(existing), n=1, cutoff=0.6
        )
        hint = f" Did you mean '{suggestion[0]}'?" if suggestion else ""
        super().__init__(f"Category '{category}' does not exist.{hint}")


def build_bulk_action_plan_from_snapshot(
    raw_torrents: Sequence[Any],
    action: TorrentBulkAction,
    selected_hashes: Sequence[str],
    *,
    category: str | None = None,
    tags: Sequence[str] = (),
    category_needs_creation: bool = False,
    download_limit: int | None = None,
    upload_limit: int | None = None,
) -> BulkTorrentActionPlan:
    """Build a `BulkTorrentActionPlan` from an explicit hash selection
    against an already-fetched torrent snapshot -- zero API calls.

    The TUI's counterpart to `plan_bulk_torrent_action`, for callers
    that hold a known hash set and the read to plan it against. A
    selected hash missing from
    `raw_torrents` is reported as a skip (`"not_found"`), never dropped
    or substituted. `torrent_hash`/`select_all`/`filters` on the result
    are placeholders -- they describe a CLI selector, which doesn't
    apply to an explicit hash set.

    `category`/`tags`/`download_limit`/`upload_limit` are the same
    target values `plan_bulk_torrent_action` takes; what each torrent
    holds now is read from `raw_torrents`, with no second
    `torrents_info()` call. Without them, `_bulk_action_skip_reason`
    never sees a target to compare against, so a `category_set`/
    `tag_add`/`tag_remove`/`throttle` plan built here could never report
    `already_set` / `already_tagged` / `not_tagged` /
    `already_at_limit` -- an already-satisfied torrent would look like a
    real change.
    """
    normalized_tags = normalize_tags(tags)
    _refuse_unnamed(action, category, normalized_tags)
    by_hash: dict[str, Any] = {
        get_field_as_string(item, "hash").lower(): item for item in raw_torrents
    }

    changes: list[BulkTorrentChange] = []
    skips: list[BulkTorrentSkip] = []

    for torrent_hash in sorted(dict.fromkeys(selected_hashes)):
        torrent = by_hash.get(torrent_hash.lower())
        if torrent is None:
            skips.append(
                BulkTorrentSkip(
                    hash=torrent_hash, name=torrent_hash, reason="not_found"
                )
            )
            continue

        name = get_field_as_string(torrent, "name")
        state = get_field_as_string(torrent, "state")
        snapshot = build_torrent_snapshot(torrent)
        skip_reason = _bulk_action_skip_reason(
            action,
            state,
            current_category=get_field_as_string(torrent, "category"),
            target_category=category,
            current_tags=tuple(get_field_as_tag_list(torrent)),
            target_tags=normalized_tags,
            current_limits=(snapshot.download_limit, snapshot.upload_limit),
            target_download_limit=download_limit,
            target_upload_limit=upload_limit,
        )
        if skip_reason is not None:
            skips.append(
                BulkTorrentSkip(
                    hash=torrent_hash, name=name, reason=skip_reason
                )
            )
            continue

        changes.append(BulkTorrentChange(hash=torrent_hash, name=name))

    return BulkTorrentActionPlan(
        action=action,
        torrent_hash=None,
        select_all=False,
        filters=EMPTY_TORRENT_FILTER,
        scanned=len(raw_torrents),
        matched=len(changes) + len(skips),
        changes=tuple(changes),
        skipped=tuple(skips),
        category=category,
        tags=normalized_tags,
        category_needs_creation=category_needs_creation and bool(changes),
        download_limit=download_limit,
        upload_limit=upload_limit,
    )


def apply_bulk_torrent_action(
    client: QbitBulkTorrentMutator, plan: BulkTorrentActionPlan
) -> BulkTorrentActionPlan:
    """Apply a previously built plan. Mutates exactly `plan.changes`, and
    returns the plan as applied.

    The plan alone says what gets mutated, so preview and execution never
    diverge. A delete with data reads the library again, only to keep
    more files; the returned `files` says which. For `"category_set"`,
    creates the category first when `plan.category_needs_creation` is set
    -- always paired with assigning it, per the plan's own non-empty
    `changes`.
    """
    if not plan.changes:
        return plan

    try:
        with send_once(client, reads=False):
            return _send_bulk_action(client, plan)
    except (PartialDeleteError, NoFileFoundError, LinksChangedError):
        # The last two: reading the links again, before anything was sent.
        raise
    except Exception as error:
        raise RuntimeError(_failed_action(plan.action, error)) from error


def _send_bulk_action(
    client: QbitBulkTorrentMutator, plan: BulkTorrentActionPlan
) -> BulkTorrentActionPlan:
    hashes = [change.hash for change in plan.changes]
    if plan.action == "category_set":
        if plan.category_needs_creation:
            # `category_needs_creation` is only ever set alongside a
            # real category name (`resolve_category_availability`
            # takes a plain `str`) -- `plan.category` is `str | None`
            # only because other actions never set it at all.
            assert plan.category is not None
            client.torrents_create_category(name=plan.category)
        client.torrents_set_category(
            torrent_hashes=hashes, category=plan.category or ""
        )
    elif plan.action == "category_clear":
        client.torrents_set_category(torrent_hashes=hashes, category="")
    elif plan.action == "tag_add":
        client.torrents_add_tags(torrent_hashes=hashes, tags=list(plan.tags))
    elif plan.action == "tag_remove":
        client.torrents_remove_tags(torrent_hashes=hashes, tags=list(plan.tags))
    elif plan.action == "throttle":
        # One call per direction actually requested. `None` is
        # skipped rather than sent as `0`, which qBittorrent would
        # read as "remove the limit" on a direction nobody named.
        if plan.download_limit is not None:
            client.torrents_set_download_limit(
                torrent_hashes=hashes, limit=plan.download_limit
            )
        if plan.upload_limit is not None:
            client.torrents_set_upload_limit(
                torrent_hashes=hashes, limit=plan.upload_limit
            )
    elif plan.action == "delete" and plan.delete_files:
        return _delete_with_data(client, plan, hashes)
    else:
        _call_bulk_torrent_action(client, plan.action, hashes)
    return plan


def _as_confirmed(plan: BulkTorrentActionPlan) -> tuple[object, ...]:
    """What the preview of a delete with data says it does: two plans which
    differ here are not confirmed by one answer."""
    files = plan.files
    assert files is not None
    return (
        {change.hash for change in plan.changes},
        {entry.hash.lower() for entry in files.shared},
        files.freed_bytes,
        files.freed_is_minimum,
        files.kept_bytes,
        files.hardlinked_bytes,
        plan.links_counted,
    )


def _going(
    changes: Sequence[BulkTorrentChange],
    files: DeleteFilesReport,
    delete_shared_files: bool,
) -> list[str]:
    """The hashes whose files the delete removes."""
    kept = (
        set[str]()
        if delete_shared_files
        else {entry.hash.lower() for entry in files.shared}
    )
    return [c.hash for c in changes if c.hash.lower() not in kept]


def _delete_with_data(
    client: QbitBulkTorrentMutator,
    plan: BulkTorrentActionPlan,
    hashes: list[str],
) -> BulkTorrentActionPlan:
    """The only path that removes data. The library is read and judged
    again, on top of what the plan already listed, and so are the links
    of a delete filtered on them: it then sends nothing unless it would
    still do what the plan says."""
    library = list(client.torrents_info())
    confirmed = plan
    links = plan.filters.not_hardlinked
    if links is not None:
        # Before the judgement: a torrent that leaves the selection now
        # counts as one that still uses its files.
        unlinked = set(links.again(library, hashes))
        # A scan takes long: shared files are judged on a listing read after.
        library = list(client.torrents_info())
        left = tuple(c for c in plan.changes if c.hash not in unlinked)
        hashes = [value for value in hashes if value in unlinked]
        plan = replace(
            plan,
            changes=tuple(c for c in plan.changes if c.hash in unlinked),
            left_out_by_links=plan.left_out_by_links + left,
        )
        if not hashes:
            raise LinksChangedError(
                replace(plan, files=None, links_counted=False)
            )
    report = judge_delete_files(
        client,
        library,
        hashes,
        delete_shared_files=plan.delete_shared_files,
        already_kept=confirmed.files.shared if confirmed.files else (),
    )
    if links is not None:
        report, counted = links.count_links(
            report,
            _going(plan.changes, report, plan.delete_shared_files),
        )
        plan = replace(plan, files=report, links_counted=counted)
        if _as_confirmed(plan) != _as_confirmed(confirmed):
            raise LinksChangedError(plan)
    plan = replace(plan, files=report)
    kept = (
        set[str]()
        if plan.delete_shared_files
        else {entry.hash.lower() for entry in report.shared}
    )

    # Entries that keep their files go first: if that call fails, no file
    # has been removed yet.
    removed: list[str] = []
    for delete_files, group in (
        (False, [value for value in hashes if value.lower() in kept]),
        (True, [value for value in hashes if value.lower() not in kept]),
    ):
        if not group:
            continue
        try:
            _call_bulk_torrent_action(
                client, "delete", group, delete_files=delete_files
            )
        except Exception as error:
            if not removed:
                raise
            changes = {change.hash: change for change in plan.changes}
            # The failing call is the one that deletes files: nothing says
            # what was freed.
            freed = replace(report, freed_bytes=None, freed_is_minimum=False)
            left = tuple(changes[value] for value in group)
            unanswered = went_unanswered(error)
            raise PartialDeleteError(
                failure_text(error),
                replace(plan, files=freed),
                removed=tuple(changes[value] for value in removed),
                unconfirmed=left if unanswered else (),
                refused=() if unanswered else left,
            ) from error
        removed.extend(group)
        if links is not None and delete_files:
            links.sent(group)
    return plan


MAX_NAMED_IN_FAILURE = 10


def _named(changes: Sequence[BulkTorrentChange]) -> str:
    names = ", ".join(change.name for change in changes[:MAX_NAMED_IN_FAILURE])
    hidden = len(changes) - MAX_NAMED_IN_FAILURE
    return f"{names} and {hidden} more" if hidden > 0 else names


class PartialDeleteError(RuntimeError):
    """A delete with data failed once part of it ran: `removed` left with
    their files kept, `refused` are still there, `unconfirmed` may or may
    not have left. `plan` is the plan as applied."""

    def __init__(
        self,
        cause: str,
        plan: BulkTorrentActionPlan,
        *,
        removed: tuple[BulkTorrentChange, ...],
        unconfirmed: tuple[BulkTorrentChange, ...],
        refused: tuple[BulkTorrentChange, ...],
    ) -> None:
        rest, said = (
            (refused, "Not removed")
            if refused
            else (unconfirmed, "Not confirmed")
        )
        super().__init__(
            f"Failed to delete selected torrents: {cause.rstrip('.')}. "
            f"Removed with their files kept ({len(removed)}): "
            f"{_named(removed)}. {said} ({len(rest)}): {_named(rest)}. "
            "List the library again before retrying."
        )
        self.plan = plan
        self.removed = removed
        self.unconfirmed = unconfirmed
        self.refused = refused


class LinksChangedError(RuntimeError):
    """A delete filtered on hardlinks no longer does what its plan says, so
    nothing was sent. `plan` is what it would do now, to be confirmed."""

    def __init__(self, plan: BulkTorrentActionPlan) -> None:
        super().__init__(
            "The torrents or the space freed have changed since the preview: "
            "nothing was sent."
        )
        self.plan = plan


class HashActionStatus(StrEnum):
    """Per-torrent outcome of a hash-targeted bulk action.

    `CHANGED` means the call succeeded but is unconfirmed -- no
    per-torrent API feedback. Never treat `UNCHANGED` as `CHANGED`:
    both are "successful", but only `CHANGED` torrents were sent to
    qBittorrent.
    """

    CHANGED = "changed"
    UNCHANGED = "unchanged"
    NOT_FOUND = "not_found"
    FAILED = "failed"


@dataclass(frozen=True)
class HashActionOutcome:
    """One torrent's result within a `BulkHashActionResult`."""

    torrent_hash: str
    status: HashActionStatus
    previous_state: str | None = None
    reason: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class BulkHashActionResult:
    """One deduplicated `HashActionOutcome` per requested hash, sorted by
    hash. To later reverse only what this call changed, use
    `changed_hashes` -- never `successful_hashes`, which also includes
    `UNCHANGED`."""

    action: TorrentBulkAction
    outcomes: tuple[HashActionOutcome, ...]

    @property
    def changed_hashes(self) -> tuple[str, ...]:
        """Hashes an accepted call was sent for."""
        return tuple(
            outcome.torrent_hash
            for outcome in self.outcomes
            if outcome.status is HashActionStatus.CHANGED
        )

    @property
    def unchanged_hashes(self) -> tuple[str, ...]:
        """Hashes already in the requested state -- no API call was made."""
        return tuple(
            outcome.torrent_hash
            for outcome in self.outcomes
            if outcome.status is HashActionStatus.UNCHANGED
        )

    @property
    def not_found_hashes(self) -> tuple[str, ...]:
        """Requested hashes absent from the torrent snapshot."""
        return tuple(
            outcome.torrent_hash
            for outcome in self.outcomes
            if outcome.status is HashActionStatus.NOT_FOUND
        )

    @property
    def failed_hashes(self) -> tuple[str, ...]:
        """Hashes that needed the action but the API call raised."""
        return tuple(
            outcome.torrent_hash
            for outcome in self.outcomes
            if outcome.status is HashActionStatus.FAILED
        )

    @property
    def successful_hashes(self) -> tuple[str, ...]:
        """`CHANGED` union `UNCHANGED` -- not for deciding what to
        reverse later; use `changed_hashes`."""
        return tuple(
            outcome.torrent_hash
            for outcome in self.outcomes
            if outcome.status
            in (HashActionStatus.CHANGED, HashActionStatus.UNCHANGED)
        )


def _apply_bulk_action_to_hashes(
    client: Any,
    action: Literal["pause", "resume"],
    hashes: Collection[str],
) -> BulkHashActionResult:
    """Classify `hashes` from one `torrents_info()` call, then issue at
    most one bulk mutating call for those that need it. On failure every
    attempted hash is reported `FAILED` with the same `error` --
    qBittorrent's bulk endpoints give no per-torrent status. Hashes are
    deduplicated case-insensitively (deterministic, sorted order); a
    blank hash raises `InvalidTorrentSelectorError` before any API call.
    """
    normalized_hashes = sorted(
        {_normalize_requested_hash(value) for value in hashes}
    )
    if not normalized_hashes:
        return BulkHashActionResult(action=action, outcomes=())

    raw_torrents = list(client.torrents_info())
    by_hash: dict[str, Any] = {
        get_field_as_string(item, "hash").lower(): item for item in raw_torrents
    }

    outcomes: dict[str, HashActionOutcome] = {}
    to_apply: list[str] = []

    for normalized_hash in normalized_hashes:
        torrent = by_hash.get(normalized_hash)
        if torrent is None:
            outcomes[normalized_hash] = HashActionOutcome(
                torrent_hash=normalized_hash,
                status=HashActionStatus.NOT_FOUND,
                reason="not_found",
            )
            continue

        # Use qBittorrent's own casing, not the caller's -- two requested
        # hashes for the same torrent already collapsed above, so this
        # can never collide with another entry.
        canonical_hash = get_field_as_string(torrent, "hash")
        state = get_field_as_string(torrent, "state")
        skip_reason = _bulk_action_skip_reason(action, state)
        if skip_reason is not None:
            outcomes[canonical_hash] = HashActionOutcome(
                torrent_hash=canonical_hash,
                status=HashActionStatus.UNCHANGED,
                previous_state=state,
                reason=skip_reason,
            )
            continue

        outcomes[canonical_hash] = HashActionOutcome(
            torrent_hash=canonical_hash,
            status=HashActionStatus.CHANGED,  # provisional, see below
            previous_state=state,
        )
        to_apply.append(canonical_hash)

    if to_apply:
        try:
            with send_once(client, reads=False):
                _call_bulk_torrent_action(client, action, to_apply)
        except Exception as error:
            error_message = _failed_action(action, error)
            for torrent_hash in to_apply:
                previous = outcomes[torrent_hash]
                outcomes[torrent_hash] = HashActionOutcome(
                    torrent_hash=torrent_hash,
                    status=HashActionStatus.FAILED,
                    previous_state=previous.previous_state,
                    error=error_message,
                )

    return BulkHashActionResult(
        action=action, outcomes=tuple(outcomes.values())
    )


def _normalize_requested_hash(value: str) -> str:
    """Lowercase and validate one requested hash before any API call."""
    normalized = value.strip().lower()
    if normalized == "":
        raise InvalidTorrentSelectorError("Provide a non-empty torrent hash.")
    return normalized


def pause_torrents_by_hash(
    client: Any,
    hashes: Collection[str],
) -> BulkHashActionResult:
    """Pause exactly `hashes`. Track `.changed_hashes` to reverse later."""
    return _apply_bulk_action_to_hashes(client, "pause", hashes)


def resume_torrents_by_hash(
    client: Any,
    hashes: Collection[str],
) -> BulkHashActionResult:
    """Resume exactly `hashes`. Pass a prior pause's `changed_hashes`,
    never `successful_hashes`."""
    return _apply_bulk_action_to_hashes(client, "resume", hashes)


_ACTION_WORDS: dict[str, str] = {
    "category_set": "set the category of",
    "category_clear": "clear the category of",
    "tag_add": "add tags to",
    "tag_remove": "remove tags from",
}


def _failed_action(action: TorrentBulkAction, error: Exception) -> str:
    """The message of a bulk action the client refused."""
    words = _ACTION_WORDS.get(action, action)
    return f"Failed to {words} selected torrents: {failed_change_text(error)}"


def _call_bulk_torrent_action(
    client: QbitBulkTorrentMutator,
    action: Literal["pause", "resume", "start", "reannounce", "delete"],
    torrent_hashes: list[str],
    *,
    delete_files: bool = False,
) -> None:
    """Call the qBittorrent API for a bulk torrent action.

    Calls `torrents_start` directly for "resume"/"start": the installed
    qbittorrent-api aliases `torrents_resume = torrents_start`, so the
    method is never absent on a real client (verified in
    `tests/test_qbit_library_http_boundary.py`).
    """
    if action == "pause":
        client.torrents_pause(torrent_hashes)
        return

    if action in ("resume", "start"):
        client.torrents_start(torrent_hashes)
        return

    if action == "delete":
        client.torrents_delete(
            delete_files=delete_files, torrent_hashes=torrent_hashes
        )
        return

    if action == "reannounce":
        client.torrents_reannounce(torrent_hashes)
        return

    assert_never(action)


def _bulk_action_skip_reason(
    action: TorrentBulkAction,
    state: str,
    *,
    current_category: str = "",
    target_category: str | None = None,
    current_tags: Sequence[str] = (),
    target_tags: Sequence[str] = (),
    current_limits: tuple[int, int] | None = None,
    target_download_limit: int | None = None,
    target_upload_limit: int | None = None,
) -> str | None:
    """Return a skip reason when a bulk action would be a no-op.

    "reannounce" and "delete" have no no-op state -- always a change.
    `current_category`/`target_category`, `current_tags`/`target_tags`
    and `current_limits`/`target_*_limit` are only meaningful for the
    category, tag and throttle actions respectively; every other action
    ignores them.
    """
    if action == "pause" and is_stopped_state(state):
        return "already_stopped"

    # An errored torrent is not known to be running: the call goes out.
    if action in ("resume", "start") and not (
        is_stopped_state(state) or is_errored_state(state)
    ):
        return "already_running"

    if action == "category_set" and current_category == (target_category or ""):
        return "already_set"

    if action == "category_clear" and current_category == "":
        return "already_cleared"

    if (
        action == "tag_add"
        and target_tags
        and set(target_tags) <= set(current_tags)
    ):
        return "already_tagged"

    if (
        action == "tag_remove"
        and target_tags
        and not (set(target_tags) & set(current_tags))
    ):
        return "not_tagged"

    if action == "throttle" and current_limits is not None:
        current_download, current_upload = current_limits
        requested = (
            (target_download_limit, current_download),
            (target_upload_limit, current_upload),
        )
        # Only the directions actually asked for count: a `--down`-only
        # throttle must not be skipped because the untouched upload
        # limit happens to differ.
        # A limit read below zero is no limit, as zero is.
        if all(
            target is None or target == max(0, current)
            for target, current in requested
        ):
            return "already_at_limit"

    return None


def _build_torrent_details(
    raw_trackers: Any,
    torrent: Any,
    torrent_hash: str,
) -> dict[str, Any]:
    """Build a detailed torrent report from already-fetched trackers.

    Takes the raw tracker payload rather than a client so one tracker
    read serves both the selection decision and the report -- the two can
    never disagree.

    Uses `get_safe_tracker_details`, not `_get_tracker_details`: this
    feeds `torrents inspect`, an ordinary read command, so no announce
    URL may reach it.
    """
    trackers = get_safe_tracker_details(raw_trackers)
    snapshot = build_torrent_snapshot(torrent)

    return {
        "peer_discovery": get_peer_discovery_details(raw_trackers),
        "hash": torrent_hash,
        "name": snapshot.name,
        "state": snapshot.state,
        "size": snapshot.size,
        "progress": snapshot.progress,
        "ratio": snapshot.ratio,
        "save_path": get_field_as_string(torrent, "save_path"),
        "category": snapshot.category,
        "added_on": _epoch_seconds(snapshot.added_at),
        "trackers": trackers,
        "active_tracker_count": len(get_active_tracker_urls(raw_trackers)),
    }


def _epoch_seconds(moment: datetime | None) -> int | None:
    return None if moment is None else int(moment.timestamp())


def inspect_filtered_torrents(
    client: Any,
    filters: TorrentFilter,
    on_progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Build the detailed report of every torrent matching a filter.

    The multi-torrent counterpart of `inspect_torrent`, with the same
    per-torrent shape -- `get_safe_tracker_details`, never the raw
    announce URLs `backup export` legitimately carries.

    Selection reuses the predicates `torrents list` and every mutation
    use, none reimplemented here -- otherwise the same selector could
    target different torrents depending on the command consuming it.

    Reads the trackers from the one `torrents_info()` call, with one
    `torrents_trackers()` per candidate only on a server that does not
    embed them. Results are ordered by canonical name, like every other
    selection.
    """
    all_torrents = list(client.torrents_info(include_trackers=True))
    cheap = replace(filters, not_hardlinked=None)
    candidates = [
        torrent
        for torrent in all_torrents
        if matches_cheap_filters(torrent, cheap)
    ]
    candidates.sort(
        key=lambda item: get_field_as_string(item, "name").casefold()
    )

    reports: list[dict[str, Any]] = []
    for index, (torrent, raw_trackers) in enumerate(
        read_trackers_with_discovery(client, candidates), start=1
    ):
        torrent_hash = get_field_as_string(torrent, "hash")
        if on_progress is not None:
            on_progress(index, len(candidates))

        if not _matches_tracker_hosts(
            get_active_tracker_urls(raw_trackers), filters
        ):
            continue

        if not matches_tracker_health(filters, raw_trackers):
            continue

        reports.append(
            _build_torrent_details(raw_trackers, torrent, torrent_hash)
        )

    if filters.not_hardlinked is not None:
        unlinked = set(
            filters.not_hardlinked(
                all_torrents, [report["hash"] for report in reports]
            )
        )
        reports = [r for r in reports if r["hash"] in unlinked]

    report = {
        "filters": torrent_filter_to_dict(filters),
        "summary": {"scanned": len(all_torrents), "matched": len(reports)},
        "torrents": reports,
    }
    # Only there when it is true: a caller that reports it takes it out.
    if filters.wasted_unreadable(all_torrents):
        report["wasted_unreported"] = True
    return report


def _get_tracker_details(trackers: Any) -> list[dict[str, Any]]:
    """Extract tracker URLs and status from qBittorrent tracker objects.

    Returns the literal announce URL, so it is only safe for
    `list_torrents_with_trackers` (the `backup export` artifact), never
    for an ordinary command's rendered output. Use
    `get_safe_tracker_details` for anything user-facing.
    """
    tracker_details: list[dict[str, Any]] = []

    for tracker in trackers:
        tracker_url = get_field_as_string(tracker, "url")
        if tracker_url == "" or is_pseudo_tracker_marker(tracker_url):
            continue

        tracker_details.append(
            {
                "url": tracker_url,
                "status": get_field_as_string(tracker, "status"),
                "disabled": is_disabled_tracker(tracker),
            }
        )

    return tracker_details


def get_peer_discovery_details(trackers: Any) -> list[dict[str, Any]]:
    """Extract the DHT/PeX/LSD mechanisms, with their reported state.

    These are peer-discovery mechanisms, not trackers: they are excluded
    from every tracker list and every tracker count, and reported here
    instead. Disabled ones are kept -- "DHT is off" is exactly what an
    operator wants to see.
    """
    mechanisms: list[dict[str, Any]] = []

    for tracker in trackers:
        label = pseudo_tracker_label(get_field_as_string(tracker, "url"))
        if label is None:
            continue

        health, enabled = classify_raw_tracker_status(
            get_raw_tracker_status(tracker)
        )
        mechanisms.append(
            {
                "mechanism": label,
                "health": health.value,
                "enabled": enabled,
            }
        )

    return mechanisms


class _TrackerEntry(dict[str, Any]):
    """An entry of `get_safe_tracker_details` that keeps the address as read.

    `read` is no entry of the mapping, so it goes out with none of them. It
    may hold a key.
    """

    read: SafeTrackerIdentity


def _judged_tracker(endpoint: dict[str, Any]) -> tuple[str, str | None]:
    """The identity and the scheme of an entry, as its address has them.

    The shown ones can read alike for two trackers, or be left out: they are
    not what tells a tracker from another. Never to be shown.
    """
    if isinstance(endpoint, _TrackerEntry):
        return endpoint.read.identity, endpoint.read.scheme
    return endpoint["tracker"], endpoint["scheme"]


def get_safe_tracker_details(trackers: Any) -> list[dict[str, Any]]:
    """Extract structural tracker details for display.

    Mirrors the endpoint shape `inspect_tracker` in
    `qbit_core.features.trackers` produces: a normalized identity plus
    structural URL fields, never a raw announce URL, its path content or
    a query value. A host that could be a key reads `unknown`.
    """
    tracker_details: list[dict[str, Any]] = []
    trackers = list(trackers)
    sanitize = tracker_message_sanitizer(trackers)

    for tracker in trackers:
        tracker_url = get_field_as_string(tracker, "url")
        if tracker_url == "" or is_pseudo_tracker_marker(tracker_url):
            continue

        safe_identity = describe_tracker_url(tracker_url)
        raw_status = get_raw_tracker_status(tracker)
        health, enabled = classify_raw_tracker_status(raw_status)
        raw_message = get_field_as_string(tracker, "msg")
        message = sanitize(raw_message) if raw_message else None

        entry = _TrackerEntry(
            {
                "tracker": safe_identity.identity,
                "health": health.value,
                "enabled": enabled,
                "scheme": safe_identity.scheme,
                "path_shape": safe_identity.path_shape,
                "query_keys": list(safe_identity.query_keys),
                "message": message,
            }
        )
        entry.read = _read_tracker_url(tracker_url)
        tracker_details.append(entry)

    return tracker_details

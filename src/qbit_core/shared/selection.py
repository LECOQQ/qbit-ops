"""Decide which torrents an operation targets -- the SELECT stage.

Owns the whole selection vocabulary: the structured `TorrentFilter`,
the `SelectionRequest` every caller passes around instead of a dozen
loose arguments, the `Selection` it resolves to, and the hash resolver
that turns a full infohash or unambiguous prefix into one torrent. The
infohash is the primary identifier: an operation must never silently
affect several torrents because a selector was ambiguous.

Pure by construction -- no qBittorrent client, no I/O, no Typer/Rich.
`select_from_items` applies a filter to torrents a caller already
holds; fetching them is the caller's job (`features.torrents`), and so
is anything needing a per-torrent tracker lookup (the INSPECT stage).
"""

import re
from bisect import bisect_left
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime
from typing import Any, TypedDict, get_args

from qbit_core.errors import InvalidInputError, QbitCoreError, RefusalCode
from qbit_core.qbit.fields import (
    UNSET_NUMERIC,
    get_field_as_string,
    get_field_as_tag_list,
    get_optional_bool,
    get_optional_field,
    get_optional_float,
    get_optional_int,
)
from qbit_core.shared.parsers import (
    parse_duration,
    parse_duration_window,
    parse_percentage,
    parse_ratio,
    parse_seed_count,
    parse_size,
)
from qbit_core.shared.torrent_states import (
    TorrentSnapshot,
    TorrentStateGroup,
    build_torrent_snapshot,
    classify_torrent_direction,
    classify_torrent_state,
    is_stopped_state,
    swarm_seed_count,
    timestamp_field,
    wasted_byte_count,
)

__all__ = [
    "AmbiguousTorrentHashError",
    "HashListError",
    "ListedHash",
    "UnknownListedHashError",
    "parse_hash_list",
    "Range",
    "ResolvedTorrent",
    "STATE_FILTER_VALUES",
    "Selection",
    "SelectorRanges",
    "TorrentSelectorError",
    "parse_selector_ranges",
    "SelectionRequest",
    "TorrentFilter",
    "describe_torrent_filter",
    "format_category_label",
    "normalize_tags",
    "normalize_tokens",
    "torrent_filter_to_dict",
    "validate_selection_request",
]

UNCATEGORIZED_LABEL = "(uncategorized)"
UNCATEGORIZED_FILTER_TOKEN = "uncategorized"

# The public `--state` vocabulary: exactly the values `classify_torrent_state`
# can return, so a filter value can never name a group the classifier
# itself would never produce. `completed`/`active`/`inactive` are
# deliberately NOT part of this vocabulary -- they have their own
# dedicated `TorrentFilter` fields (and CLI flags) instead of a second,
# overlapping spelling here.
STATE_FILTER_VALUES: frozenset[TorrentStateGroup] = frozenset(
    get_args(TorrentStateGroup)
)


@dataclass(frozen=True)
class ResolvedTorrent:
    """Identify one torrent resolved from a hash selector."""

    hash: str
    name: str


class TorrentSelectorError(QbitCoreError):
    """Base class for torrent hash selector errors."""


class InvalidTorrentSelectorError(TorrentSelectorError, ValueError):
    """Report an empty or otherwise malformed hash selector."""


class TorrentNotFoundError(TorrentSelectorError):
    """Report that no torrent matches the given hash selector."""

    def __init__(self, value: str) -> None:
        """Store the selector value that matched no torrent."""
        self.value = value
        super().__init__(f"No torrent matches hash '{value}'.")


class AmbiguousTorrentHashError(TorrentSelectorError):
    """Report that a hash prefix matches more than one torrent."""

    def __init__(
        self,
        value: str,
        candidates: tuple[ResolvedTorrent, ...],
    ) -> None:
        """Store the ambiguous selector and its sorted candidates."""
        self.value = value
        self.candidates = candidates
        super().__init__(
            f"Hash prefix '{value}' matches {len(candidates)} torrents."
        )


def whole_hash(torrent: Any) -> str:
    """The hash of a torrent in lowercase, whole for a v2 one: qBittorrent
    lists it by the first 40 characters."""
    listed = get_field_as_string(torrent, "hash").lower()
    whole = get_field_as_string(torrent, "infohash_v2").lower()
    return whole if listed and whole.startswith(listed) else listed


def resolve_torrent_hash(
    torrents: Iterable[Any],
    value: str,
) -> ResolvedTorrent:
    """Resolve a complete hash or unique hash prefix to one torrent.

    Matching is case-insensitive. Raises `InvalidTorrentSelectorError`
    for an empty selector, `TorrentNotFoundError` when nothing matches,
    and `AmbiguousTorrentHashError` when several torrents share the
    prefix (candidates sorted by hash, then name).
    """
    normalized_value = value.strip().lower()
    if normalized_value == "":
        raise InvalidTorrentSelectorError(
            "Provide a non-empty torrent hash or hash prefix."
        )

    candidates: list[ResolvedTorrent] = []
    for torrent in torrents:
        if whole_hash(torrent).startswith(normalized_value):
            candidates.append(
                ResolvedTorrent(
                    hash=get_field_as_string(torrent, "hash"),
                    name=get_field_as_string(torrent, "name"),
                )
            )

    if not candidates:
        raise TorrentNotFoundError(value)

    if len(candidates) > 1:
        candidates.sort(
            key=lambda candidate: (
                candidate.hash.lower(),
                candidate.name.casefold(),
            )
        )
        raise AmbiguousTorrentHashError(value, tuple(candidates))

    return candidates[0]


@dataclass(frozen=True)
class ListedHash:
    """One entry of a hash list, with the line it was read from.

    Without a line it was named on its own, and a message may quote it.
    """

    line: int | None
    value: str

    def __str__(self) -> str:
        if self.line is None:
            return f"Hash '{self.value}'"
        return f"Line {self.line} of the list"


class HashListError(TorrentSelectorError, ValueError):
    """Refuse a whole hash list, naming a line but never quoting it.

    A list read from the wrong file may hold a secret, so no message
    repeats what a line says.
    """


class UnknownListedHashError(HashListError):
    """Report a listed hash that matches no torrent."""


_HASH_PREFIX = re.compile(r"[0-9a-fA-F]{1,64}")
_LINE_END = re.compile(r"\r\n?|\n")


def parse_hash_list(text: str) -> tuple[ListedHash, ...]:
    """Read one torrent hash, or prefix, from each line of `text`.

    Only the first word of a line counts and blank lines are skipped.
    A repeated value keeps its first line. A list holding no hash is
    refused: it never stands for every torrent.
    """
    entries: dict[str, ListedHash] = {}
    # A carriage return alone ends a line too: read as blank space, it
    # would keep the first hash and drop the others without a word.
    for line, content in enumerate(_LINE_END.split(text), start=1):
        words = content.split(maxsplit=1)
        if not words:
            continue
        if _HASH_PREFIX.fullmatch(words[0]) is None:
            raise HashListError(
                f"Line {line} of the list does not start with a torrent hash."
            )
        value = words[0].lower()
        entries.setdefault(value, ListedHash(line, value))
    if not entries:
        raise HashListError("The list holds no torrent hash.")
    return tuple(entries.values())


@dataclass(frozen=True)
class Range[T: (int, float, datetime)]:
    """An inclusive bound on both sides; `None` means unconstrained.

    One type for every bounded family -- ratio, size, progress,
    transferred bytes, seeding time, added date -- so adding a bounded
    filter never means inventing a comparison rule.
    """

    min: T | None = None
    max: T | None = None

    @property
    def is_unset(self) -> bool:
        """Return whether this range constrains nothing."""
        return self.min is None and self.max is None

    @property
    def is_impossible(self) -> bool:
        """Return whether `min > max` makes this range unsatisfiable."""
        return (
            self.min is not None
            and self.max is not None
            and (self.min > self.max)
        )

    def contains(self, value: T | None) -> bool:
        """Return whether a known value falls inside the bounds.

        `None` means the source field was absent, null, unparsable or a
        qBittorrent "unset" sentinel. It never satisfies a bound that
        was actually posed: coercing an unknown size to `0` would make
        `--size-max` match torrents nobody meant to target. An unset
        range still matches everything, unknown value included -- no
        bound was asked for.
        """
        if self.is_unset:
            return True
        if value is None:
            return False
        if self.min is not None and value < self.min:
            return False
        if self.max is not None and value > self.max:
            return False
        return True


def normalize_tokens(values: Iterable[str]) -> tuple[str, ...]:
    """Strip, drop blanks and de-duplicate while preserving order.

    The one shared rule for every multi-value field a caller types by hand,
    so the CLI, a filter and a TUI field can't drift into three different
    definitions of "blank" or "duplicate". Tags go through `normalize_tags`.
    """
    return tuple(
        dict.fromkeys(value.strip() for value in values if value.strip() != "")
    )


def normalize_tags(values: Iterable[str]) -> tuple[str, ...]:
    """`normalize_tokens`, a comma separating tags as it does in
    qBittorrent: no tag can hold one."""
    return normalize_tokens(tag for value in values for tag in value.split(","))


class SelectorRanges(TypedDict):
    """The bounded criteria of a `TorrentFilter`, keyed by its fields."""

    ratio: Range[float]
    size: Range[int]
    progress: Range[float]
    uploaded: Range[int]
    seeding_time: Range[int]
    swarm_seeds: Range[int]
    wasted: Range[int]
    added: Range[datetime]
    completed_at: Range[datetime]
    last_activity: Range[datetime]


def parse_selector_ranges(
    *,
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
    now: datetime,
) -> SelectorRanges:
    """Parse the textual bounds of a selector into ranges.

    Only `None` leaves a bound open: any other text, an empty one
    included, is parsed, and refused when invalid. A relative window
    resolves against `now`.
    """
    return SelectorRanges(
        ratio=_parse_range(parse_ratio, ratio_min, ratio_max),
        size=_parse_range(parse_size, size_min, size_max),
        progress=_parse_range(parse_percentage, progress_min, progress_max),
        uploaded=_parse_range(parse_size, uploaded_min, uploaded_max),
        seeding_time=_parse_range(parse_duration, seeded_for, None),
        swarm_seeds=_parse_range(parse_seed_count, seeds_min, seeds_max),
        wasted=_parse_range(parse_size, wasted_min, None),
        added=_relative_window(older_than, newer_than, now),
        completed_at=_relative_window(completed_before, completed_within, now),
        last_activity=_relative_window(inactive_for, active_within, now),
    )


def _parse_range[T: (int, float)](
    parser: Callable[[str], T], lower: str | None, upper: str | None
) -> Range[T]:
    return Range(
        min=None if lower is None else parser(lower),
        max=None if upper is None else parser(upper),
    )


def _relative_window(
    at_least_ago: str | None, within: str | None, now: datetime
) -> Range[datetime]:
    lower, upper = parse_duration_window(at_least_ago, within, now=now)
    return Range(min=lower, max=upper)


@dataclass(frozen=True)
class TagCriterion:
    """Set membership over a torrent's tags, in the three useful shapes.

    A torrent carries several tags, so "has any of" and "has all of" are
    genuinely different questions -- unlike category or state, which are
    single-valued and need only `any_of`. Expressing both with three
    explicit fields keeps the model free of a boolean expression tree.

    Comparison is case-insensitive, matching how categories are already
    compared.
    """

    any_of: tuple[str, ...] = ()
    all_of: tuple[str, ...] = ()
    none_of: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        """Return whether this criterion constrains nothing."""
        return not (self.any_of or self.all_of or self.none_of)

    def matches(self, tags: Collection[str]) -> bool:
        """Evaluate the criterion against a torrent's tags."""
        present = {tag.casefold() for tag in tags}

        if self.any_of and not any(
            tag.casefold() in present for tag in self.any_of
        ):
            return False
        if not all(tag.casefold() in present for tag in self.all_of):
            return False
        if any(tag.casefold() in present for tag in self.none_of):
            return False
        return True


@dataclass(frozen=True)
class TorrentFilter:
    """Structured, Typer/Rich-free torrent selection criteria.

    Composition: repeated values inside one field combine with OR,
    different fields combine with AND, and every `*_excluded` field is
    an AND NOT applied after inclusion. Bounded fields are `Range`
    objects, inclusive on both sides.

    `trackers` and `trackers_excluded` are compared as `host` or
    `host:port`. `features.torrents.build_torrent_filter` reduces a URL to
    that, dropping the path and query where a passkey usually sits; the
    dataclass itself checks nothing. `added` holds *resolved* datetimes: a
    relative duration like `90d` is user intent, translated at the CLI
    boundary, so the filter itself stays comparable and serializable.

    `tracker_health` holds plain health tokens rather than the
    `TrackerHealth` enum: that enum belongs to
    `qbit_core.features.trackers`, and this module stays free of any
    dependency on `features/`. The vocabulary is validated in
    `features.torrents.build_torrent_filter`.
    """

    # --- identity and organisation
    categories: tuple[str, ...] = ()
    categories_excluded: tuple[str, ...] = ()
    tags: TagCriterion = TagCriterion()
    save_path_prefixes: tuple[str, ...] = ()
    save_paths_excluded: tuple[str, ...] = ()
    name_contains: tuple[str, ...] = ()
    name_excluded: tuple[str, ...] = ()
    name_regex: str | None = None

    # --- state
    states: tuple[TorrentStateGroup, ...] = ()
    states_excluded: tuple[TorrentStateGroup, ...] = ()
    completed: bool | None = None
    active: bool | None = None
    stalled: bool | None = None
    errored: bool | None = None
    private: bool | None = None

    # --- measures
    ratio: Range[float] = Range()
    size: Range[int] = Range()
    progress: Range[float] = Range()
    uploaded: Range[int] = Range()
    seeding_time: Range[int] = Range()
    swarm_seeds: Range[int] = Range()
    wasted: Range[int] = Range()
    added: Range[datetime] = Range()
    completed_at: Range[datetime] = Range()
    last_activity: Range[datetime] = Range()

    # --- trackers
    trackers: tuple[str, ...] = ()
    trackers_excluded: tuple[str, ...] = ()
    has_trackers: bool | None = None
    tracker_health: tuple[str, ...] = ()
    unregistered: bool = False

    # --- files on this disk
    # Given the whole library and the hashes the other criteria keep, the
    # ones with no hardlink outside it: core holds no disk reader here.
    not_hardlinked: (
        Callable[[Sequence[Any], Sequence[str]], Collection[str]] | None
    ) = None

    @property
    def is_empty(self) -> bool:
        """Return whether this filter would select every torrent.

        Compared against a default instance rather than enumerated
        field by field: an enumeration silently stops being true the
        day a field is added and forgotten, and "no filter" is exactly
        what must never be mistaken for "every torrent" on a mutation.
        """
        return self == TorrentFilter()

    def wasted_unreadable(self, torrents: Sequence[Any]) -> bool:
        """Whether a wasted bound here has no figure at all to read."""
        return (
            not self.wasted.is_unset
            and bool(torrents)
            and all(wasted_byte_count(torrent) is None for torrent in torrents)
        )

    @property
    def requires_inspection(self) -> bool:
        """Return whether resolving this filter needs the INSPECT stage.

        `has_trackers` is deliberately absent: `trackers_count` comes
        from the same bulk listing as everything else, so asking "does
        this torrent have any tracker at all" costs nothing. A seeder
        bound is narrowed on the listing, then confirmed by INSPECT.
        """
        return (
            any(getattr(self, name) for name in INSPECTION_ONLY_FILTER_FIELDS)
            or not self.swarm_seeds.is_unset
        )


# The criteria only the INSPECT stage resolves; the caller narrows the
# inspection on them, and `without_inspection_criteria` drops them.
INSPECTION_ONLY_FILTER_FIELDS: tuple[str, ...] = (
    "trackers",
    "trackers_excluded",
    "tracker_health",
    "unregistered",
)

# Every filter a `torrents_info()` call alone cannot resolve: the seeder
# bounds also need a tracker report.
TRACKER_DATA_FILTER_FIELDS: tuple[str, ...] = (
    *INSPECTION_ONLY_FILTER_FIELDS,
    "swarm_seeds",
)


EMPTY_TORRENT_FILTER = TorrentFilter()


def without_inspection_criteria(filters: TorrentFilter) -> TorrentFilter:
    """Return the filter without the criteria only INSPECT resolves.

    The single way to build the filter `select_and_inspect` receives.
    The seeder bounds stay: they narrow the listing before INSPECT
    confirms them.
    """
    defaults = TorrentFilter()
    return replace(
        filters,
        **{
            name: getattr(defaults, name)
            for name in INSPECTION_ONLY_FILTER_FIELDS
        },
    )


@dataclass(frozen=True)
class SelectionRequest:
    """What the operator asked to target, before any qBittorrent call.

    The single selection argument every layer passes around, so a
    future change to how criteria are expressed touches one type
    instead of every command signature. `filters` stays deliberately
    opaque here: combination semantics belong to `TorrentFilter`.
    """

    torrent_hash: str | None = None
    select_all: bool = False
    filters: TorrentFilter = field(default_factory=TorrentFilter)
    # `None` means no list was given; an empty list is refused.
    listed: tuple[ListedHash, ...] | None = None

    @property
    def requires_inspection(self) -> bool:
        """Return whether resolving this request needs an INSPECT pass."""
        return self.filters.requires_inspection

    @property
    def has_selector(self) -> bool:
        """Return whether the operator narrowed the request at all.

        `--all` counts as a selector: it names the whole library, but it
        is an explicit request about the torrents *present*. The single
        definition of "narrowed", so a reader (`torrents stats`) never
        recomputes it -- one value decides both what a report covers and
        which instance-wide call is worth making.
        """
        return (
            self.torrent_hash is not None
            or self.listed is not None
            or self.select_all
            or not self.filters.is_empty
        )


@dataclass(frozen=True)
class Selection:
    """The deterministic result of resolving a `SelectionRequest`.

    `matched` carries `TorrentSnapshot` -- the central torrent model --
    sorted by canonical name. `resolved_hash` is the complete infohash
    when `torrent_hash` selected the target (`None` otherwise, and also
    `None` when the hash matched nothing).
    """

    scanned: int
    matched: tuple[TorrentSnapshot, ...]
    request: SelectionRequest
    resolved_hash: str | None = None
    # A wasted bound was asked of a listing that carries no wasted data.
    wasted_unreported: bool = False
    # Per bound posed, how many torrents had no figure to compare with it,
    # among those the other cheap criteria keep. A bound with none is absent.
    unknown_figures: tuple[tuple[str, int], ...] = ()


# The bounded criteria of a filter, read from the type so none is forgotten.
_BOUNDS: tuple[str, ...] = tuple(
    item.name
    for item in fields(TorrentFilter)
    if isinstance(item.default, Range)
)
_DATE_BOUNDS = frozenset({"added", "completed_at", "last_activity"})


def _unknown_figures(
    torrents: Sequence[Any], filters: TorrentFilter
) -> tuple[tuple[str, int], ...]:
    """Count what each posed bound leaves out for want of a figure."""
    posed = [name for name in _BOUNDS if not getattr(filters, name).is_unset]
    if not posed:
        return ()
    unbounded: dict[str, Any] = {name: Range() for name in _BOUNDS}
    others = replace(filters, **unbounded)
    candidates = [
        torrent
        for torrent in torrents
        if matches_cheap_filters(torrent, others)
    ]
    counts: list[tuple[str, int]] = []
    for name in posed:
        lowest: Any = (
            datetime.min.replace(tzinfo=UTC)
            if name in _DATE_BOUNDS
            else float("-inf")
        )
        # Every known figure passes this bound: what fails it has none, as
        # the measures themselves read it.
        probe: dict[str, Any] = {name: Range(min=lowest)}
        any_figure = TorrentFilter(**probe)
        unknown = sum(
            not _matches_measures(torrent, any_figure) for torrent in candidates
        )
        if unknown:
            counts.append((name, unknown))
    return tuple(counts)


_RANGE_LABELS: tuple[tuple[str, str], ...] = (
    ("ratio", "ratio"),
    ("size", "size"),
    ("progress", "progress"),
    ("uploaded", "uploaded size"),
    ("seeding_time", "seeding time"),
    ("swarm_seeds", "seeder count"),
    ("wasted", "wasted size"),
)

_WINDOW_LABELS: tuple[tuple[str, str], ...] = (
    ("added", "added"),
    ("last_activity", "last activity"),
    ("completed_at", "completion"),
)

# Criterion, included field, excluded field, label.
_EXCLUSIONS: tuple[tuple[str, str, str, str], ...] = (
    ("categories", "categories", "categories_excluded", "category"),
    ("states", "states", "states_excluded", "state"),
    ("save_paths", "save_path_prefixes", "save_paths_excluded", "save path"),
    ("name", "name_contains", "name_excluded", "name"),
)


def validate_torrent_filter(filters: TorrentFilter) -> None:
    """Reject a contradictory filter, before any API call.

    Refused: bounds that leave nothing, a value both required and excluded,
    an invalid name pattern, and any tracker criterion next to "no tracker"
    (an exclusion there is redundant rather than empty). A combination that
    merely happens to match nothing on this instance (`--state seeding
    --incomplete`) is left to return zero results.
    """
    for attribute, label in _RANGE_LABELS:
        bounds: Range[Any] = getattr(filters, attribute)
        if bounds.is_impossible:
            raise InvalidInputError(
                f"The minimum {label} ({bounds.min}) is greater than the "
                f"maximum ({bounds.max}); no torrent can satisfy both.",
                code=RefusalCode.IMPOSSIBLE_RANGE,
                criterion=attribute,
                minimum=bounds.min,
                maximum=bounds.max,
            )

    for attribute, label in _WINDOW_LABELS:
        window: Range[datetime] = getattr(filters, attribute)
        if window.is_impossible:
            raise InvalidInputError(
                f"The two bounds on the {label} date describe an empty time "
                "window; no torrent can satisfy both.",
                code=RefusalCode.EMPTY_TIME_WINDOW,
                criterion=attribute,
            )

    for criterion, included, excluded, label in _EXCLUSIONS:
        _reject_overlap(
            getattr(filters, included),
            getattr(filters, excluded),
            criterion=criterion,
            label=label,
        )

    _reject_overlap(
        filters.tags.any_of + filters.tags.all_of,
        filters.tags.none_of,
        criterion="tags",
        label="tag",
    )

    if filters.trackers:
        _reject_overlap(
            filters.trackers,
            filters.trackers_excluded,
            criterion="trackers",
            label="tracker",
        )
        if filters.has_trackers is False:
            raise InvalidInputError(
                "A torrent cannot both have no tracker and announce to one.",
                code=RefusalCode.NO_TRACKER_WITH_TRACKER,
            )

    if filters.has_trackers is False and filters.trackers_excluded:
        raise InvalidInputError(
            "Excluding a tracker is redundant when asking for torrents with "
            "no tracker: they announce to none of them.",
            code=RefusalCode.NO_TRACKER_WITH_EXCLUSION,
        )

    if filters.has_trackers is False and filters.tracker_health:
        raise InvalidInputError(
            "A torrent with no tracker has no tracker health.",
            code=RefusalCode.NO_TRACKER_WITH_HEALTH,
        )

    if filters.has_trackers is False and filters.unregistered:
        raise InvalidInputError(
            "A torrent with no tracker is not unregistered from one.",
            code=RefusalCode.NO_TRACKER_WITH_UNREGISTERED,
        )

    if filters.name_regex is not None:
        try:
            re.compile(filters.name_regex)
        except (re.error, RecursionError) as error:
            reason = (
                "too many nested groups"
                if isinstance(error, RecursionError)
                else str(error)
            )
            raise InvalidInputError(
                "The name pattern is not a valid regular expression: "
                f"{reason}.",
                code=RefusalCode.INVALID_NAME_PATTERN,
                reason=reason,
            ) from None


def _reject_overlap(
    included: Collection[str],
    excluded: Collection[str],
    *,
    criterion: str,
    label: str,
) -> None:
    """Reject a value asked for and excluded at once.

    Never a deliberate request, and silently returning zero results
    would hide the typo behind a plausible-looking empty selection.
    """
    overlap = sorted(
        {value.casefold() for value in included}
        & {value.casefold() for value in excluded}
    )
    if overlap:
        raise InvalidInputError(
            f"'{overlap[0]}' is both required and excluded by the {label} "
            "filter; no torrent can satisfy both.",
            code=RefusalCode.REQUIRED_AND_EXCLUDED,
            criterion=criterion,
            value=overlap[0],
        )


def validate_selection_request(request: SelectionRequest) -> None:
    """Ensure a mutation selector is safe and unambiguous.

    A hash never combines with `select_all` or a filter; `select_all` (an
    explicit acknowledgement of whole-instance scope) never combines
    with a filter either. Otherwise one or more filters may define the
    selection, but `SelectionRequest.has_selector` must hold -- no
    selector can silently mean the whole seedbox. That property is read
    from the request, never re-derived here: two spellings of "the
    operator narrowed nothing" would eventually disagree.

    A hash list stands alone in the same way, and an empty one is
    refused.
    """
    if request.listed is not None:
        if (
            request.torrent_hash is not None
            or request.select_all
            or not request.filters.is_empty
        ):
            raise InvalidInputError(
                "A list of hashes must be the only selector.",
                code=RefusalCode.HASH_LIST_NOT_ALONE,
            )
        if not request.listed:
            raise HashListError("The list holds no torrent hash.")
        return

    if request.torrent_hash is not None:
        if request.select_all or not request.filters.is_empty:
            raise InvalidInputError(
                "A torrent hash must be the only selector.",
                code=RefusalCode.HASH_NOT_ALONE,
            )
        return

    if request.select_all:
        if not request.filters.is_empty:
            raise InvalidInputError(
                "Selecting every torrent does not combine with a filter.",
                code=RefusalCode.ALL_NOT_ALONE,
            )
        return

    if not request.has_selector:
        raise InvalidInputError(
            "Name a torrent hash, every torrent, or at least one filter.",
            code=RefusalCode.NO_SELECTOR,
        )


def select_from_items(
    torrents: Sequence[Any],
    request: SelectionRequest,
    *,
    snapshots: Sequence[TorrentSnapshot] | None = None,
) -> Selection:
    """Apply the cheap, `torrents_info()`-shaped criteria in memory.

    Never calls the qBittorrent API. Resolves `torrent_hash` when set
    (an unmatched hash yields zero matches rather than raising, so it
    flows through the same no-match path as any other selector; an
    ambiguous prefix raises `AmbiguousTorrentHashError` before anything
    can be planned). Cannot resolve a `tracker` criterion -- that needs
    the INSPECT stage; callers must narrow afterwards.

    `snapshots`, when given, are `torrents` already built, in the same
    order: the criteria then pick among them instead of building again.
    """
    if request.listed is not None:
        return _select_listed(torrents, request.listed, request)
    if request.torrent_hash is not None:
        return _select_by_hash(torrents, request)

    effective = EMPTY_TORRENT_FILTER if request.select_all else request.filters
    links = effective.not_hardlinked
    effective = replace(effective, not_hardlinked=None)
    if snapshots is None:
        matched = [
            build_torrent_snapshot(torrent)
            for torrent in torrents
            if matches_cheap_filters(torrent, effective)
        ]
    else:
        matched = [
            snapshot
            for torrent, snapshot in zip(torrents, snapshots, strict=True)
            if matches_cheap_filters(torrent, effective)
        ]
    if links is not None:
        # The whole listing: a torrent the other criteria leave out still
        # counts as holding a link.
        kept = set(links(torrents, [snapshot.hash for snapshot in matched]))
        matched = [snapshot for snapshot in matched if snapshot.hash in kept]

    return Selection(
        scanned=len(torrents),
        matched=_sorted_by_name(matched),
        request=request,
        wasted_unreported=effective.wasted_unreadable(torrents),
        unknown_figures=_unknown_figures(torrents, effective),
    )


def _select_listed(
    torrents: Sequence[Any],
    listed: tuple[ListedHash, ...],
    request: SelectionRequest,
) -> Selection:
    """Select exactly the listed torrents, or refuse the whole list.

    Raises on the first entry that matches no torrent or several, so no
    part of a list is ever acted on alone.
    """
    if not listed:
        raise HashListError("The list holds no torrent hash.")

    by_hash: dict[str, Any] = {}
    for torrent in torrents:
        torrent_hash = whole_hash(torrent)
        if torrent_hash:
            by_hash[torrent_hash] = torrent
    known = sorted(by_hash)

    wanted: dict[str, None] = {}
    for entry in listed:
        value = entry.value.lower()
        start = bisect_left(known, value)
        # "g" sorts after every hexadecimal digit.
        end = bisect_left(known, value + "g", lo=start)
        if value == "" or end == start:
            raise UnknownListedHashError(f"{entry} matches no torrent.")
        if end - start > 1:
            raise HashListError(f"{entry} matches {end - start} torrents.")
        wanted[known[start]] = None

    return Selection(
        scanned=len(torrents),
        matched=_sorted_by_name(
            [build_torrent_snapshot(by_hash[key]) for key in wanted]
        ),
        request=request,
    )


def _select_by_hash(
    torrents: Sequence[Any],
    request: SelectionRequest,
) -> Selection:
    """Resolve a hash selector to at most one torrent."""
    assert request.torrent_hash is not None
    try:
        resolved = resolve_torrent_hash(torrents, request.torrent_hash)
    except TorrentNotFoundError:
        return Selection(scanned=len(torrents), matched=(), request=request)

    matched = tuple(
        build_torrent_snapshot(torrent)
        for torrent in torrents
        if get_field_as_string(torrent, "hash").lower() == resolved.hash.lower()
    )

    return Selection(
        scanned=len(torrents),
        matched=matched,
        request=request,
        resolved_hash=resolved.hash,
    )


def matches_cheap_filters(torrent: Any, filters: TorrentFilter) -> bool:
    """Return whether a torrent matches every `torrents_info()`-only filter.

    Ignores every `INSPECTION_ONLY_FILTER_FIELDS` criterion and the
    tracker report a seeder bound needs: callers that set one must
    narrow the result after the INSPECT stage.

    Raises `ValueError` for `not_hardlinked`, which only the whole library
    answers: ignoring it would widen the selection.
    """
    if filters.not_hardlinked is not None:
        raise ValueError("not_hardlinked is judged over a whole library")
    return (
        _matches_organisation(torrent, filters)
        and _matches_name(torrent, filters)
        and _matches_state(torrent, filters)
        and _matches_measures(torrent, filters)
    )


def _matches_organisation(torrent: Any, filters: TorrentFilter) -> bool:
    """Category, tags, save path and their exclusions."""
    if filters.categories or filters.categories_excluded:
        torrent_category = get_field_as_string(torrent, "category")
        if filters.categories and not any(
            category_matches(torrent_category, category)
            for category in filters.categories
        ):
            return False
        if any(
            category_matches(torrent_category, category)
            for category in filters.categories_excluded
        ):
            return False

    if not filters.tags.is_empty and not filters.tags.matches(
        get_field_as_tag_list(torrent)
    ):
        return False

    if filters.save_path_prefixes or filters.save_paths_excluded:
        save_path = get_field_as_string(torrent, "save_path")
        if filters.save_path_prefixes and not any(
            _is_under_path(save_path, prefix)
            for prefix in filters.save_path_prefixes
        ):
            return False
        if any(
            _is_under_path(save_path, prefix)
            for prefix in filters.save_paths_excluded
        ):
            return False

    return True


def _matches_name(torrent: Any, filters: TorrentFilter) -> bool:
    """Substring and regular-expression matching over the torrent name.

    Substrings are case-insensitive (a torrent name's capitalization is
    not something an operator should have to reproduce); the regular
    expression is not, so a pattern stays exactly what the user wrote --
    inline `(?i)` remains available.
    """
    if not (
        filters.name_contains or filters.name_excluded or filters.name_regex
    ):
        return True

    name = get_field_as_string(torrent, "name")
    folded = name.casefold()

    if filters.name_contains and not any(
        needle.casefold() in folded for needle in filters.name_contains
    ):
        return False
    if any(needle.casefold() in folded for needle in filters.name_excluded):
        return False
    if filters.name_regex is not None and (
        re.search(filters.name_regex, name) is None
    ):
        return False

    return True


def _matches_state(torrent: Any, filters: TorrentFilter) -> bool:
    """State group, its exclusions, and the derived state aliases.

    Enforces the unknown-never-matches rule: a torrent whose `state` or
    `progress` qBittorrent did not report satisfies no criterion built
    on it. Reading an absent `progress` as `0`, or an absent `state` as
    not stopped, would widen a destructive selection with a value nobody
    reported.

    Exclusions stay "no match, nothing excluded": an unknown state is
    not proof of being refused. `state` and `progress` are each read
    only when a criterion actually needs them, matching
    `_matches_measures`'s guard: reading either for nothing is a cost
    paid by every torrent, on every call, when most filters leave this
    whole family unset.
    """
    needs_state = bool(
        filters.states
        or filters.states_excluded
        or filters.active is not None
        or filters.stalled is not None
        or filters.errored is not None
    )
    state = _known_state(torrent) if needs_state else None
    group = None
    if state is not None:
        rate = get_optional_int(torrent, "dlspeed")
        group = classify_torrent_state(state, rate)

    if filters.states and group not in filters.states:
        return False
    # Excluding a direction still excludes its stopped torrents: a narrower
    # `--state` must never widen what `--exclude-state` leaves selected. A
    # forced download is excluded with the others, whatever its rate.
    if state is not None and not {
        group,
        classify_torrent_direction(state),
    }.isdisjoint(filters.states_excluded):
        return False

    if filters.completed is not None:
        progress = get_optional_float(torrent, "progress")
        if progress is None or (progress >= 1.0) != filters.completed:
            return False

    if filters.active is not None:
        if state is None or (not is_stopped_state(state)) != filters.active:
            return False

    if filters.stalled is not None:
        if group is None or (group == "stalled") != filters.stalled:
            return False

    if filters.errored is not None:
        if group is None or (group == "errored") != filters.errored:
            return False

    if filters.private is not None and (
        get_optional_bool(torrent, "private") is not filters.private
    ):
        return False

    return True


def _known_state(torrent: Any) -> str | None:
    """Return the reported raw state, or `None` when there is none.

    A blank state is treated as absent: qBittorrent never reports one,
    so an empty string means the field was missing or null rather than
    naming a real state.
    """
    raw = get_optional_field(torrent, "state")
    if not isinstance(raw, str) or raw.strip() == "":
        return None
    return raw


def _matches_measures(torrent: Any, filters: TorrentFilter) -> bool:
    """Bounded numeric predicates and the cheap tracker-presence check.

    Every value is read through the optional accessors, so an absent,
    null, unparsable or sentinel field reads as unknown and satisfies no
    bound. Each bound is checked for `is_unset` before the
    field is even read: an unset `Range` matches everything regardless
    of the value, so reading it would cost a field access for nothing --
    paid by every torrent, on every call, when most filters leave most
    measures unbounded.
    """
    if not filters.ratio.is_unset and not filters.ratio.contains(
        get_optional_float(torrent, "ratio", sentinels=UNSET_NUMERIC)
    ):
        return False

    if not filters.size.is_unset and not filters.size.contains(
        get_optional_int(torrent, "size", sentinels=UNSET_NUMERIC)
    ):
        return False

    if not filters.progress.is_unset and not filters.progress.contains(
        get_optional_float(torrent, "progress", sentinels=UNSET_NUMERIC)
    ):
        return False

    if not filters.uploaded.is_unset and not filters.uploaded.contains(
        get_optional_int(torrent, "uploaded", sentinels=UNSET_NUMERIC)
    ):
        return False

    if not filters.seeding_time.is_unset and not filters.seeding_time.contains(
        get_optional_int(torrent, "seeding_time", sentinels=UNSET_NUMERIC)
    ):
        return False

    if not filters.swarm_seeds.is_unset and not filters.swarm_seeds.contains(
        swarm_seed_count(torrent)
    ):
        return False

    if not filters.wasted.is_unset and not filters.wasted.contains(
        wasted_byte_count(torrent)
    ):
        return False

    if not filters.added.is_unset and not filters.added.contains(
        timestamp_field(torrent, "added_on")
    ):
        return False

    # `-1` is qBittorrent's "never completed" marker, observed on every
    # tested version -- so an unfinished torrent is unknown here and
    # matches no completion bound, rather than pretending to have
    # finished at the epoch.
    if not filters.completed_at.is_unset and not filters.completed_at.contains(
        timestamp_field(torrent, "completion_on")
    ):
        return False

    if (
        not filters.last_activity.is_unset
        and not filters.last_activity.contains(
            timestamp_field(torrent, "last_activity")
        )
    ):
        return False

    if filters.has_trackers is not None:
        count = get_optional_int(
            torrent, "trackers_count", sentinels=UNSET_NUMERIC
        )
        if count is None or (count > 0) != filters.has_trackers:
            return False

    return True


def _is_under_path(save_path: str, prefix: str) -> bool:
    """Return whether `save_path` is `prefix` or lives beneath it.

    Case-sensitive; only a trailing separator is normalized (`/data` and
    `/data/` are the same directory). Nothing else is rewritten: resolving
    or case-folding a path would disagree with what qBittorrent reports.
    The separator check is what stops `/downloads` from matching
    `/downloads-old`.
    """
    boundary = prefix.rstrip("/")
    if boundary == "":
        # `/` (or a blank prefix) names no meaningful subtree to filter on.
        return False
    target = save_path.rstrip("/")
    return target == boundary or target.startswith(f"{boundary}/")


def category_matches(torrent_category: str, requested_category: str) -> bool:
    """Return whether a torrent category matches the requested filter.

    Accepts either public uncategorized token: the bare word
    (`uncategorized`, the filter value users type) or the display label
    (`(uncategorized)`, what commands render) -- both are documented,
    interchangeable ways to request uncategorized torrents.
    """
    normalized_request = requested_category.strip().casefold()
    if normalized_request in {
        UNCATEGORIZED_LABEL.casefold(),
        UNCATEGORIZED_FILTER_TOKEN,
    }:
        return torrent_category.strip() == ""

    return torrent_category.casefold() == normalized_request


def format_category_label(category: str) -> str:
    """Normalize category labels for display and comparison."""
    if category.strip() == "":
        return UNCATEGORIZED_LABEL

    return category.strip()


def torrent_filter_to_dict(filters: TorrentFilter) -> dict[str, Any]:
    """Build a stable, JSON-safe representation of a torrent filter.

    `tracker` is kept for compatibility as a *projection* of `trackers`,
    which is authoritative: the single requested host when exactly one
    was given, `null` otherwise. It is deliberately `null` rather than
    the first of several -- a script reading the old key then sees
    either the value it expected or nothing, never a partial answer
    that looks like a complete one.

    Durations serialize as whole seconds and sizes as bytes, matching
    how the filter stores them; `added` serializes as resolved ISO-8601
    instants, because a relative `90d` is user intent that belongs to
    the layer holding the request, not to the resolved filter.
    """
    document: dict[str, Any] = {
        "categories": list(filters.categories),
        "categories_excluded": list(filters.categories_excluded),
        "tags": {
            "any_of": list(filters.tags.any_of),
            "all_of": list(filters.tags.all_of),
            "none_of": list(filters.tags.none_of),
        },
        "save_paths": list(filters.save_path_prefixes),
        "save_paths_excluded": list(filters.save_paths_excluded),
        "name_contains": list(filters.name_contains),
        "name_excluded": list(filters.name_excluded),
        "name_regex": filters.name_regex,
        "states": list(filters.states),
        "states_excluded": list(filters.states_excluded),
        "completed": filters.completed,
        "active": filters.active,
        "stalled": filters.stalled,
        "errored": filters.errored,
        "private": filters.private,
        "ratio": _range_to_dict(filters.ratio),
        "size": _range_to_dict(filters.size),
        "progress": _range_to_dict(filters.progress),
        "uploaded": _range_to_dict(filters.uploaded),
        "seeding_time": _range_to_dict(filters.seeding_time),
        "swarm_seeds": _range_to_dict(filters.swarm_seeds),
        "wasted": _range_to_dict(filters.wasted),
        "added": _range_to_dict(filters.added),
        "completed_at": _range_to_dict(filters.completed_at),
        "last_activity": _range_to_dict(filters.last_activity),
        "tracker": filters.trackers[0] if len(filters.trackers) == 1 else None,
        "trackers": list(filters.trackers),
        "trackers_excluded": list(filters.trackers_excluded),
        "has_trackers": filters.has_trackers,
        "tracker_health": list(filters.tracker_health),
        "unregistered": filters.unregistered,
    }
    # Only when asked: the documents of other selections do not change.
    if filters.not_hardlinked is not None:
        document["not_hardlinked"] = True
    return document


def _range_to_dict(bounds: Range[Any]) -> dict[str, Any]:
    """Serialize one range, rendering datetimes as ISO-8601 instants."""
    return {
        "min": _serializable_bound(bounds.min),
        "max": _serializable_bound(bounds.max),
    }


def _serializable_bound(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def describe_torrent_filter(filters: TorrentFilter) -> str:
    """Build a concise, deterministic human description of a torrent filter.

    Renders only the families actually set, in a fixed order, so the
    same filter always reads the same way. Values are echoed as held:
    `build_torrent_filter` reduces a tracker URL to host and port, so a
    passkey in its path or query is not repeated.

    Bounds render their stored value (bytes, seconds, ISO instants)
    rather than the operator's `10GiB`/`90d` shorthand: this line is an
    echo of what will actually be matched, and the resolved value is the
    one that decides.
    """
    parts: list[str] = []

    _append_values(parts, "category", filters.categories)
    _append_values(parts, "exclude-category", filters.categories_excluded)
    _append_values(parts, "tag", filters.tags.any_of)
    _append_values(parts, "tag-all", filters.tags.all_of)
    _append_values(parts, "exclude-tag", filters.tags.none_of)
    _append_values(parts, "save-path", filters.save_path_prefixes)
    _append_values(parts, "exclude-save-path", filters.save_paths_excluded)
    _append_values(parts, "name-contains", filters.name_contains)
    _append_values(parts, "exclude-name", filters.name_excluded)
    if filters.name_regex is not None:
        parts.append(f"name-regex={filters.name_regex}")
    _append_values(parts, "state", filters.states)
    _append_values(parts, "exclude-state", filters.states_excluded)

    if filters.completed is not None:
        parts.append("completed" if filters.completed else "incomplete")
    if filters.active is not None:
        parts.append("active" if filters.active else "inactive")
    if filters.stalled is not None:
        parts.append("stalled")
    if filters.errored is not None:
        parts.append("errored")
    if filters.private is not None:
        parts.append("private" if filters.private else "public")

    _append_bounds(parts, "ratio", filters.ratio)
    _append_bounds(parts, "size", filters.size)
    _append_bounds(parts, "progress", filters.progress)
    _append_bounds(parts, "uploaded", filters.uploaded)
    _append_bounds(parts, "seeding-time", filters.seeding_time)
    _append_bounds(parts, "seeds", filters.swarm_seeds)
    _append_bounds(parts, "wasted", filters.wasted)
    _append_bounds(parts, "added", filters.added)
    _append_bounds(parts, "completed-at", filters.completed_at)
    _append_bounds(parts, "last-activity", filters.last_activity)

    _append_values(parts, "tracker", filters.trackers)
    _append_values(parts, "exclude-tracker", filters.trackers_excluded)
    _append_values(parts, "tracker-health", filters.tracker_health)
    if filters.unregistered:
        parts.append("unregistered")
    if filters.not_hardlinked is not None:
        parts.append("not-hardlinked")
    if filters.has_trackers is not None:
        parts.append("has-tracker" if filters.has_trackers else "no-tracker")

    return ", ".join(parts) if parts else "none"


def _append_values(parts: list[str], label: str, values: Sequence[str]) -> None:
    """Render one repeatable family as `label=a|b`, or nothing when unset."""
    if values:
        parts.append(f"{label}=" + "|".join(values))


def _append_bounds(parts: list[str], label: str, bounds: Range[Any]) -> None:
    """Render each posed bound separately, so `>=` and `<=` stay explicit."""
    if bounds.min is not None:
        parts.append(f"{label}>={_serializable_bound(bounds.min)}")
    if bounds.max is not None:
        parts.append(f"{label}<={_serializable_bound(bounds.max)}")


def _sorted_by_name(
    snapshots: Sequence[TorrentSnapshot],
) -> tuple[TorrentSnapshot, ...]:
    return tuple(sorted(snapshots, key=lambda item: item.name.casefold()))

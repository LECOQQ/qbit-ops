"""`FiltersDraft` -- the filters modal's model, entirely free of Textual.

The modal commits on `Apply` rather than filtering live, so what a
user has typed and what is actually applied are two different values
that must be able to disagree -- a plain dataclass of strings compared
against another is what makes that comparison possible without
touching a single widget.

Every one of `TorrentFilter`'s 29 fields is reachable here except the
four `INSPECTION_ONLY_FILTER_FIELDS`, which the `Trackers` pane
declares CLI-only instead of exposing (see `PANE_FIELDS` and
`CLI_ONLY_TORRENT_FILTER_FIELDS` below; `tests/test_tui_filter_form.py`
derives the 29 from `dataclasses.fields(TorrentFilter)`, so a field
added there cannot be silently left unclassified).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

from qbit_core.features.torrents import build_torrent_filter
from qbit_core.shared.parsers import format_exact_duration, parse_percentage
from qbit_core.shared.selection import TorrentFilter, parse_selector_ranges


def _csv(value: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _join(values: tuple[str, ...]) -> str:
    return ", ".join(values)


def _given(text: str) -> str | None:
    """A blank form field is a selector option not given."""
    return text.strip() or None


def _format_ago(
    moment: datetime | None, *, now: datetime, round_up: bool
) -> str:
    """The time from `moment` to `now`, as `parse_duration` reads it.

    Round up an "at least" bound and down a "within" one, so that the
    fraction of a second dropped never widens the selection. A moment
    still ahead of `now` reads `0s`.
    """
    if moment is None:
        return ""
    elapsed, second = now - moment, timedelta(seconds=1)
    seconds = -(-elapsed // second) if round_up else elapsed // second
    return format_exact_duration(max(seconds, 0))


# Each date field of the form, and the `TorrentFilter` bound it stands
# for: "at least N ago" is the upper end of a window.
_DATE_BOUNDS: dict[
    str,
    tuple[
        Literal["added", "completed_at", "last_activity"],
        Literal["min", "max"],
    ],
] = {
    "added_min": ("added", "max"),
    "added_max": ("added", "min"),
    "completed_at_min": ("completed_at", "max"),
    "completed_at_max": ("completed_at", "min"),
    "last_activity_min": ("last_activity", "max"),
    "last_activity_max": ("last_activity", "min"),
}


def _date_bound(filters: TorrentFilter, name: str) -> datetime | None:
    family, edge = _DATE_BOUNDS[name]
    return getattr(getattr(filters, family), edge)


@dataclass
class FiltersDraft:
    """Every editable `TorrentFilter` control, as the raw text (or
    tri-state/bool) a widget holds -- never a `TorrentFilter` itself,
    so a half-typed value can be held and shown without parsing it."""

    # -- organisation
    categories: str = ""
    categories_excluded: str = ""
    tags_any: str = ""
    tags_all: str = ""
    tags_none: str = ""
    save_paths: str = ""
    save_paths_excluded: str = ""
    name_contains: str = ""
    name_excluded: str = ""
    name_regex: str = ""

    # -- state
    states: str = ""
    states_excluded: str = ""
    completed: int = 0  # 0 any, 1 completed, 2 incomplete
    active: int = 0  # 0 any, 1 active, 2 inactive
    private: int = 0  # 0 any, 1 private, 2 public
    stalled: bool = False
    errored: bool = False

    # -- measures
    ratio_min: str = ""
    ratio_max: str = ""
    size_min: str = ""
    size_max: str = ""
    progress_min: str = ""
    progress_max: str = ""
    uploaded_min: str = ""
    uploaded_max: str = ""
    added_min: str = ""
    added_max: str = ""
    completed_at_min: str = ""
    completed_at_max: str = ""
    last_activity_min: str = ""
    last_activity_max: str = ""
    seeded_for: str = ""
    seeds_min: str = ""
    seeds_max: str = ""

    # -- trackers (the one exposed field; the other four are CLI-only)
    no_trackers: bool = False

    def __post_init__(self) -> None:
        # Not a dataclass field, which would make it a form control.
        self._kept: dict[str, tuple[object, object]] = {}

    def keep(self, filters: TorrentFilter) -> None:
        """Tie each field's current value to what it stands for in `filters`.

        The text then stays as typed without counting as an edit, and
        `to_filter` returns a date's very bound for as long as its text
        is left alone, however much time has passed.
        """
        self._kept = {
            name: (getattr(self, name), anchor)
            for name, anchor in _anchors(filters).items()
        }

    def is_edited(self, name: str, anchor: object) -> bool:
        """Whether field `name` no longer stands for `anchor` (`_anchors`)."""
        value = getattr(self, name)
        return value != anchor and self._kept.get(name) != (value, anchor)

    def to_filter(self, *, now: datetime | None = None) -> TorrentFilter:
        """Parse every field and assemble one validated `TorrentFilter`.

        Raises `InvalidInputError`/`ValueError` on the first unparsable
        or contradictory value -- the same exceptions
        `build_torrent_filter` already raises, never reformulated here.
        """
        moment = now or datetime.now(tz=UTC)
        kept = {
            name: anchor
            for name, (text, anchor) in self._kept.items()
            if name in _DATE_BOUNDS and anchor and getattr(self, name) == text
        }

        def typed(name: str) -> str | None:
            return None if name in kept else _given(getattr(self, name))

        ranges = parse_selector_ranges(
            ratio_min=_given(self.ratio_min),
            ratio_max=_given(self.ratio_max),
            size_min=_given(self.size_min),
            size_max=_given(self.size_max),
            progress_min=_given(self.progress_min),
            progress_max=_given(self.progress_max),
            uploaded_min=_given(self.uploaded_min),
            uploaded_max=_given(self.uploaded_max),
            seeded_for=_given(self.seeded_for),
            seeds_min=_given(self.seeds_min),
            seeds_max=_given(self.seeds_max),
            older_than=typed("added_min"),
            newer_than=typed("added_max"),
            completed_before=typed("completed_at_min"),
            completed_within=typed("completed_at_max"),
            inactive_for=typed("last_activity_min"),
            active_within=typed("last_activity_max"),
            now=moment,
        )
        # Before the validation below, which compares the two ends.
        for name, bound in kept.items():
            family, edge = _DATE_BOUNDS[name]
            ranges[family] = replace(ranges[family], **{edge: bound})

        return build_torrent_filter(
            categories=_csv(self.categories),
            categories_excluded=_csv(self.categories_excluded),
            tags_any=_csv(self.tags_any),
            tags_all=_csv(self.tags_all),
            tags_excluded=_csv(self.tags_none),
            save_paths=_csv(self.save_paths),
            save_paths_excluded=_csv(self.save_paths_excluded),
            name_contains=_csv(self.name_contains),
            name_excluded=_csv(self.name_excluded),
            name_regex=self.name_regex.strip() or None,
            states=_csv(self.states),
            states_excluded=_csv(self.states_excluded),
            has_trackers=False if self.no_trackers else None,
            completed=self.completed == 1,
            incomplete=self.completed == 2,
            active=self.active == 1,
            inactive=self.active == 2,
            stalled=self.stalled,
            errored=self.errored,
            private=(
                True
                if self.private == 1
                else (False if self.private == 2 else None)
            ),
            **ranges,
        )

    @classmethod
    def from_filter(
        cls, filters: TorrentFilter, *, now: datetime | None = None
    ) -> FiltersDraft:
        """The reverse rendering, used to pre-fill an already-applied
        filter when `FiltersScreen` opens. Dates read as the time
        elapsed since their bound, which `keep` holds on to."""
        draft = cls._render(filters, now=now or datetime.now(tz=UTC))
        draft.keep(filters)
        return draft

    @classmethod
    def _render(cls, filters: TorrentFilter, *, now: datetime) -> FiltersDraft:
        def ago(name: str) -> str:
            # A `*_min` field is an "at least" bound, a `*_max` a "within".
            return _format_ago(
                _date_bound(filters, name),
                now=now,
                round_up=name.endswith("_min"),
            )

        return cls(
            categories=_join(filters.categories),
            categories_excluded=_join(filters.categories_excluded),
            tags_any=_join(filters.tags.any_of),
            tags_all=_join(filters.tags.all_of),
            tags_none=_join(filters.tags.none_of),
            save_paths=_join(filters.save_path_prefixes),
            save_paths_excluded=_join(filters.save_paths_excluded),
            name_contains=_join(filters.name_contains),
            name_excluded=_join(filters.name_excluded),
            name_regex=filters.name_regex or "",
            states=_join(filters.states),
            states_excluded=_join(filters.states_excluded),
            completed=(
                1
                if filters.completed is True
                else (2 if filters.completed is False else 0)
            ),
            active=(
                1
                if filters.active is True
                else (2 if filters.active is False else 0)
            ),
            private=(
                1
                if filters.private is True
                else (2 if filters.private is False else 0)
            ),
            stalled=bool(filters.stalled),
            errored=bool(filters.errored),
            ratio_min=_str(filters.ratio.min),
            ratio_max=_str(filters.ratio.max),
            size_min=_str(filters.size.min),
            size_max=_str(filters.size.max),
            progress_min=_percent_str(filters.progress.min),
            progress_max=_percent_str(filters.progress.max),
            uploaded_min=_str(filters.uploaded.min),
            uploaded_max=_str(filters.uploaded.max),
            added_min=ago("added_min"),
            added_max=ago("added_max"),
            completed_at_min=ago("completed_at_min"),
            completed_at_max=ago("completed_at_max"),
            last_activity_min=ago("last_activity_min"),
            last_activity_max=ago("last_activity_max"),
            seeded_for=_duration_str(filters.seeding_time.min),
            seeds_min=_str(filters.swarm_seeds.min),
            seeds_max=_str(filters.swarm_seeds.max),
            no_trackers=filters.has_trackers is False,
        )


def _anchors(filters: TorrentFilter) -> dict[str, object]:
    """What each form field stands for in `filters`: a date's bound (its
    rendering moves with the clock), any other field's rendering."""
    anchors = asdict(FiltersDraft._render(filters, now=datetime.now(tz=UTC)))
    for name in _DATE_BOUNDS:
        anchors[name] = _date_bound(filters, name) or ""
    return anchors


def _str(value: object | None) -> str:
    return "" if value is None else str(value)


def _duration_str(seconds: int | None) -> str:
    return "" if seconds is None else format_exact_duration(seconds)


def _percent_str(value: float | None) -> str:
    """`value` as a percentage, or as a fraction when the percentage would
    not parse back to the very same bound."""
    if value is None:
        return ""
    percent = f"{value * 100:.15g}%"
    return percent if parse_percentage(percent) == value else repr(value)


# Pane name, its border-strip abbreviation, and the `FiltersDraft`
# fields it owns -- the single map every pending/count computation and
# every widget layout walks, so a field can only ever live in one pane.
ORGANISATION_FIELDS: tuple[str, ...] = (
    "categories",
    "categories_excluded",
    "tags_any",
    "tags_all",
    "tags_none",
    "save_paths",
    "save_paths_excluded",
    "name_contains",
    "name_excluded",
    "name_regex",
)
STATE_FIELDS: tuple[str, ...] = (
    "states",
    "states_excluded",
    "completed",
    "active",
    "private",
    "stalled",
    "errored",
)
MEASURES_FIELDS: tuple[str, ...] = (
    "ratio_min",
    "ratio_max",
    "size_min",
    "size_max",
    "progress_min",
    "progress_max",
    "uploaded_min",
    "uploaded_max",
    "added_min",
    "added_max",
    "completed_at_min",
    "completed_at_max",
    "last_activity_min",
    "last_activity_max",
    "seeded_for",
    "seeds_min",
    "seeds_max",
)
TRACKERS_FIELDS: tuple[str, ...] = ("no_trackers",)

PANE_NAMES: tuple[str, ...] = ("Organisation", "State", "Measures", "Trackers")
PANE_ABBREVIATIONS: dict[str, str] = {
    "Organisation": "Org",
    "State": "Sta",
    "Measures": "Mea",
    "Trackers": "Trk",
}
PANE_FIELDS: dict[str, tuple[str, ...]] = {
    "Organisation": ORGANISATION_FIELDS,
    "State": STATE_FIELDS,
    "Measures": MEASURES_FIELDS,
    "Trackers": TRACKERS_FIELDS,
}

# `TorrentFilter` fields the Trackers pane declares CLI-only instead of
# exposing -- checked for exact equality against
# `INSPECTION_ONLY_FILTER_FIELDS` by `tests/test_tui_filter_form.py`,
# never assumed to still match it.
CLI_ONLY_TORRENT_FILTER_FIELDS: tuple[str, ...] = (
    "trackers",
    "trackers_excluded",
    "tracker_health",
    "unregistered",
)


def pane_has_pending_edits(
    pane: str, draft: FiltersDraft, applied: TorrentFilter
) -> bool:
    """Whether a field of `pane` was edited since `applied` -- the `*`
    marker. Never parses `draft`: an invalid one (mid-typo) must still
    be able to show as pending."""
    anchors = _anchors(applied)
    return any(
        draft.is_edited(name, anchors[name]) for name in PANE_FIELDS[pane]
    )


def pending_edit_count(draft: FiltersDraft, applied: TorrentFilter) -> int:
    """How many fields were edited since `applied`."""
    anchors = _anchors(applied)
    return sum(
        draft.is_edited(name, anchors[name])
        for names in PANE_FIELDS.values()
        for name in names
    )


def pane_applied_count(pane: str, applied: TorrentFilter) -> int:
    """How many of `applied`'s criteria belong to `pane` -- the tab's
    badge count. Reads `applied` alone, never `draft`: an edit that has
    not been committed does not count as "posed"."""
    if pane == "Organisation":
        return sum(
            (
                bool(applied.categories),
                bool(applied.categories_excluded),
                bool(applied.tags.any_of),
                bool(applied.tags.all_of),
                bool(applied.tags.none_of),
                bool(applied.save_path_prefixes),
                bool(applied.save_paths_excluded),
                bool(applied.name_contains),
                bool(applied.name_excluded),
                applied.name_regex is not None,
            )
        )
    if pane == "State":
        return sum(
            (
                bool(applied.states),
                bool(applied.states_excluded),
                applied.completed is not None,
                applied.active is not None,
                applied.private is not None,
                bool(applied.stalled),
                bool(applied.errored),
            )
        )
    if pane == "Measures":
        return sum(
            (
                not applied.ratio.is_unset,
                not applied.size.is_unset,
                not applied.progress.is_unset,
                not applied.uploaded.is_unset,
                not applied.seeding_time.is_unset,
                not applied.swarm_seeds.is_unset,
                not applied.added.is_unset,
                not applied.completed_at.is_unset,
                not applied.last_activity.is_unset,
            )
        )
    if pane == "Trackers":
        return int(applied.has_trackers is not None)
    raise ValueError(f"Unknown pane {pane!r}")

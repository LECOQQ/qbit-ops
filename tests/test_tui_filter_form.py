"""`qbit_ops.tui.filter_form` -- the filters modal's Textual-free model."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta

import pytest
from textual import events
from textual.widgets import Input, Static

from qbit_core.errors import InvalidInputError
from qbit_core.shared.selection import (
    TRACKER_DATA_FILTER_FIELDS,
    TorrentFilter,
    matches_cheap_filters,
)
from qbit_ops.tui.app import QbitOpsTuiApp
from qbit_ops.tui.filter_form import (
    CLI_ONLY_TORRENT_FILTER_FIELDS,
    PANE_FIELDS,
    PANE_NAMES,
    FiltersDraft,
    pane_applied_count,
    pane_has_pending_edits,
)
from qbit_ops.tui.modals.filters import FiltersScreen
from qbit_ops.tui.widgets.filters import FiltersPanel
from tests.support import FakeQbitClient, make_torrent

_NOW = datetime(2024, 1, 1, tzinfo=UTC)

# Form field, filter family, the end it bounds, the torrent key compared.
_DATE_FIELDS = (
    ("added_min", "added", "max", "added_on"),
    ("added_max", "added", "min", "added_on"),
    ("completed_at_min", "completed_at", "max", "completion_on"),
    ("completed_at_max", "completed_at", "min", "completion_on"),
    ("last_activity_min", "last_activity", "max", "last_activity"),
    ("last_activity_max", "last_activity", "min", "last_activity"),
)
_REOPENED = _NOW + timedelta(hours=1, milliseconds=500)
_APPLIED_AGAIN = _REOPENED + timedelta(minutes=7, milliseconds=250)


def test_every_torrent_filter_field_is_classified_exactly_once() -> None:
    """Criterion 3: derived from `dataclasses.fields(TorrentFilter)`,
    not a recopied constant -- a field added there must be classified
    here or this fails."""
    all_fields = {f.name for f in dataclasses.fields(TorrentFilter)}
    cli_only = set(CLI_ONLY_TORRENT_FILTER_FIELDS)
    assert cli_only < all_fields
    assert cli_only == set(TRACKER_DATA_FILTER_FIELDS) | {
        "wasted",
        "not_hardlinked",
    }

    exposed_via_draft = {
        "categories",
        "categories_excluded",
        "tags",
        "save_path_prefixes",
        "save_paths_excluded",
        "name_contains",
        "name_excluded",
        "name_regex",
        "states",
        "states_excluded",
        "completed",
        "active",
        "stalled",
        "errored",
        "private",
        "ratio",
        "size",
        "progress",
        "uploaded",
        "seeding_time",
        "swarm_seeds",
        "added",
        "completed_at",
        "last_activity",
        "trackers",  # named, not exposed -- see has_trackers below
        "trackers_excluded",  # named, not exposed
        "has_trackers",
        "tracker_health",  # named, not exposed
        "unregistered",  # named, not exposed
        "wasted",  # named, not exposed
        "not_hardlinked",  # named, not exposed: the Space page's switch
    }
    assert exposed_via_draft == all_fields
    assert all_fields - cli_only == exposed_via_draft - cli_only


def test_the_panes_partition_every_draft_field_with_no_overlap() -> None:
    seen: set[str] = set()
    for pane in PANE_NAMES:
        fields = set(PANE_FIELDS[pane])
        assert not (fields & seen), f"{pane} reuses a field another pane owns"
        seen |= fields

    draft_fields = {f.name for f in dataclasses.fields(FiltersDraft)}
    assert seen == draft_fields


def test_round_tripping_an_applied_filter_reproduces_it() -> None:
    applied = TorrentFilter(
        categories=("films", "tv"),
        categories_excluded=("archive",),
        name_regex="^ubuntu",
    )
    draft = FiltersDraft.from_filter(applied, now=_NOW)
    assert draft.to_filter(now=_NOW) == applied


@pytest.mark.parametrize(
    "typed", ["0s", "90s", "36h", "45d", "2w", "1m 30s", "47d 7h"]
)
def test_a_seeded_for_filter_reopens_and_applies_unchanged(typed: str) -> None:
    applied = FiltersDraft(seeded_for=typed).to_filter(now=_NOW)
    reopened = FiltersDraft.from_filter(applied, now=_NOW)

    assert reopened.to_filter(now=_NOW) == applied


def test_duration_fields_holding_only_spaces_stay_unset() -> None:
    draft = FiltersDraft(
        added_min=" ",
        added_max=" ",
        completed_at_min=" ",
        completed_at_max=" ",
        last_activity_min=" ",
        last_activity_max=" ",
        seeded_for=" ",
    )
    assert draft.to_filter(now=_NOW) == TorrentFilter()


def test_size_and_ratio_ranges_parse_into_the_filter() -> None:
    draft = FiltersDraft(size_min="1GiB", size_max="50GiB")
    result = draft.to_filter(now=_NOW)
    assert result.size.min == 1024**3
    assert result.size.max == 50 * 1024**3


def test_an_impossible_range_raises_before_it_reaches_the_filter() -> None:
    draft = FiltersDraft(size_min="50GiB", size_max="1GiB")
    with pytest.raises(InvalidInputError):
        draft.to_filter(now=_NOW)


def test_blank_fields_stay_unset_not_zero() -> None:
    draft = FiltersDraft()
    result = draft.to_filter(now=_NOW)
    assert result == TorrentFilter()


def test_added_window_reads_older_edge_as_max_and_newer_edge_as_min() -> None:
    """ "7d to 90d" means "added between 7 and 90 days ago": the smaller
    duration is the more recent instant (the window's `max`), the
    larger duration is the more distant one (`min`)."""
    draft = FiltersDraft(added_min="7d", added_max="90d")
    result = draft.to_filter(now=_NOW)
    assert result.added.max == _NOW - timedelta(days=7)
    assert result.added.min == _NOW - timedelta(days=90)


def test_seeded_for_is_a_minimum_with_no_maximum() -> None:
    draft = FiltersDraft(seeded_for="30d")
    result = draft.to_filter(now=_NOW)
    assert result.seeding_time.min == 30 * 86400
    assert result.seeding_time.max is None


def test_tag_criterion_carries_three_independent_lists() -> None:
    draft = FiltersDraft(tags_any="stale, keep", tags_all="seed-forever")
    result = draft.to_filter(now=_NOW)
    assert result.tags.any_of == ("stale", "keep")
    assert result.tags.all_of == ("seed-forever",)
    assert result.tags.none_of == ()


def test_no_trackers_checkbox_only_ever_narrows_never_widens() -> None:
    off = FiltersDraft().to_filter(now=_NOW)
    on = FiltersDraft(no_trackers=True).to_filter(now=_NOW)
    assert off.has_trackers is None
    assert on.has_trackers is False


def test_pane_pending_detection_ignores_unchanged_panes() -> None:
    applied = TorrentFilter(categories=("films",))
    draft = FiltersDraft.from_filter(applied, now=_NOW)

    assert not pane_has_pending_edits("Organisation", draft, applied)

    draft.categories = "films, tv"
    assert pane_has_pending_edits("Organisation", draft, applied)
    assert not pane_has_pending_edits("State", draft, applied)


def test_pane_pending_detection_works_on_an_unparsable_draft() -> None:
    """A half-typed value must still be able to show as pending -- it
    is never parsed to decide this."""
    applied = TorrentFilter()
    draft = FiltersDraft.from_filter(applied, now=_NOW)
    draft.size_min = "not a size"

    assert pane_has_pending_edits("Measures", draft, applied)
    with pytest.raises(InvalidInputError):
        draft.to_filter(now=_NOW)


def test_pane_applied_count_reads_the_applied_filter_not_the_draft() -> None:
    applied = TorrentFilter(categories=("films",), name_regex="^ubuntu")
    draft = FiltersDraft.from_filter(applied, now=_NOW)
    draft.categories = "films, tv, docs"  # uncommitted edit

    assert pane_applied_count("Organisation", applied) == 2


def test_a_pane_with_nothing_applied_counts_zero() -> None:
    assert pane_applied_count("Trackers", TorrentFilter()) == 0
    assert pane_applied_count("State", TorrentFilter()) == 0


def _posed(name: str, typed: str, *, now: datetime = _NOW) -> TorrentFilter:
    draft = FiltersDraft()
    setattr(draft, name, typed)
    return draft.to_filter(now=now)


@pytest.mark.parametrize("typed", ["12h", "36h"])
@pytest.mark.parametrize(("name", "family", "edge", "key"), _DATE_FIELDS)
def test_a_reopened_date_filter_applies_the_same_selection(
    name: str, family: str, edge: str, key: str, typed: str
) -> None:
    applied = _posed(name, typed)
    bound = getattr(getattr(applied, family), edge)
    torrents = [
        make_torrent(**{key: int(bound.timestamp()) + offset})
        for offset in (-1, 1)
    ]
    selected = [matches_cheap_filters(t, applied) for t in torrents]

    draft = FiltersDraft.from_filter(applied, now=_REOPENED)
    again = draft.to_filter(now=_APPLIED_AGAIN)

    assert sorted(selected) == [False, True]
    assert [matches_cheap_filters(t, again) for t in torrents] == selected
    assert again == applied


@pytest.mark.parametrize(("name", "family", "edge", "key"), _DATE_FIELDS)
def test_a_reopened_date_never_reads_wider_than_its_bound(
    name: str, family: str, edge: str, key: str
) -> None:
    applied = _posed(name, "12h")
    bound = getattr(getattr(applied, family), edge)

    text = getattr(FiltersDraft.from_filter(applied, now=_REOPENED), name)

    # "At least" rounds the half second up, "within" rounds it down.
    assert text == ("13h 1s" if name.endswith("_min") else "13h")
    typed_back = _posed(name, text, now=_REOPENED)
    moved = getattr(getattr(typed_back, family), edge)
    assert moved <= bound if edge == "max" else moved >= bound


@pytest.mark.parametrize(("name", "family", "edge", "key"), _DATE_FIELDS)
def test_a_date_bound_ahead_of_the_clock_reopens(
    name: str, family: str, edge: str, key: str
) -> None:
    applied = _posed(name, "12h")

    skewed = _NOW - timedelta(days=1)
    draft = FiltersDraft.from_filter(applied, now=skewed)

    assert getattr(draft, name) == "0s"
    assert draft.to_filter(now=skewed) == applied


def test_editing_one_date_leaves_the_other_bounds_where_they_were() -> None:
    applied = FiltersDraft(added_min="12h", last_activity_max="36h").to_filter(
        now=_NOW
    )
    draft = FiltersDraft.from_filter(applied, now=_REOPENED)
    draft.added_min = "2d"

    edited = draft.to_filter(now=_APPLIED_AGAIN)

    assert edited.added.max == _APPLIED_AGAIN - timedelta(days=2)
    assert edited.last_activity == applied.last_activity


def test_a_typed_date_is_checked_against_the_kept_one() -> None:
    applied = FiltersDraft(added_min="36h").to_filter(now=_NOW)
    draft = FiltersDraft.from_filter(applied, now=_REOPENED)
    draft.added_max = "12h"

    with pytest.raises(InvalidInputError):
        draft.to_filter(now=_APPLIED_AGAIN)


@pytest.mark.parametrize(("name", "family", "edge", "key"), _DATE_FIELDS)
def test_only_an_edited_date_shows_as_pending(
    name: str, family: str, edge: str, key: str
) -> None:
    applied = _posed(name, "12h")
    draft = FiltersDraft.from_filter(applied, now=_NOW)

    # `pane_has_pending_edits` runs long after `_NOW`, as the clock does.
    assert not pane_has_pending_edits("Measures", draft, applied)
    setattr(draft, name, "2d")
    assert pane_has_pending_edits("Measures", draft, applied)
    setattr(draft, name, "")
    assert pane_has_pending_edits("Measures", draft, applied)

    setattr(draft, name, "36h")
    committed = draft.to_filter(now=_REOPENED)
    draft.keep(committed)

    assert not pane_has_pending_edits("Measures", draft, committed)
    assert draft.to_filter(now=_APPLIED_AGAIN) == committed
    assert pane_has_pending_edits("Measures", FiltersDraft(), committed)


# Form field, a value as a user types it, then a different one.
_FIELD_EDITS: tuple[tuple[str, str | int | bool, str | int | bool], ...] = (
    ("categories", "a,b", "a"),
    ("categories_excluded", "a,b", "a"),
    ("tags_any", "a,b", "a"),
    ("tags_all", "a,b", "a"),
    ("tags_none", "a,b", "a"),
    ("save_paths", "/a,/b", "/a"),
    ("save_paths_excluded", "/a,/b", "/a"),
    ("name_contains", "a,b", "a"),
    ("name_excluded", "a,b", "a"),
    ("name_regex", " ^a ", "^b"),
    ("states", "Seeding", "downloading"),
    ("states_excluded", "Seeding", "downloading"),
    ("completed", 1, 2),
    ("active", 1, 2),
    ("private", 2, 0),
    ("stalled", True, False),
    ("errored", True, False),
    ("ratio_min", "1", "2"),
    ("ratio_max", "1", "2"),
    ("size_min", "1GiB", "2GiB"),
    ("size_max", "1GiB", "2GiB"),
    ("progress_min", "0.9", "0.5"),
    ("progress_max", "99.99999999%", "50%"),
    ("uploaded_min", "1GiB", "2GiB"),
    ("uploaded_max", "1GiB", "2GiB"),
    ("added_min", "48h", "3d"),
    ("added_max", "48h", "3d"),
    ("completed_at_min", "48h", "3d"),
    ("completed_at_max", "48h", "3d"),
    ("last_activity_min", "48h", "3d"),
    ("last_activity_max", "48h", "3d"),
    ("seeded_for", "48h", "3d"),
    ("no_trackers", True, False),
)


def test_every_form_field_has_a_round_trip_case() -> None:
    assert [name for name, _, _ in _FIELD_EDITS] == [
        f.name for f in dataclasses.fields(FiltersDraft)
    ]


@pytest.mark.parametrize(("name", "typed", "changed"), _FIELD_EDITS)
def test_an_applied_field_keeps_its_text_and_its_selection(
    name: str, typed: str | int | bool, changed: str | int | bool
) -> None:
    pane = next(p for p in PANE_NAMES if name in PANE_FIELDS[p])
    draft = FiltersDraft()
    assert not pane_has_pending_edits(pane, draft, TorrentFilter())
    setattr(draft, name, typed)
    assert pane_has_pending_edits(pane, draft, TorrentFilter())

    applied = draft.to_filter(now=_NOW)
    draft.keep(applied)

    assert getattr(draft, name) == typed
    assert not pane_has_pending_edits(pane, draft, applied)
    assert draft.to_filter(now=_APPLIED_AGAIN) == applied

    reopened = FiltersDraft.from_filter(applied, now=_REOPENED)
    assert not pane_has_pending_edits(pane, reopened, applied)
    assert reopened.to_filter(now=_APPLIED_AGAIN) == applied

    setattr(draft, name, changed)
    assert pane_has_pending_edits(pane, draft, applied)


@pytest.mark.parametrize(
    "typed",
    [
        "29%",
        "99.99999999%",
        "12.3456789%",
        "33.333333333333336%",
        "0.123456789",
        "0.9999999999",
        "1e-9",
        *(repr(numerator / 7) for numerator in range(8)),
    ],
)
@pytest.mark.parametrize("name", ["progress_min", "progress_max"])
def test_a_progress_bound_reopens_without_moving(name: str, typed: str) -> None:
    applied = _posed(name, typed)

    reopened = FiltersDraft.from_filter(applied, now=_NOW)

    assert reopened.to_filter(now=_NOW) == applied


def test_a_filter_posed_elsewhere_is_not_hidden_by_the_kept_text() -> None:
    draft = FiltersDraft(ratio_min="1")
    draft.keep(draft.to_filter(now=_NOW))
    other = _posed("ratio_min", "2")

    assert pane_has_pending_edits("Measures", draft, other)
    assert pane_has_pending_edits("Measures", draft, TorrentFilter())
    reopened = FiltersDraft.from_filter(other, now=_NOW)
    assert not pane_has_pending_edits("Measures", reopened, other)
    assert reopened.to_filter(now=_NOW) == other


async def test_apply_on_the_screen_clears_the_marker_of_every_field() -> None:
    app = QbitOpsTuiApp(
        client_factory=FakeQbitClient,
        host="http://localhost:8080",
        refresh_interval=3600,
        system_clipboard_copy=lambda _text: True,
    )
    still_pending = []
    rewritten = []
    async with app.run_test(size=(160, 50)) as pilot:
        screen = FiltersScreen(TorrentFilter())
        await app.push_screen(screen)
        panel = screen.query_one(FiltersPanel)
        for name, typed, _ in _FIELD_EDITS:
            panel.draft = FiltersDraft()
            setattr(panel.draft, name, typed)
            panel._write_draft_to_widgets()
            await pilot.pause()

            assert screen.apply_draft()

            draft = panel.pull_draft_from_widgets()
            applied = app.controller.state.filters
            if any(
                pane_has_pending_edits(p, draft, applied) for p in PANE_NAMES
            ):
                still_pending.append(name)
            if getattr(draft, name) != typed:
                rewritten.append(name)

    assert still_pending == []
    assert rewritten == []


async def test_enter_applies_the_keys_typed_ahead_of_it() -> None:
    app = QbitOpsTuiApp(
        client_factory=FakeQbitClient,
        host="http://localhost:8080",
        refresh_interval=3600,
        system_clipboard_copy=lambda _text: True,
    )
    async with app.run_test(size=(160, 50)) as pilot:
        screen = FiltersScreen(TorrentFilter())
        await app.push_screen(screen)
        screen.query_one("#f-categories", Input).focus()
        await pilot.pause()

        for key in [*"linux", "enter"]:
            character = key if len(key) == 1 else None
            app.post_message(events.Key(key, character))
        await pilot.pause()
        await pilot.pause()

        assert app.controller.state.filters.categories == ("linux",)


async def test_the_footer_counts_edited_fields_not_sections() -> None:
    app = QbitOpsTuiApp(
        client_factory=FakeQbitClient,
        host="http://localhost:8080",
        refresh_interval=3600,
        system_clipboard_copy=lambda _text: True,
    )
    async with app.run_test(size=(160, 50)) as pilot:
        screen = FiltersScreen(TorrentFilter())
        await app.push_screen(screen)
        panel = screen.query_one(FiltersPanel)
        footer = screen.query_one(".f-pending", Static)
        for edited, expected in (
            (("ratio_min",), "* 1 edit not applied"),
            (("ratio_min", "ratio_max"), "* 2 edits not applied"),
            (
                ("ratio_min", "ratio_max", "name_contains"),
                "* 3 edits not applied",
            ),
            ((), ""),
        ):
            panel.draft = FiltersDraft()
            for name in edited:
                setattr(panel.draft, name, "1")
            panel._write_draft_to_widgets()
            await pilot.pause()

            assert str(footer.content) == expected, edited

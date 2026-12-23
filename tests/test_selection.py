"""Test the hash-centric torrent selector."""

from collections.abc import Callable
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta
from itertools import product
from typing import Any, get_args

import pytest
import typer

from qbit_core.shared.selection import (
    STATE_FILTER_VALUES,
    AmbiguousTorrentHashError,
    InvalidTorrentSelectorError,
    Range,
    ResolvedTorrent,
    TorrentFilter,
    TorrentNotFoundError,
    resolve_torrent_hash,
)
from qbit_core.shared.torrent_states import TorrentStateGroup
from qbit_ops.cli.selector_options import build_filter_from_options
from qbit_ops.tui.filter_form import FiltersDraft

TORRENTS = [
    {"hash": "abc123def456", "name": "Debian ISO"},
    {"hash": "abc987fed654", "name": "Debian live image"},
    {"hash": "zz00112233ff", "name": "Unrelated torrent"},
]


def test_resolve_torrent_hash_matches_full_lowercase_hash() -> None:
    resolved = resolve_torrent_hash(TORRENTS, "zz00112233ff")

    assert resolved == ResolvedTorrent(
        hash="zz00112233ff",
        name="Unrelated torrent",
    )


def test_resolve_torrent_hash_matches_full_hash_case_insensitively() -> None:
    resolved = resolve_torrent_hash(TORRENTS, "ZZ00112233FF")

    assert resolved.hash == "zz00112233ff"
    assert resolved.name == "Unrelated torrent"


def test_resolve_torrent_hash_matches_unique_prefix() -> None:
    resolved = resolve_torrent_hash(TORRENTS, "zz0011")

    assert resolved.hash == "zz00112233ff"


def test_resolve_torrent_hash_rejects_empty_selector() -> None:
    with pytest.raises(InvalidTorrentSelectorError):
        resolve_torrent_hash(TORRENTS, "   ")


def test_resolve_torrent_hash_rejects_empty_selector_as_value_error() -> None:
    with pytest.raises(ValueError):
        resolve_torrent_hash(TORRENTS, "")


def test_resolve_torrent_hash_raises_not_found_for_no_match() -> None:
    with pytest.raises(TorrentNotFoundError) as excinfo:
        resolve_torrent_hash(TORRENTS, "doesnotexist")

    assert excinfo.value.value == "doesnotexist"


def test_resolve_torrent_hash_raises_ambiguous_for_shared_prefix() -> None:
    with pytest.raises(AmbiguousTorrentHashError) as excinfo:
        resolve_torrent_hash(TORRENTS, "abc")

    error = excinfo.value
    assert error.value == "abc"
    assert len(error.candidates) == 2
    assert {candidate.hash for candidate in error.candidates} == {
        "abc123def456",
        "abc987fed654",
    }


def test_resolve_torrent_hash_ambiguous_candidates_are_deterministic() -> None:
    reversed_torrents = list(reversed(TORRENTS))

    with pytest.raises(AmbiguousTorrentHashError) as first:
        resolve_torrent_hash(TORRENTS, "abc")
    with pytest.raises(AmbiguousTorrentHashError) as second:
        resolve_torrent_hash(reversed_torrents, "abc")

    assert first.value.candidates == second.value.candidates
    assert first.value.candidates == (
        ResolvedTorrent(hash="abc123def456", name="Debian ISO"),
        ResolvedTorrent(hash="abc987fed654", name="Debian live image"),
    )


@dataclass
class _AttributeTorrent:
    """A non-mapping torrent object, like qbittorrent-api's own objects."""

    hash: str
    name: str


def test_resolve_torrent_hash_supports_attribute_based_objects() -> None:
    attribute_torrents = [
        _AttributeTorrent(hash="feedface0001", name="Attribute torrent"),
    ]

    resolved = resolve_torrent_hash(attribute_torrents, "feedface")

    assert resolved.hash == "feedface0001"
    assert resolved.name == "Attribute torrent"


def test_state_filter_accepts_every_state_group() -> None:
    assert STATE_FILTER_VALUES == frozenset(get_args(TorrentStateGroup))


_NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)

_RATIOS = ("", "   ", "0", "1", " 1.5 ", "2", "-1", "1 5", "nan", "inf", "x")
_SIZES = ("", "0", "1GB", " 2GiB ", "-1", "5 GB", "10XB", "1e400GB", "x")
_PERCENTAGES = ("", "0", "0.5", "10%", " 90% ", "95", "101%", "x")
_DURATIONS = ("", "  ", "0d", "1d", " 12h ", "45d", "45", "-1d", "999999999d")

# (form field, command option) for each end of every textual bound.
_Bound = tuple[str, str]
_BOUND_FAMILIES: tuple[tuple[_Bound, _Bound | None, tuple[str, ...]], ...] = (
    (("ratio_min", "ratio_min"), ("ratio_max", "ratio_max"), _RATIOS),
    (("size_min", "size_min"), ("size_max", "size_max"), _SIZES),
    (
        ("progress_min", "progress_min"),
        ("progress_max", "progress_max"),
        _PERCENTAGES,
    ),
    (
        ("uploaded_min", "uploaded_min"),
        ("uploaded_max", "uploaded_max"),
        _SIZES,
    ),
    (("seeded_for", "seeded_for"), None, _DURATIONS),
    (("added_min", "older_than"), ("added_max", "newer_than"), _DURATIONS),
    (
        ("completed_at_min", "completed_before"),
        ("completed_at_max", "completed_within"),
        _DURATIONS,
    ),
    (
        ("last_activity_min", "inactive_for"),
        ("last_activity_max", "active_within"),
        _DURATIONS,
    ),
)
_BOUNDS: tuple[_Bound, ...] = tuple(
    end
    for lower, upper, _ in _BOUND_FAMILIES
    for end in (lower, upper)
    if end is not None
)

# What the form holds for one field, and the options that say the same.
_CHOICES: tuple[tuple[str, Any, dict[str, Any]], ...] = (
    ("categories", "tv, films", {"category": ["tv", "films"]}),
    ("categories", " ", {}),
    ("categories_excluded", "tv", {"exclude_category": ["tv"]}),
    ("tags_any", "a,b", {"tag": ["a", "b"]}),
    ("tags_all", "a", {"tag_all": ["a"]}),
    ("tags_none", "a", {"exclude_tag": ["a"]}),
    ("save_paths", "/data", {"save_path": ["/data"]}),
    ("save_paths_excluded", "/data", {"exclude_save_path": ["/data"]}),
    ("name_contains", "iso", {"name_contains": ["iso"]}),
    ("name_excluded", "iso", {"exclude_name": ["iso"]}),
    ("name_regex", "^iso", {"name_regex": "^iso"}),
    ("name_regex", "(", {"name_regex": "("}),
    ("states", "seeding", {"state": ["seeding"]}),
    ("states", "nope", {"state": ["nope"]}),
    ("states_excluded", "stopped", {"exclude_state": ["stopped"]}),
    ("states_excluded", "nope", {"exclude_state": ["nope"]}),
    ("completed", 0, {}),
    ("completed", 1, {"completed": True}),
    ("completed", 2, {"incomplete": True}),
    ("active", 1, {"active": True}),
    ("active", 2, {"inactive": True}),
    ("private", 1, {"private": True}),
    ("private", 2, {"private": False}),
    ("stalled", True, {"stalled": True}),
    ("errored", True, {"errored": True}),
    ("no_trackers", True, {"no_tracker": True}),
)


def _meaning(build: Callable[[], TorrentFilter]) -> TorrentFilter | None:
    """The filter a surface builds, or `None` when it refuses the input."""
    try:
        return build()
    except (ValueError, typer.Exit):
        return None


def _both_surfaces(
    form: dict[str, Any], options: dict[str, Any]
) -> tuple[TorrentFilter | None, TorrentFilter | None]:
    return (
        _meaning(lambda: FiltersDraft(**form).to_filter(now=_NOW)),
        _meaning(lambda: build_filter_from_options(**options, now=_NOW)),
    )


@pytest.mark.parametrize(("lower", "upper", "values"), _BOUND_FAMILIES)
def test_both_surfaces_give_the_same_meaning_to_the_same_bounds(
    lower: _Bound, upper: _Bound | None, values: tuple[str, ...]
) -> None:
    ends = (lower,) if upper is None else (lower, upper)
    for typed in product(values, repeat=len(ends)):
        filled = list(zip(ends, typed, strict=True))
        form = {field: text for (field, _), text in filled}
        # A blank form field is an option the command was not given.
        options = {option: text for (_, option), text in filled if text.strip()}

        shown, run = _both_surfaces(form, options)

        assert shown == run, form


@pytest.mark.parametrize(("field", "typed", "options"), _CHOICES)
def test_both_surfaces_give_the_same_meaning_to_the_same_choice(
    field: str, typed: Any, options: dict[str, Any]
) -> None:
    shown, run = _both_surfaces({field: typed}, options)

    assert shown == run


def test_every_form_field_is_covered_by_the_parity_cases() -> None:
    covered = {field for field, _, _ in _CHOICES}
    covered |= {field for field, _ in _BOUNDS}

    assert covered == {item.name for item in fields(FiltersDraft)}


@pytest.mark.parametrize("option", [option for _, option in _BOUNDS])
def test_an_empty_bound_is_refused_never_read_as_unbounded(
    option: str,
) -> None:
    given: dict[str, Any] = {option: ""}

    assert _meaning(lambda: build_filter_from_options(**given)) is None


@pytest.mark.parametrize(
    ("form", "options"),
    [
        ({"states": "nope"}, {"state": ["nope"]}),
        ({"ratio_min": "x"}, {"ratio_min": "x"}),
        ({"added_min": "45"}, {"older_than": "45"}),
        ({"added_min": "999999999d"}, {"older_than": "999999999d"}),
        (
            {"added_min": "10d", "added_max": "1d"},
            {"older_than": "10d", "newer_than": "1d"},
        ),
    ],
)
def test_both_surfaces_refuse_what_they_cannot_read(
    form: dict[str, Any], options: dict[str, Any]
) -> None:
    assert _both_surfaces(form, options) == (None, None)


def test_a_relative_window_resolves_against_the_given_moment() -> None:
    expected = Range(
        min=_NOW - timedelta(days=10), max=_NOW - timedelta(days=1)
    )

    shown, run = _both_surfaces(
        {"added_min": "1d", "added_max": "10d"},
        {"older_than": "1d", "newer_than": "10d"},
    )

    assert shown is not None and run is not None
    assert shown.added == run.added == expected

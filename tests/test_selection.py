"""Test the hash-centric torrent selector."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, get_args

import pytest
import typer

from qbit_core.errors import InvalidInputError, RefusalCode
from qbit_core.shared.selection import (
    STATE_FILTER_VALUES,
    AmbiguousTorrentHashError,
    HashListError,
    InvalidTorrentSelectorError,
    ListedHash,
    Range,
    ResolvedTorrent,
    SelectionRequest,
    TorrentFilter,
    TorrentNotFoundError,
    UnknownListedHashError,
    parse_hash_list,
    resolve_torrent_hash,
    select_from_items,
    validate_selection_request,
)
from qbit_core.shared.torrent_states import TorrentStateGroup
from qbit_ops.cli.selector_options import build_filter_from_options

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

_BOUND_OPTIONS = (
    "ratio_min",
    "ratio_max",
    "size_min",
    "size_max",
    "progress_min",
    "progress_max",
    "uploaded_min",
    "uploaded_max",
    "seeded_for",
    "older_than",
    "newer_than",
    "completed_before",
    "completed_within",
    "inactive_for",
    "active_within",
)


def _meaning(build: Callable[[], TorrentFilter]) -> TorrentFilter | None:
    """The filter the options build, or `None` when they refuse the input."""
    try:
        return build()
    except (ValueError, typer.Exit):
        return None


@pytest.mark.parametrize("option", _BOUND_OPTIONS)
def test_an_empty_bound_is_refused_never_read_as_unbounded(
    option: str,
) -> None:
    given: dict[str, Any] = {option: ""}

    assert _meaning(lambda: build_filter_from_options(**given)) is None


@pytest.mark.parametrize("option", ["seeds_min", "seeds_max"])
@pytest.mark.parametrize("typed", ["", "-1", "+3", "1.5", "1 2", "x", "9" * 19])
def test_a_seeder_bound_that_is_no_count_is_refused(
    option: str, typed: str
) -> None:
    given: dict[str, Any] = {option: typed}

    assert _meaning(lambda: build_filter_from_options(**given)) is None


def test_a_seeder_bound_reads_a_whole_number() -> None:
    built = build_filter_from_options(seeds_min=" 0 ", seeds_max="12")

    assert built.swarm_seeds == Range(min=0, max=12)


def test_a_relative_window_resolves_against_the_given_moment() -> None:
    expected = Range(
        min=_NOW - timedelta(days=10), max=_NOW - timedelta(days=1)
    )

    built = build_filter_from_options(
        older_than="1d", newer_than="10d", now=_NOW
    )

    assert built.added == expected


HEX_TORRENTS = [
    {"hash": "abc123def456", "name": "Debian ISO"},
    {"hash": "abc987fed654", "name": "Debian live image"},
    {"hash": "ff00112233aa", "name": "Unrelated torrent"},
]


def _select_listed(text: str) -> list[str]:
    request = SelectionRequest(listed=parse_hash_list(text))
    selection = select_from_items(HEX_TORRENTS, request)
    return [one.hash for one in selection.matched]


def test_a_hash_list_keeps_the_first_word_of_each_line() -> None:
    entries = parse_hash_list(
        "ABC123  uploading  50%  Some name\r\n\n   \n\tff00 again\nabc123\n"
    )

    assert entries == (ListedHash(1, "abc123"), ListedHash(4, "ff00"))


@pytest.mark.parametrize("text", ["", "\n", "  \n\t\r\n"])
def test_a_list_without_any_hash_is_refused(text: str) -> None:
    with pytest.raises(HashListError, match="holds no torrent hash"):
        parse_hash_list(text)


@pytest.mark.parametrize(
    "word", ["not-a-hash", "abc123,", "a" * 65, "\x1b[31mabc", "0xabc"]
)
def test_a_malformed_line_is_named_and_never_quoted(word: str) -> None:
    with pytest.raises(HashListError) as raised:
        parse_hash_list(f"abc123\n\n{word}\n")

    assert str(raised.value) == (
        "Line 3 of the list does not start with a torrent hash."
    )


def test_a_listed_hash_resolves_like_a_single_one() -> None:
    assert _select_listed("FF00\nabc123\nabc123def456") == [
        "abc123def456",
        "ff00112233aa",
    ]


def test_a_listed_v2_torrent_answers_to_its_whole_hash() -> None:
    whole = "ab" * 32
    torrents = [*HEX_TORRENTS, {"hash": whole[:40], "infohash_v2": whole}]

    for named in (whole, whole[:40], whole[:50]):
        request = SelectionRequest(listed=parse_hash_list(named))
        matched = select_from_items(torrents, request).matched
        assert [one.hash for one in matched] == [whole[:40]]


def test_an_unknown_listed_hash_refuses_the_whole_list() -> None:
    with pytest.raises(UnknownListedHashError) as raised:
        _select_listed("ff00\n\nabc0")

    assert str(raised.value) == "Line 3 of the list matches no torrent."


def test_an_ambiguous_listed_prefix_refuses_the_whole_list() -> None:
    with pytest.raises(HashListError) as raised:
        _select_listed("ff00\nabc")

    assert not isinstance(raised.value, UnknownListedHashError)
    assert str(raised.value) == "Line 2 of the list matches 2 torrents."


def test_an_empty_list_never_selects_everything() -> None:
    with pytest.raises(HashListError):
        select_from_items(HEX_TORRENTS, SelectionRequest(listed=()))


@pytest.mark.parametrize(
    "other",
    [
        {"select_all": True},
        {"torrent_hash": "ff00"},
        {"filters": TorrentFilter(name_contains=("Debian",))},
    ],
)
@pytest.mark.parametrize("listed", [(), (ListedHash(1, "ff00"),)])
def test_a_list_refuses_any_other_selector(
    listed: tuple[ListedHash, ...], other: dict[str, Any]
) -> None:
    request = SelectionRequest(listed=listed, **other)

    with pytest.raises(InvalidInputError) as raised:
        validate_selection_request(request)

    assert raised.value.code is RefusalCode.HASH_LIST_NOT_ALONE

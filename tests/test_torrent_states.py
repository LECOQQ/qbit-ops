"""Test torrent state normalization and the `TorrentSnapshot` model."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from qbittorrentapi import TorrentState

from qbit_core.shared.selection import (
    STATE_FILTER_VALUES,
    TorrentFilter,
    matches_cheap_filters,
)
from qbit_core.shared.torrent_states import (
    TorrentSnapshot,
    build_torrent_snapshot,
    classify_torrent_state,
    is_actively_downloading_state,
    is_actively_uploading_state,
    is_checking_state,
    is_errored_state,
)
from tests.support import make_torrent


@pytest.mark.parametrize(
    "state",
    [state for state in TorrentState if state is not TorrentState.UNKNOWN],
)
def test_every_known_qbittorrent_state_has_a_group(state: TorrentState) -> None:
    assert classify_torrent_state(state.value) != "unknown"


_GROUP_BY_STATE = {
    "error": "errored",
    "missingFiles": "errored",
    "uploading": "seeding",
    "queuedUP": "seeding",
    "forcedUP": "seeding",
    "downloading": "downloading",
    "metaDL": "downloading",
    "forcedMetaDL": "downloading",
    "queuedDL": "downloading",
    "forcedDL": "downloading",
    "stalledUP": "stalled",
    "stalledDL": "stalled",
    "checkingUP": "checking",
    "checkingDL": "checking",
    "checkingResumeData": "checking",
    "allocating": "checking",
    "moving": "checking",
    "pausedUP": "stopped",
    "pausedDL": "stopped",
    "stoppedUP": "stopped",
    "stoppedDL": "stopped",
    "unknown": "unknown",
}


def test_group_table_covers_every_qbittorrent_state() -> None:
    assert set(_GROUP_BY_STATE) == {state.value for state in TorrentState}


@pytest.mark.parametrize(("state", "group"), _GROUP_BY_STATE.items())
def test_state_filter_selects_a_torrent_under_its_group_only(
    state: str, group: str
) -> None:
    torrent = make_torrent(state=state, dlspeed=1)

    accepted = {
        value
        for value in STATE_FILTER_VALUES
        if matches_cheap_filters(torrent, TorrentFilter(states=(value,)))
    }

    assert accepted == {group}


@pytest.mark.parametrize(
    ("state", "excluding_groups"),
    [
        ("pausedUP", {"stopped", "seeding"}),
        ("stoppedUP", {"stopped", "seeding"}),
        ("pausedDL", {"stopped", "downloading"}),
        ("stoppedDL", {"stopped", "downloading"}),
        ("uploading", {"seeding"}),
        # Forced, and it receives nothing.
        ("forcedDL", {"stalled", "downloading"}),
    ],
)
def test_excluding_a_direction_still_excludes_its_stopped_torrents(
    state: str, excluding_groups: set[str]
) -> None:
    torrent = make_torrent(state=state)

    excluding = {
        value
        for value in STATE_FILTER_VALUES
        if not matches_cheap_filters(
            torrent, TorrentFilter(states_excluded=(value,))
        )
    }

    assert excluding == excluding_groups


def test_build_torrent_snapshot_reads_every_field() -> None:
    torrent = make_torrent(
        hash="a" * 40,
        name="Debian netinst",
        category="linux",
        state="downloading",
        progress=0.42,
        ratio=1.5,
        size=4_700_372_992,
        dlspeed=1_024,
        upspeed=512,
        dl_limit=500_000,
        up_limit=0,
        tags="stale, keep",
        downloaded=3_000_000_000,
        uploaded=4_500_000_000,
        seeding_time=86_400,
        added_on=1_700_000_000,
        completion_on=1_700_086_400,
        last_activity=1_700_090_000,
    )

    snapshot = build_torrent_snapshot(torrent)

    assert snapshot == TorrentSnapshot(
        hash="a" * 40,
        name="Debian netinst",
        category="linux",
        state="downloading",
        state_group="downloading",
        size=4_700_372_992,
        progress=0.42,
        ratio=1.5,
        download_rate=1_024,
        upload_rate=512,
        download_limit=500_000,
        upload_limit=0,
        tags=("keep", "stale"),
        downloaded=3_000_000_000,
        uploaded=4_500_000_000,
        seeding_time=86_400,
        added_at=datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC),
        completed_at=datetime(2023, 11, 15, 22, 13, 20, tzinfo=UTC),
        last_activity_at=datetime(2023, 11, 15, 23, 13, 20, tzinfo=UTC),
    )


def test_an_unset_measure_reads_as_absent_never_as_zero_or_the_epoch() -> None:
    """The normalization a policy engine depends on: a marker value must
    not become a real measure a rule could fire on -- and a negative
    marker summed into a byte total would subtract from it."""
    snapshot = build_torrent_snapshot(
        make_torrent(
            downloaded=-1,
            uploaded=-2,
            seeding_time=-1,
            added_on=0,
            completion_on=-1,
            last_activity=0,
        )
    )

    assert snapshot.downloaded is None
    assert snapshot.uploaded is None
    assert snapshot.seeding_time is None
    assert snapshot.added_at is None
    assert snapshot.completed_at is None
    assert snapshot.last_activity_at is None


def test_measures_qbittorrent_never_sent_read_as_absent() -> None:
    snapshot = build_torrent_snapshot(make_torrent())

    assert snapshot.downloaded is None
    assert snapshot.uploaded is None
    assert snapshot.seeding_time is None
    assert snapshot.added_at is None
    assert snapshot.completed_at is None
    assert snapshot.last_activity_at is None


def test_zero_bytes_and_zero_seconds_are_measures_not_unknowns() -> None:
    snapshot = build_torrent_snapshot(
        make_torrent(downloaded=0, uploaded=0, seeding_time=0)
    )

    assert snapshot.downloaded == 0
    assert snapshot.uploaded == 0
    assert snapshot.seeding_time == 0


# --- The fields read from the list for paths, swarm, queue and limits -------

_LIST_FIELDS = {
    "content_path": "content_path",
    "save_path": "save_path",
    "download_path": "download_path",
    "auto_tmm": "auto_tmm",
    "has_metadata": "has_metadata",
    "connected_seeds": "num_seeds",
    "connected_leechers": "num_leechs",
    "swarm_seeds": "num_complete",
    "swarm_leechers": "num_incomplete",
    "queue_position": "priority",
    "seen_complete_at": "seen_complete",
    "never_seen_complete": "seen_complete",
    "ratio_limit": "ratio_limit",
    "seeding_time_limit_minutes": "seeding_time_limit",
    "inactive_seeding_time_limit_minutes": "inactive_seeding_time_limit",
    "max_ratio": "max_ratio",
    "max_seeding_time_minutes": "max_seeding_time",
    "max_inactive_seeding_time_minutes": "max_inactive_seeding_time",
    "availability": "availability",
}

_FRACTIONAL_FIELDS = {"ratio_limit", "max_ratio", "availability"}


def test_build_torrent_snapshot_reads_the_list_fields() -> None:
    snapshot = build_torrent_snapshot(
        make_torrent(
            content_path="/downloads/movies/Sample",
            save_path="/downloads/movies",
            download_path="/downloads/incomplete",
            auto_tmm=False,
            has_metadata=True,
            num_seeds=1,
            num_leechs=2,
            num_complete=3,
            num_incomplete=4,
            priority=5,
            seen_complete=1_700_000_000,
            ratio_limit=1.5,
            seeding_time_limit=60,
            inactive_seeding_time_limit=70,
            max_ratio=2,
            max_seeding_time=80,
            max_inactive_seeding_time=90,
            availability=2.5,
        )
    )

    assert {name: getattr(snapshot, name) for name in _LIST_FIELDS} == {
        "content_path": "/downloads/movies/Sample",
        "save_path": "/downloads/movies",
        "download_path": "/downloads/incomplete",
        "auto_tmm": False,
        "has_metadata": True,
        "connected_seeds": 1,
        "connected_leechers": 2,
        "swarm_seeds": 3,
        "swarm_leechers": 4,
        "queue_position": 5,
        "seen_complete_at": datetime(2023, 11, 14, 22, 13, 20, tzinfo=UTC),
        "never_seen_complete": False,
        "ratio_limit": 1.5,
        "seeding_time_limit_minutes": 60,
        "inactive_seeding_time_limit_minutes": 70,
        "max_ratio": 2.0,
        "max_seeding_time_minutes": 80,
        "max_inactive_seeding_time_minutes": 90,
        "availability": 2.5,
    }


def test_list_fields_qbittorrent_never_sent_read_as_absent() -> None:
    snapshot = build_torrent_snapshot(make_torrent())

    assert {getattr(snapshot, name) for name in _LIST_FIELDS} == {None}


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "5",
        [],
        {},
        float("nan"),
        float("inf"),
        2**63,
    ],
    ids=repr,
)
def test_a_malformed_list_field_reads_as_absent(value: object) -> None:
    # A string is the expected type of the three paths only.
    paths = {"content_path", "save_path", "download_path"}
    text = paths if value == "5" else set()
    torrent = make_torrent(**dict.fromkeys(_LIST_FIELDS.values(), value))

    snapshot = build_torrent_snapshot(torrent)

    for name in _LIST_FIELDS.keys() - text:
        assert getattr(snapshot, name) is None, name


@pytest.mark.parametrize("value", [True, False])
def test_a_boolean_is_never_read_as_a_number_or_a_path(value: bool) -> None:
    flags = {"auto_tmm", "has_metadata"}
    torrent = make_torrent(**dict.fromkeys(_LIST_FIELDS.values(), value))

    snapshot = build_torrent_snapshot(torrent)

    for name in _LIST_FIELDS:
        expected = value if name in flags else None
        assert getattr(snapshot, name) is expected, name


@pytest.mark.parametrize("value", [1.5, float("-inf"), -(2**63) - 1], ids=repr)
def test_a_number_of_the_wrong_kind_reads_as_absent(value: float) -> None:
    fractional = _FRACTIONAL_FIELDS if value == 1.5 else set()
    torrent = make_torrent(**dict.fromkeys(_LIST_FIELDS.values(), value))

    snapshot = build_torrent_snapshot(torrent)

    for name in _LIST_FIELDS.keys() - fractional:
        assert getattr(snapshot, name) is None, name
    for name in fractional:
        assert getattr(snapshot, name) == 1.5, name


@pytest.mark.parametrize(
    ("value", "expected"), [(-1, None), (-0.5, None), (0, 0.0), (2.5, 2.5)]
)
def test_an_untracked_availability_is_unknown(
    value: float, expected: float | None
) -> None:
    snapshot = build_torrent_snapshot(make_torrent(availability=value))

    assert snapshot.availability == expected


@pytest.mark.parametrize("value", [-2, -1])
def test_share_limit_markers_stay_distinct_values(value: int) -> None:
    limits = (
        "ratio_limit",
        "seeding_time_limit",
        "inactive_seeding_time_limit",
        "max_ratio",
        "max_seeding_time",
        "max_inactive_seeding_time",
    )
    snapshot = build_torrent_snapshot(
        make_torrent(**dict.fromkeys(limits, value))
    )

    for name, source in _LIST_FIELDS.items():
        if source in limits:
            assert getattr(snapshot, name) == value, name


@pytest.mark.parametrize("value", [-1, 0])
def test_a_torrent_outside_the_queue_keeps_the_reported_marker(
    value: int,
) -> None:
    snapshot = build_torrent_snapshot(make_torrent(priority=value))

    assert snapshot.queue_position == value


@pytest.mark.parametrize("value", [0, -1, -2, -3600])
def test_a_null_or_negative_seen_complete_date_means_never(value: int) -> None:
    snapshot = build_torrent_snapshot(make_torrent(seen_complete=value))

    assert snapshot.never_seen_complete is True
    assert snapshot.seen_complete_at is None


def test_an_unreadable_seen_complete_date_is_not_read_as_never() -> None:
    snapshot = build_torrent_snapshot(make_torrent(seen_complete=10**18))

    assert snapshot.never_seen_complete is None
    assert snapshot.seen_complete_at is None


def test_a_negative_peer_count_is_unknown_and_zero_is_a_count() -> None:
    fields = ("num_seeds", "num_leechs", "num_complete", "num_incomplete")

    unknown = build_torrent_snapshot(make_torrent(**dict.fromkeys(fields, -1)))
    none_of_them = build_torrent_snapshot(
        make_torrent(**dict.fromkeys(fields, 0))
    )

    for name, source in _LIST_FIELDS.items():
        if source in fields:
            assert getattr(unknown, name) is None, name
            assert getattr(none_of_them, name) == 0, name


def test_the_paths_stay_out_of_the_snapshot_repr() -> None:
    snapshot = build_torrent_snapshot(
        make_torrent(
            content_path="/private/content-marker",
            save_path="/private/save-marker",
            download_path="/private/download-marker",
        )
    )

    assert "marker" not in repr(snapshot)


_CAPTURES = sorted(
    Path(__file__).parent.glob(
        "compatibility/fixtures/captured-container/*/torrent_complete.json"
    )
)


@pytest.mark.parametrize(
    "capture", _CAPTURES, ids=[path.parent.name for path in _CAPTURES]
)
def test_captured_payloads_fill_every_list_field(capture: Path) -> None:
    payload = json.loads(capture.read_text(encoding="utf-8"))

    snapshot = build_torrent_snapshot(payload["payload"])

    absent = {name for name in _LIST_FIELDS if getattr(snapshot, name) is None}
    assert snapshot.never_seen_complete is True
    # qBittorrent 4.x has no `has_metadata`. A complete torrent reports an
    # availability of -1, and an empty `download_path`. The captured one
    # has no tracker, so no swarm seeder count.
    assert absent == {
        "seen_complete_at",
        "availability",
        "download_path",
        "swarm_seeds",
    } | ({"has_metadata"} if capture.parent.name < "qbit-5" else set())


def test_the_captures_are_found() -> None:
    assert _CAPTURES


def test_the_per_torrent_ratio_is_qbittorrents_own_value() -> None:
    """Never derived from the byte counters: a policy and the `--ratio`
    filter must designate exactly the same torrents."""
    snapshot = build_torrent_snapshot(
        make_torrent(ratio=0.25, downloaded=1_000, uploaded=8_000)
    )

    assert snapshot.ratio == 0.25


def test_torrent_snapshot_category_is_raw_not_display_formatted() -> None:
    snapshot = build_torrent_snapshot(make_torrent(category=""))

    assert snapshot.category == ""


# --- Boolean properties, one raw state per case -----------------------------


def _snapshot_with_state(state: str) -> TorrentSnapshot:
    return build_torrent_snapshot(make_torrent(state=state))


def test_actively_downloading_torrent() -> None:
    snapshot = _snapshot_with_state("downloading")

    assert snapshot.is_downloading is True
    assert snapshot.is_uploading is False
    assert snapshot.is_paused is False
    assert snapshot.is_active is True
    assert snapshot.is_checking is False
    assert snapshot.has_error is False


def test_actively_uploading_torrent() -> None:
    snapshot = _snapshot_with_state("uploading")

    assert snapshot.is_uploading is True
    assert snapshot.is_downloading is False
    assert snapshot.is_active is True


def test_paused_download_is_not_reported_as_actively_downloading() -> None:
    snapshot = _snapshot_with_state("pausedDL")

    assert snapshot.state_group == "stopped"
    assert snapshot.is_downloading is False
    assert snapshot.is_uploading is False
    assert snapshot.is_paused is True
    assert snapshot.is_active is False


def test_stopped_upload_5x_vocabulary_is_paused_not_uploading() -> None:
    snapshot = _snapshot_with_state("stoppedUP")

    assert snapshot.state_group == "stopped"
    assert snapshot.is_uploading is False
    assert snapshot.is_paused is True
    assert snapshot.is_active is False


def test_checking_torrent() -> None:
    snapshot = _snapshot_with_state("checkingDL")

    assert snapshot.is_checking is True
    assert snapshot.is_downloading is False
    assert snapshot.is_uploading is False
    assert snapshot.is_paused is False
    assert snapshot.is_active is True
    assert snapshot.has_error is False


def test_errored_torrent() -> None:
    snapshot = _snapshot_with_state("error")

    assert snapshot.has_error is True
    assert snapshot.is_paused is False
    assert snapshot.is_active is True
    assert snapshot.is_downloading is False
    assert snapshot.is_uploading is False
    assert snapshot.is_checking is False


def test_stalled_torrent_is_active_but_not_transferring() -> None:
    snapshot = _snapshot_with_state("stalledDL")

    assert snapshot.is_active is True
    assert snapshot.is_paused is False
    assert snapshot.is_downloading is False
    assert snapshot.is_uploading is False
    assert snapshot.is_checking is False
    assert snapshot.has_error is False


def test_unknown_state_reports_every_boolean_false_except_active() -> None:
    snapshot = _snapshot_with_state("futureUnknownState")

    assert snapshot.state_group == "unknown"
    assert snapshot.is_paused is False
    assert snapshot.is_active is True
    assert snapshot.is_downloading is False
    assert snapshot.is_uploading is False
    assert snapshot.is_checking is False
    assert snapshot.has_error is False


# --- Predicate functions, independent of TorrentSnapshot --------------------


def test_is_actively_downloading_state_excludes_paused_and_stalled() -> None:
    assert is_actively_downloading_state("downloading") is True
    assert is_actively_downloading_state("metaDL") is True
    assert is_actively_downloading_state("forcedDL") is True
    assert is_actively_downloading_state("queuedDL") is True
    assert is_actively_downloading_state("pausedDL") is False
    assert is_actively_downloading_state("stalledDL") is False


def test_is_actively_uploading_state_excludes_paused_and_stalled() -> None:
    assert is_actively_uploading_state("uploading") is True
    assert is_actively_uploading_state("forcedUP") is True
    assert is_actively_uploading_state("queuedUP") is True
    assert is_actively_uploading_state("stoppedUP") is False
    assert is_actively_uploading_state("stalledUP") is False


def test_is_checking_state_covers_every_documented_checking_variant() -> None:
    for state in (
        "checkingDL",
        "checkingUP",
        "checkingResumeData",
        "allocating",
        "moving",
    ):
        assert is_checking_state(state) is True
    assert is_checking_state("downloading") is False


def test_is_errored_state() -> None:
    assert is_errored_state("error") is True
    assert is_errored_state("missingFiles") is True
    assert is_errored_state("downloading") is False


def test_torrent_snapshot_never_exposes_a_raw_qbittorrent_api_object() -> None:
    torrent: dict[str, Any] = make_torrent()
    snapshot = build_torrent_snapshot(torrent)

    for value in (
        snapshot.hash,
        snapshot.name,
        snapshot.category,
        snapshot.state,
        snapshot.state_group,
    ):
        assert isinstance(value, str)
    for value in (snapshot.size, snapshot.download_rate, snapshot.upload_rate):
        assert isinstance(value, int)
    for value in (snapshot.progress, snapshot.ratio):
        assert isinstance(value, float)
    assert not any(value is torrent for value in vars(snapshot).values())

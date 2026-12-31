"""Test the status snapshot collection service."""

from datetime import UTC, datetime
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.features.status import (
    LIBRARY_REREAD_SECONDS,
    EngineLoad,
    Health,
    ServerStateCache,
    StatusAlert,
    StatusSnapshot,
    TransferCounts,
    TransferRates,
    build_instance_stats_from_server_state,
    build_status_snapshot_from_data,
    build_unavailable_snapshot,
    classify_torrent_state,
    collect_instance_stats,
    collect_instance_stats_delta,
    collect_library_delta,
    collect_status_snapshot,
    collect_watched_status,
    redact_host,
    snapshot_to_csv_rows,
    snapshot_to_json_dict,
    status_exit_code,
    watch_status,
)
from qbit_core.qbit.fields import (
    get_field_as_float,
    get_field_as_int,
    get_optional_float,
    get_optional_int,
)
from qbit_ops.cli.app import app
from qbit_ops.cli.rendering import format_byte_rate, format_bytes
from tests.support import FakeQbitClient, make_config, make_torrent

_USER = "user:UNMISTAKABLE-pw@"


@pytest.mark.parametrize(
    ("configured", "shown"),
    [
        (_USER + "qbit.example:8080", "qbit.example:8080"),
        (_USER + "qbit.example", "qbit.example"),
        ("user@qbit.example:8080", "qbit.example:8080"),
        (_USER + "qbit.example:8080/base", "qbit.example:8080/base"),
        (_USER + "[::1]:8080", "[::1]:8080"),
        ("a@b@qbit.example", "qbit.example"),
        (
            "http://" + _USER + "qbit.example:8080/base?x=1",
            "http://qbit.example:8080/base",
        ),
        ("HTTP://" + _USER + "qbit.example", "http://qbit.example"),
        ("https://user:p%40ss@qbit.example", "https://qbit.example"),
        ("http://" + _USER + "[::1]:8080/", "http://[::1]:8080/"),
        ("//" + _USER + "qbit.example:8080", "//qbit.example:8080"),
        (
            "http://" + _USER + "[fe80::1%eth0]:8080",
            "http://[fe80::1%eth0]:8080",
        ),
        # A user named like a scheme, behind a real one.
        (
            "http://http:UNMISTAKABLE-pw@qbit.example:8080",
            "http://qbit.example:8080",
        ),
        (
            "https://https:UNMISTAKABLE-pw@qbit.example",
            "https://qbit.example",
        ),
    ],
)
def test_the_shown_host_keeps_only_the_address(
    configured: str, shown: str
) -> None:
    assert redact_host(configured) == shown


@pytest.mark.parametrize(
    "configured",
    [
        "",
        "qbit.example",
        "qbit.example:8080",
        "HTTP://qbit.example:8080/base",
        "[::1]:8080",
        "http://[::1]:8080",
        "http://qbit.example/a%20b",
    ],
)
def test_a_host_without_credentials_is_shown_as_written(
    configured: str,
) -> None:
    assert redact_host(configured) == configured


@pytest.mark.parametrize(
    ("configured", "shown"),
    [
        (
            "http://qbit.example:8080/base?key=UNMISTAKABLE",
            "http://qbit.example:8080/base",
        ),
        ("qbit.example:8080?key=UNMISTAKABLE", "qbit.example:8080"),
        ("HTTP://qbit.example/#UNMISTAKABLE", "HTTP://qbit.example/"),
        ("//qbit.example?UNMISTAKABLE", "//qbit.example"),
        (
            "http://" + _USER + "qbit.example/base?key=UNMISTAKABLE",
            "http://qbit.example/base",
        ),
    ],
)
def test_neither_a_query_nor_a_fragment_is_shown(
    configured: str, shown: str
) -> None:
    assert redact_host(configured) == shown


@pytest.mark.parametrize(
    "configured",
    [
        "http://user:UNMISTAKABLE%40qbit.example:8080",
        "user:UNMISTAKABLE%40qbit.example",
        "//user:UNMISTAKABLE%40qbit.example/base",
        "http:user:UNMISTAKABLE%40qbit.example",
        "http://UNMISTAKABLE%40qbit.example",
        "http://[",
        "http://[qbit.example",
        "http://" + _USER + "[",
        "http://user:UNMISTAKABLE/pw@qbit.example",
        "user:UNMISTAKABLE?pw@qbit.example",
        "user:UNMISTAKABLE#pw@qbit.example",
        "http://user:UNMISTAKABLE\uff20qbit.example",
        "user:UNMISTAKABLE\uff20qbit.example",
        "http://qbit.example/a@UNMISTAKABLE",
        "ftp://" + _USER + "qbit.example",
        _USER,
        # A scheme without "//" is not one the split may keep or drop.
        "https:" + _USER + "qbit.example:1",
        "HtTp:" + _USER + "qbit.example",
        "//http://" + _USER + "qbit.example",
        "http://http://" + _USER + "qbit.example",
        "//" + _USER + "qbit.example/a@b",
        "http://user:1/UNMISTAKABLE\uff20qbit.example",
        # An encoded "@" counts as one wherever it is, however many times
        # it was encoded.
        "http://user:a/UNMISTAKABLE%40qbit.example",
        "http:/user:UNMISTAKABLE%40qbit.example",
        "http:///user:UNMISTAKABLE%40qbit.example",
        "ftp://user:UNMISTAKABLE%40qbit.example",
        "http://user:UNMISTAKABLE%2540qbit.example",
        "http://user:UNMISTAKABLE%252540qbit.example",
        "http://user:UNMISTAKABLE?x%40qbit.example",
        "http://qbit.example/a%40b",
        "http://" + _USER + "qbit.example/a%2540b",
    ],
)
def test_a_host_that_cannot_be_split_safely_is_not_quoted(
    configured: str,
) -> None:
    assert redact_host(configured) == "the address in QBIT_HOST"


@pytest.mark.parametrize("command", ["status", "doctor"])
def test_an_unsplittable_host_is_not_an_internal_error(
    runner, configure_qbit_backend, command: str
) -> None:
    configure_qbit_backend(
        config=make_config(host="http://["), client=FakeQbitClient()
    )

    result = runner.invoke(app, [command, "--format", "json"])

    assert result.exit_code != 70, result.output
    assert "Invalid IPv6 URL" not in result.output


class _StopWatch(Exception):
    """Sentinel raised by a fake `collect`/`sleep` to end a test's loop."""


class _FakeClock:
    """Deterministic monotonic clock + sleep, so tests never really wait."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleep_calls: list[float] = []

    def monotonic(self) -> float:
        """Return the current fake time."""
        return self.now

    def sleep(self, seconds: float) -> None:
        """Record the requested sleep and advance the fake clock by it."""
        self.sleep_calls.append(seconds)
        self.now += seconds


def test_classify_torrent_state_groups_qbit4_and_qbit5_active_states() -> None:
    assert classify_torrent_state("downloading") == "downloading"
    assert classify_torrent_state("metaDL") == "downloading"
    assert classify_torrent_state("forcedDL") == "downloading"
    assert classify_torrent_state("queuedDL") == "downloading"
    assert classify_torrent_state("uploading") == "seeding"
    assert classify_torrent_state("forcedUP") == "seeding"
    assert classify_torrent_state("queuedUP") == "seeding"


def test_classify_torrent_state_groups_paused_and_stopped_equally() -> None:
    assert classify_torrent_state("pausedDL") == "stopped"
    assert classify_torrent_state("stoppedDL") == "stopped"
    assert classify_torrent_state("pausedUP") == "stopped"
    assert classify_torrent_state("stoppedUP") == "stopped"


def test_status_counters_keep_a_stopped_torrent_in_its_direction() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a" * 40, state="stoppedUP"),
            make_torrent(hash="b" * 40, state="stoppedDL"),
        ]
    )

    counts = collect_status_snapshot(client, host="localhost").counts

    assert (counts.seeding, counts.downloading, counts.unknown) == (1, 1, 0)


def test_classify_torrent_state_groups_stalled_checking_and_errored() -> None:
    assert classify_torrent_state("stalledDL") == "stalled"
    assert classify_torrent_state("stalledUP") == "stalled"
    assert classify_torrent_state("checkingDL") == "checking"
    assert classify_torrent_state("checkingUP") == "checking"
    assert classify_torrent_state("checkingResumeData") == "checking"
    assert classify_torrent_state("allocating") == "checking"
    assert classify_torrent_state("moving") == "checking"
    assert classify_torrent_state("error") == "errored"
    assert classify_torrent_state("missingFiles") == "errored"


def test_classify_torrent_state_keeps_unrecognized_states_as_unknown() -> None:
    assert classify_torrent_state("somethingNew") == "unknown"


@pytest.mark.parametrize("download_state", ["downloading", "forcedMetaDL"])
def test_collect_status_snapshot_reports_healthy_with_no_alerts(
    download_state: str,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a", state="uploading", progress=1.0),
            make_torrent(hash="b", state=download_state, progress=0.4),
        ],
        download_speed=1024,
        upload_speed=2048,
    )

    snapshot = collect_status_snapshot(client, host="http://localhost:8080")

    assert snapshot.health == Health.HEALTHY
    assert snapshot.alerts == ()
    assert snapshot.counts == TransferCounts(
        total=2,
        downloading=1,
        seeding=1,
        completed=1,
        stalled=0,
        checking=0,
        errored=0,
        unknown=0,
    )
    assert snapshot.rates == TransferRates(1024, 2048)


def test_collect_status_snapshot_reports_warning_for_stalled_torrents() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a", state="stalledDL"),
            make_torrent(hash="b", state="uploading"),
        ],
    )

    snapshot = collect_status_snapshot(client)

    assert snapshot.health == Health.WARNING
    assert len(snapshot.alerts) == 1
    assert snapshot.alerts[0].code == "torrents_stalled"
    assert snapshot.alerts[0].severity == Health.WARNING
    assert snapshot.alerts[0].count == 1


def test_stalled_up_completed_from_local_data_does_not_warn() -> None:
    """A `stalledUP` torrent with `downloaded == 0` and `progress == 1`
    was assembled from local data, not the network: it needs no action,
    so it must not turn the library's health to warning nor raise the
    `torrents_stalled` alert."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash="a", state="stalledUP", progress=1.0, downloaded=0
            ),
            make_torrent(
                hash="b", state="stalledUP", progress=1.0, downloaded=0
            ),
        ],
    )

    snapshot = collect_status_snapshot(client)

    assert snapshot.health == Health.HEALTHY
    assert snapshot.alerts == ()
    # The raw per-state breakdown still reports both torrents as stalled.
    assert snapshot.counts.stalled == 2


def test_one_unexplained_stall_among_explained_ones_still_warns() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash="a", state="stalledUP", progress=1.0, downloaded=0
            ),
            make_torrent(
                hash="b", state="stalledUP", progress=1.0, downloaded=1
            ),
        ],
    )

    snapshot = collect_status_snapshot(client)

    assert snapshot.health == Health.WARNING
    assert len(snapshot.alerts) == 1
    assert snapshot.alerts[0].code == "torrents_stalled"
    assert snapshot.alerts[0].count == 1
    assert snapshot.counts.stalled == 2


def test_collect_status_snapshot_reports_critical_for_errored() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a", state="error"),
            # `downloaded > 0`: an actionable stall, not a torrent
            # completed from local data alone (see
            # `is_stalled_up_without_network_load`).
            make_torrent(hash="b", state="stalledUP", downloaded=1),
        ],
    )

    snapshot = collect_status_snapshot(client)

    assert snapshot.health == Health.CRITICAL
    codes = {alert.code for alert in snapshot.alerts}
    assert codes == {"torrents_errored", "torrents_stalled"}


def test_collect_status_snapshot_counts_unknown_states_as_warning() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash="a", state="futureState")],
    )

    snapshot = collect_status_snapshot(client)

    assert snapshot.health == Health.WARNING
    assert snapshot.counts.unknown == 1
    alert_codes = {alert.code for alert in snapshot.alerts}
    assert "torrents_unknown_state" in alert_codes


def test_collect_status_snapshot_uses_a_bounded_number_of_api_calls() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=str(index)) for index in range(50)],
    )

    collect_status_snapshot(client)

    assert client.torrents_info_calls == 1
    assert client.transfer_info_calls == 1
    assert client.torrents_trackers_calls == 0
    assert client.sync_maindata_calls == 0


def test_collect_status_snapshot_redacts_credentials_from_host() -> None:
    client = FakeQbitClient(torrents=[])

    snapshot = collect_status_snapshot(
        client,
        host="http://admin:super-secret@localhost:8080",
    )

    assert snapshot.host == "http://localhost:8080"
    assert "super-secret" not in (snapshot.host or "")


# --- InstanceStats: lifetime instance-wide totals ---------------------------


def test_build_instance_stats_from_server_state() -> None:
    stats = build_instance_stats_from_server_state(
        {
            "alltime_dl": 123_456,
            "alltime_ul": 654_321,
            "global_ratio": "1.75",
            "total_peer_connections": 42,
        }
    )

    assert stats.all_time_downloaded_bytes == 123_456
    assert stats.all_time_uploaded_bytes == 654_321
    assert stats.all_time_ratio == pytest.approx(1.75)
    assert stats.connected_peers == 42
    assert stats.instance_id is None


def test_build_instance_stats_normalizes_no_ratio_sentinel_to_none() -> None:
    """qBittorrent's `-1` means "no ratio computed yet"."""
    stats = build_instance_stats_from_server_state(
        {
            "alltime_dl": 0,
            "alltime_ul": 0,
            "global_ratio": "-1",
            "total_peer_connections": 0,
        }
    )

    assert stats.all_time_ratio is None


def test_build_instance_stats_normalizes_unparsable_ratio_to_none() -> None:
    stats = build_instance_stats_from_server_state({"global_ratio": "n/a"})

    assert stats.all_time_ratio is None
    assert stats.all_time_downloaded_bytes == 0
    assert stats.connected_peers == 0


def test_build_instance_stats_carries_the_given_instance_id() -> None:
    stats = build_instance_stats_from_server_state(
        {}, instance_id="http://localhost:8080"
    )

    assert stats.instance_id == "http://localhost:8080"


def test_collect_instance_stats_uses_exactly_one_api_call() -> None:
    client = FakeQbitClient(
        all_time_downloaded=10,
        all_time_uploaded=20,
        global_ratio="2.00",
        connected_peers=7,
    )

    stats = collect_instance_stats(client, instance_id="http://x")

    assert client.sync_maindata_calls == 1
    assert stats.all_time_downloaded_bytes == 10
    assert stats.all_time_uploaded_bytes == 20
    assert stats.all_time_ratio == pytest.approx(2.00)
    assert stats.connected_peers == 7
    assert stats.instance_id == "http://x"


# --- collect_instance_stats_delta: sync_maindata rid caching ---------------


def test_collect_instance_stats_delta_without_a_cache_matches_a_full_call() -> (
    None
):
    """A missing `cache` requests `rid=0` and behaves exactly like
    `collect_instance_stats`."""
    client = FakeQbitClient(
        all_time_downloaded=10,
        all_time_uploaded=20,
        global_ratio="2.00",
        connected_peers=7,
    )

    stats, cache = collect_instance_stats_delta(client, instance_id="http://x")

    assert client.calls[-1] == ("sync_maindata", (), {"rid": 0})
    assert stats.all_time_downloaded_bytes == 10
    assert stats.all_time_uploaded_bytes == 20
    assert stats.all_time_ratio == pytest.approx(2.00)
    assert stats.connected_peers == 7
    assert stats.instance_id == "http://x"
    assert cache.rid != 0


def test_collect_instance_stats_delta_requests_the_prior_rid() -> None:
    """The second call on the same connection echoes back the `rid` the
    first call returned, instead of requesting a full snapshot again."""
    client = FakeQbitClient(connected_peers=7)

    _, first_cache = collect_instance_stats_delta(client)
    collect_instance_stats_delta(client, cache=first_cache)

    assert client.calls[-1] == ("sync_maindata", (), {"rid": first_cache.rid})
    assert first_cache.rid != 0


def test_collect_instance_stats_delta_merges_a_partial_update() -> None:
    """A delta response only carries the keys that changed -- the merge
    must still produce every field, not just the ones just returned."""
    client = FakeQbitClient(
        all_time_downloaded=10,
        all_time_uploaded=20,
        global_ratio="2.00",
        connected_peers=7,
    )
    first_stats, first_cache = collect_instance_stats_delta(client)
    assert first_stats.connected_peers == 7

    client.connected_peers = 9  # only this field changes on the instance

    second_stats, second_cache = collect_instance_stats_delta(
        client, cache=first_cache
    )

    # The delta payload itself must not carry the unchanged keys --
    # otherwise this test could not tell a real merge from one that
    # just re-read every key off a fake that always returns everything.
    assert (
        set(second_cache.server_state) - set(first_cache.server_state) == set()
    )
    assert second_stats.connected_peers == 9
    assert second_stats.all_time_downloaded_bytes == 10
    assert second_stats.all_time_uploaded_bytes == 20
    assert second_stats.all_time_ratio == pytest.approx(2.00)


def test_the_engine_load_outlives_a_delta_that_omits_it() -> None:
    client = FakeQbitClient()
    client.engine_load = {
        "queued_tracker_announces": 3,
        "request_latency": 12500,
    }
    first, cache = collect_watched_status(client)

    client.engine_load = {**client.engine_load, "request_latency": 900}
    second, _ = collect_watched_status(client, cache=cache)

    assert first.load == EngineLoad(3, 12500)
    assert second.load == EngineLoad(3, 900)


def test_collect_instance_stats_delta_reuses_a_stale_cache() -> None:
    """`cache` defaults to an empty `ServerStateCache`, so a caller that
    never received a cache back (e.g. a cleared cache after a reconnect)
    still gets a correct, full result."""
    client = FakeQbitClient(connected_peers=3)

    stats, _ = collect_instance_stats_delta(client, cache=ServerStateCache())

    assert client.calls[-1] == ("sync_maindata", (), {"rid": 0})
    assert stats.connected_peers == 3


# --- collect_library_delta: the kept library ------------------------------

_KEPT, _GONE, _NEW = ("a" * 40, "b" * 40, "c" * 40)


class _ScriptedSyncClient(FakeQbitClient):
    """Answers `sync_maindata` with the queued payloads once it has any."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.answers: list[dict] = []

    def sync_maindata(self, rid=0):
        answer = super().sync_maindata(rid)
        return self.answers.pop(0) if self.answers else answer


def _library_client() -> _ScriptedSyncClient:
    return _ScriptedSyncClient(
        torrents=[
            make_torrent(hash=_KEPT, name="Kept", ratio=1.0),
            make_torrent(hash=_GONE, name="Gone"),
        ]
    )


def test_an_unchanged_library_is_not_read_again() -> None:
    client = _library_client()

    _, first = collect_library_delta(client, now=0.0)
    _, second = collect_library_delta(client, cache=first, now=1.0)

    assert client.torrents_info_calls == 1
    assert second.torrents == first.torrents
    assert list(second.torrents) == [_KEPT, _GONE]


def test_a_delta_merges_field_by_field_without_touching_the_kept_one() -> None:
    client = _library_client()
    _, first = collect_library_delta(client, now=0.0)

    client.torrents = [
        make_torrent(hash=_KEPT, name="Kept", ratio=2.5),
        make_torrent(hash=_NEW, name="New"),
    ]
    _, second = collect_library_delta(client, cache=first, now=1.0)

    assert client.torrents_info_calls == 1
    assert list(second.torrents) == [_KEPT, _NEW]
    assert second.torrents[_KEPT]["ratio"] == 2.5
    assert second.torrents[_KEPT]["name"] == "Kept"
    assert second.torrents[_NEW]["hash"] == _NEW
    # The previous cache may still be read on the UI thread.
    assert list(first.torrents) == [_KEPT, _GONE]
    assert first.torrents[_KEPT]["ratio"] == 1.0


def test_a_hash_removed_then_added_again_keeps_no_old_field() -> None:
    client = _library_client()
    _, first = collect_library_delta(client, now=0.0)
    client.answers = [
        {
            "rid": 2,
            "torrents_removed": [_KEPT],
            "torrents": {_KEPT: {"name": "Again"}},
        }
    ]

    _, second = collect_library_delta(client, cache=first, now=1.0)

    assert second.torrents[_KEPT] == {"hash": _KEPT, "name": "Again"}


@pytest.mark.parametrize(
    "answer, age",
    [
        ({"rid": 2, "full_update": True}, 1.0),
        ({"rid": 2}, LIBRARY_REREAD_SECONDS),
    ],
    ids=["full_update", "old_read"],
)
def test_the_library_is_read_again(answer, age) -> None:
    client = _library_client()
    _, first = collect_library_delta(client, now=0.0)
    # A rename no delta reports.
    client.torrents[0]["name"] = "Renamed"
    client.answers = [answer]

    _, second = collect_library_delta(client, cache=first, now=age)

    assert client.torrents_info_calls == 2
    assert second.torrents[_KEPT]["name"] == "Renamed"
    assert second.read_at == age


def test_a_watched_removal_no_delta_reported_ends_at_the_reread() -> None:
    client = _library_client()
    _, first = collect_watched_status(client, now=0.0)
    del client.torrents[1]
    client.answers = [{"rid": 2}]

    kept, second = collect_watched_status(client, cache=first, now=1.0)
    healed, _ = collect_watched_status(
        client, cache=second, now=LIBRARY_REREAD_SECONDS
    )

    assert (kept.counts.total, healed.counts.total) == (2, 1)
    assert client.torrents_info_calls == 0


def _free_space(snapshot: StatusSnapshot) -> dict[str, int | None]:
    return {disk.path: disk.free_bytes for disk in snapshot.disks}


def _client_with_disks(api_version: str = "2.16.0") -> FakeQbitClient:
    client = FakeQbitClient(
        api_version=api_version,
        torrents=[make_torrent(hash=_KEPT, save_path="/a")],
    )
    client.free_space_at = {"/data": 1, "/a": 2, "/b": 3}
    return client


def test_a_watch_reads_the_free_space_of_a_new_path_at_once() -> None:
    client = _client_with_disks()
    _, cache = collect_watched_status(client, now=0.0)
    client.free_space_at = {"/data": 10, "/a": 20, "/b": 30}

    same, cache = collect_watched_status(client, cache=cache, now=1.0)
    client.torrents.append(make_torrent(hash=_NEW, save_path="/b"))
    moved, _ = collect_watched_status(client, cache=cache, now=2.0)

    assert _free_space(same) == {"/data": 1, "/a": 2}
    assert _free_space(moved) == {"/data": 10, "/a": 20, "/b": 30}


def test_a_watch_asks_again_for_a_missing_free_space_after_a_minute() -> None:
    client = _client_with_disks()
    client.free_space_at = {"/data": 1, "/a": -1}
    first, cache = collect_watched_status(client, now=0.0)
    client.free_space_at = {"/data": 10, "/a": 20}

    early, cache = collect_watched_status(client, cache=cache, now=59.0)
    late, _ = collect_watched_status(client, cache=cache, now=60.0)

    assert _free_space(first) == _free_space(early) == {"/data": 1, "/a": None}
    assert _free_space(late) == {"/data": 10, "/a": 20}


def test_a_watch_of_an_older_server_shows_the_free_space_it_is_sent() -> None:
    client = _client_with_disks(api_version="2.15.1")
    client.free_space = 1000
    first, cache = collect_watched_status(client, now=0.0)
    client.free_space = 900

    second, _ = collect_watched_status(client, cache=cache, now=1.0)

    assert _free_space(first)["/data"] == 1000
    assert _free_space(second)["/data"] == 900


def test_a_kept_server_state_holds_what_the_stats_read_and_no_more() -> None:
    read: set[str] = set()

    class _Recorded(dict[str, Any]):
        def get(self, key: str, default: Any = None) -> Any:
            read.add(key)
            return super().get(key, default)

    build_instance_stats_from_server_state(_Recorded())
    sent = {name: 7 for name in read} | {f"unread_{n}": n for n in range(3)}
    client = _library_client()
    client.answers = [
        {"rid": 1, "full_update": True, "server_state": sent},
        {"rid": 2, "server_state": {"unread_later": 1, "dht_nodes": 9}},
    ]

    first_stats, first = collect_library_delta(client, now=0.0)
    second_stats, second = collect_library_delta(client, cache=first, now=1.0)

    assert set(first.server.server_state) == read
    assert set(second.server.server_state) == read
    assert first_stats == build_instance_stats_from_server_state(sent)
    assert second_stats == build_instance_stats_from_server_state(
        sent | {"dht_nodes": 9}
    )


@pytest.mark.parametrize("server_state", [None, [], 5])
def test_a_watch_takes_a_server_state_of_the_wrong_shape_as_absent(
    server_state: object,
) -> None:
    client = _library_client()
    client.answers = [
        {"rid": 1, "full_update": True, "server_state": server_state},
        {"rid": 2, "server_state": server_state},
    ]

    _, first = collect_watched_status(client, now=0.0)
    _, second = collect_watched_status(client, cache=first, now=1.0)

    assert second.server.server_state == {}


def test_a_full_answer_replaces_the_watched_library() -> None:
    client = _library_client()
    _, first = collect_watched_status(client, now=0.0)
    del client.torrents[1]
    client.shared_session = True

    after, _ = collect_watched_status(client, cache=first, now=1.0)

    assert after.counts.total == 1


def test_a_shared_session_watch_counts_from_the_listing() -> None:
    client = _library_client()
    client.shared_session = True
    _, cache = collect_watched_status(client, now=0.0)
    _, cache = collect_watched_status(client, cache=cache, now=1.0)

    del client.torrents[1]
    removed, cache = collect_watched_status(client, cache=cache, now=2.0)
    client.torrents.append(make_torrent(hash=_NEW, name="New"))
    added, _ = collect_watched_status(client, cache=cache, now=3.0)

    assert (removed.counts.total, added.counts.total) == (1, 2)
    assert client.sync_maindata_calls == 2
    assert client.torrents_info_calls == 2


def test_a_watch_follows_deltas_again_once_the_session_is_its_own() -> None:
    client = _library_client()
    client.shared_session = True
    cache = None
    for now in (0.0, 1.0, 2.0):
        _, cache = collect_watched_status(client, cache=cache, now=now)
    client.shared_session = False
    client.calls.clear()
    client.torrents_info_calls = 0

    # The reread is due 60 seconds after the last full answer, at 1.0.
    reread_at = LIBRARY_REREAD_SECONDS + 1
    _, cache = collect_watched_status(client, cache=cache, now=reread_at)
    _, cache = collect_watched_status(client, cache=cache, now=reread_at + 1)
    del client.torrents[1]
    after, _ = collect_watched_status(client, cache=cache, now=reread_at + 2)

    rids = [
        kwargs["rid"]
        for name, _, kwargs in client.calls
        if name == "sync_maindata"
    ]
    assert rids[0] == 0 and len(rids) == 3 and all(rids[1:])
    assert client.torrents_info_calls == 0
    assert after.counts.total == 1


def test_build_unavailable_snapshot_reports_unavailable_health() -> None:
    snapshot = build_unavailable_snapshot(
        code="qbittorrent_unavailable",
        message="Unable to connect to qBittorrent at http://localhost:8080.",
    )

    assert snapshot.health == Health.UNAVAILABLE
    assert snapshot.connected is False
    assert snapshot.alerts[0].code == "qbittorrent_unavailable"


def test_status_exit_code_maps_every_health_value() -> None:
    assert status_exit_code(Health.HEALTHY) == 0
    assert status_exit_code(Health.WARNING) == 1
    assert status_exit_code(Health.CRITICAL) == 2
    assert status_exit_code(Health.UNAVAILABLE) == 3


def test_snapshot_to_json_dict_has_the_documented_shape() -> None:
    snapshot = StatusSnapshot(
        schema_version="1",
        generated_at=collect_status_snapshot(FakeQbitClient()).generated_at,
        health=Health.WARNING,
        connected=True,
        host="http://localhost:8080",
        qbittorrent_version="5.0.1",
        api_version="2.9.3",
        counts=TransferCounts(1, 0, 0, 0, 1, 0, 0, 0),
        rates=TransferRates(100, 200),
        alerts=(
            StatusAlert(
                code="torrents_stalled",
                severity=Health.WARNING,
                message="1 stalled torrent(s)",
                count=1,
            ),
        ),
    )

    payload = snapshot_to_json_dict(snapshot)

    assert payload["schema_version"] == "1"
    assert payload["health"] == "warning"
    assert payload["connection"] == {
        "connected": True,
        "host": "http://localhost:8080",
        "qbittorrent_version": "5.0.1",
        "api_version": "2.9.3",
    }
    assert payload["transfers"]["stalled"] == 1
    assert payload["rates"] == {
        "download_bytes_per_second": 100,
        "upload_bytes_per_second": 200,
    }
    assert payload["alerts"] == [
        {
            "code": "torrents_stalled",
            "severity": "warning",
            "message": "1 stalled torrent(s)",
            "count": 1,
        }
    ]


def test_snapshot_to_csv_rows_is_a_stable_key_value_table() -> None:
    snapshot = build_unavailable_snapshot(
        code="qbittorrent_unavailable",
        message="Unable to connect.",
        host="http://localhost:8080",
    )

    rows = snapshot_to_csv_rows(snapshot)

    assert ("connection", "health", "unavailable") in rows
    assert ("connection", "host", "http://localhost:8080") in rows
    assert ("transfers", "total", "") in rows
    assert ("rates", "download_bytes_per_second", "") in rows
    assert ("alerts", "qbittorrent_unavailable", "Unable to connect.") in rows


def test_format_byte_rate_uses_binary_units() -> None:
    assert format_byte_rate(0) == "0 B/s"
    assert format_byte_rate(512) == "512 B/s"
    assert format_byte_rate(1536) == "1.5 KiB/s"
    assert format_byte_rate(13_002_342) == "12.4 MiB/s"
    assert format_byte_rate(5_368_709_120) == "5.0 GiB/s"


# --- integers no qBittorrent counter can hold --------------------------

_HUGE = 10**400
_LARGEST = 2**63 - 1


def test_formatting_accepts_any_integer() -> None:
    assert format_bytes(_LARGEST) == "8388608.0 TiB"
    assert format_bytes(_HUGE) == "8388608.0 TiB"
    assert format_bytes(-_HUGE) == "0 B"
    assert format_byte_rate(_HUGE) == "8388608.0 TiB/s"


@pytest.mark.parametrize("value", [_HUGE, -_HUGE, _LARGEST + 1])
def test_a_number_out_of_range_is_read_as_no_value(value: int) -> None:
    item = {"field": value}

    assert get_field_as_int(item, "field") == 0
    assert get_optional_int(item, "field") is None


@pytest.mark.parametrize("value", [_HUGE, -_HUGE])
def test_a_number_too_large_for_a_float_is_read_as_no_value(
    value: int,
) -> None:
    item = {"field": value}

    assert get_field_as_float(item, "field") == 0.0
    assert get_optional_float(item, "field") is None
    stats = build_instance_stats_from_server_state({"global_ratio": value})
    assert stats.all_time_ratio is None


def test_every_value_qbittorrent_can_hold_is_read_as_sent() -> None:
    for value in (-(2**63), -1, 0, _LARGEST):
        assert get_field_as_int({"field": value}, "field") == value
        assert get_optional_int({"field": value}, "field") == value


_HUGE_TORRENT = make_torrent(
    size=_HUGE,
    uploaded=_HUGE,
    downloaded=1,
    ratio=_HUGE,
    dlspeed=_HUGE,
    upspeed=_HUGE,
    seeding_time=_HUGE,
    added_on=_HUGE,
)


def test_stats_answer_for_a_torrent_with_giant_numbers(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=[_HUGE_TORRENT]))

    result = runner.invoke(app, ["torrents", "stats"])

    assert result.exit_code == 0, result.output


# A JSON number too large for a double, such as `1e999`, reads as infinity.
_INFINITE: Any = float("inf")


_NOT_FINITE: list[Any] = [_INFINITE, -_INFINITE, float("nan")]


@pytest.mark.parametrize("value", _NOT_FINITE, ids=str)
def test_a_number_that_is_not_finite_is_read_as_no_value(value: float) -> None:
    item = {"field": value}

    assert get_field_as_int(item, "field") == 0
    assert get_optional_int(item, "field") is None
    assert get_field_as_float(item, "field") == 0.0
    assert get_optional_float(item, "field") is None


def _non_finite_client(value: Any) -> FakeQbitClient:
    torrent = make_torrent(
        size=value,
        uploaded=value,
        downloaded=value,
        ratio=value,
        progress=value,
        dlspeed=value,
        upspeed=value,
        dl_limit=value,
        up_limit=value,
        seeding_time=value,
        added_on=value,
        completion_on=value,
        last_activity=value,
        trackers_count=value,
    )
    tracker = {"url": "https://tracker.example/announce", "status": value}
    return FakeQbitClient(
        torrents=[torrent],
        trackers_by_hash={torrent["hash"]: [tracker]},
        global_ratio=str(value),
        download_speed=value,
        upload_speed=value,
        all_time_downloaded=value,
        all_time_uploaded=value,
        session_downloaded=value,
        session_uploaded=value,
        free_space=value,
        dht_nodes=value,
        download_rate_limit=value,
        upload_rate_limit=value,
        connected_peers=value,
    )


_HASH = make_torrent()["hash"]


@pytest.mark.parametrize(
    "command",
    [
        ["status"],
        ["torrents", "list"],
        ["torrents", "stats"],
        ["torrents", "inspect", "--hash", _HASH],
        ["torrents", "pause", "--all", "--dry-run"],
        ["explain", "torrent", "--hash", _HASH],
        ["trackers", "status"],
        ["status", "--format", "json"],
        ["torrents", "list", "--format", "json"],
        ["torrents", "stats", "--format", "json"],
    ],
    ids=" ".join,
)
@pytest.mark.parametrize("value", _NOT_FINITE, ids=str)
def test_a_command_answers_for_numbers_that_are_not_finite(
    runner: CliRunner,
    configure_qbit_backend,
    command: list[str],
    value: float,
) -> None:
    configure_qbit_backend(client=_non_finite_client(value))

    result = runner.invoke(app, command)

    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert result.exit_code < 64, result.output
    if "json" in command:
        assert "Infinity" not in result.stdout
        assert "NaN" not in result.stdout


@pytest.mark.parametrize(
    "selection",
    [["--ratio-max", "2"], ["--progress-max", "0.5"], ["--incomplete"]],
    ids=" ".join,
)
@pytest.mark.parametrize("value", _NOT_FINITE, ids=str)
def test_a_bound_never_selects_a_number_that_is_not_finite(
    runner: CliRunner,
    configure_qbit_backend,
    selection: list[str],
    value: float,
) -> None:
    torrent = make_torrent(name="UNKNOWNVALUE", ratio=value, progress=value)
    configure_qbit_backend(client=FakeQbitClient(torrents=[torrent]))

    result = runner.invoke(
        app, ["torrents", "pause", *selection, "--dry-run", "--verbose"]
    )

    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert "UNKNOWNVALUE" not in result.output


# --- watch_status() loop -------------------------------------------------


def _healthy_snapshot(**overrides: object) -> StatusSnapshot:
    defaults: dict[str, object] = dict(
        schema_version="1",
        generated_at=None,
        health=Health.HEALTHY,
        connected=True,
        host=None,
        qbittorrent_version="5.0.1",
        api_version="2.9.3",
        counts=TransferCounts(1, 0, 1, 1, 0, 0, 0, 0),
        rates=TransferRates(0, 0),
        alerts=(),
    )
    defaults.update(overrides)
    if defaults["generated_at"] is None:
        defaults["generated_at"] = datetime.now(UTC)
    return StatusSnapshot(**defaults)  # type: ignore[arg-type]


def test_watch_status_reuses_the_injected_collector_every_iteration() -> None:
    clock = _FakeClock()
    call_count = 0

    def collect() -> StatusSnapshot:
        nonlocal call_count
        call_count += 1
        if call_count > 4:
            raise _StopWatch
        return _healthy_snapshot()

    with pytest.raises(_StopWatch):
        watch_status(
            collect=collect,
            emit=lambda snapshot: None,
            interval=1.0,
            sleep=clock.sleep,
            now=clock.monotonic,
        )

    assert call_count == 5


def test_watch_status_emits_snapshots_in_order() -> None:
    clock = _FakeClock()
    emitted: list[Health] = []
    healths = [Health.HEALTHY, Health.WARNING, Health.CRITICAL]

    def collect() -> StatusSnapshot:
        if not healths:
            raise _StopWatch
        return _healthy_snapshot(health=healths.pop(0))

    with pytest.raises(_StopWatch):
        watch_status(
            collect=collect,
            emit=lambda snapshot: emitted.append(snapshot.health),
            interval=1.0,
            sleep=clock.sleep,
            now=clock.monotonic,
        )

    assert emitted == [Health.HEALTHY, Health.WARNING, Health.CRITICAL]


def test_watch_status_uses_the_injected_sleep() -> None:
    clock = _FakeClock()
    count = 0

    def collect() -> StatusSnapshot:
        nonlocal count
        count += 1
        if count > 2:
            raise _StopWatch
        return _healthy_snapshot()

    with pytest.raises(_StopWatch):
        watch_status(
            collect=collect,
            emit=lambda snapshot: None,
            interval=1.0,
            sleep=clock.sleep,
            now=clock.monotonic,
        )

    assert clock.sleep_calls
    assert all(delay == pytest.approx(1.0) for delay in clock.sleep_calls)


def test_watch_status_never_requests_a_negative_sleep() -> None:
    clock = _FakeClock()
    count = 0

    def collect() -> StatusSnapshot:
        nonlocal count
        count += 1
        clock.now += 5.0  # slower than the 1.0s interval
        if count > 3:
            raise _StopWatch
        return _healthy_snapshot()

    with pytest.raises(_StopWatch):
        watch_status(
            collect=collect,
            emit=lambda snapshot: None,
            interval=1.0,
            sleep=clock.sleep,
            now=clock.monotonic,
        )

    assert clock.sleep_calls == []


def test_watch_status_targets_cycle_start_to_avoid_drift() -> None:
    clock = _FakeClock()
    count = 0

    def collect() -> StatusSnapshot:
        nonlocal count
        count += 1
        clock.now += 0.4
        if count > 1:
            raise _StopWatch
        return _healthy_snapshot()

    with pytest.raises(_StopWatch):
        watch_status(
            collect=collect,
            emit=lambda snapshot: None,
            interval=1.0,
            sleep=clock.sleep,
            now=clock.monotonic,
        )

    assert clock.sleep_calls == [pytest.approx(0.6)]


def test_watch_status_never_overlaps_collection() -> None:
    """The loop is a plain synchronous `while True`, so overlap is
    structurally impossible; this pins that invariant down with an
    explicit re-entrancy guard so a future change introducing real
    concurrency would be caught here.
    """
    clock = _FakeClock()
    in_progress = False
    count = 0

    def collect() -> StatusSnapshot:
        nonlocal in_progress, count
        assert not in_progress, "collect() re-entered before it returned"
        in_progress = True
        count += 1
        snapshot = _healthy_snapshot()
        in_progress = False
        if count > 3:
            raise _StopWatch
        return snapshot

    with pytest.raises(_StopWatch):
        watch_status(
            collect=collect,
            emit=lambda snapshot: None,
            interval=1.0,
            sleep=clock.sleep,
            now=clock.monotonic,
        )


def test_watch_status_continues_through_unavailable_snapshots() -> None:
    clock = _FakeClock()
    emitted: list[Health] = []
    count = 0

    def collect() -> StatusSnapshot:
        nonlocal count
        count += 1
        if count > 4:
            raise _StopWatch
        return build_unavailable_snapshot(
            code="qbittorrent_unavailable", message="temporary blip"
        )

    with pytest.raises(_StopWatch):
        watch_status(
            collect=collect,
            emit=lambda snapshot: emitted.append(snapshot.health),
            interval=1.0,
            sleep=clock.sleep,
            now=clock.monotonic,
        )

    assert emitted == [Health.UNAVAILABLE] * 4


def test_watch_status_recovers_to_healthy_after_unavailable() -> None:
    clock = _FakeClock()
    emitted: list[Health] = []
    outcomes = [
        build_unavailable_snapshot(
            code="qbittorrent_unavailable", message="temporary blip"
        ),
        _healthy_snapshot(health=Health.HEALTHY),
    ]

    def collect() -> StatusSnapshot:
        if not outcomes:
            raise _StopWatch
        return outcomes.pop(0)

    with pytest.raises(_StopWatch):
        watch_status(
            collect=collect,
            emit=lambda snapshot: emitted.append(snapshot.health),
            interval=1.0,
            sleep=clock.sleep,
            now=clock.monotonic,
        )

    assert emitted == [Health.UNAVAILABLE, Health.HEALTHY]


def test_malformed_non_mapping_transfer_info_fails_explicitly() -> None:
    """`build_status_snapshot_from_data` does not bypass
    `qbit_core.qbit.fields.get_transfer_rates` with a direct `.get()`
    call: a non-mapping payload must fail with an explicit `TypeError`,
    not an accidental `AttributeError`.
    """

    class _NotAMapping:
        pass

    with pytest.raises(TypeError, match="mapping"):
        build_status_snapshot_from_data(
            qbittorrent_version="5.0.1",
            api_version="2.11.4",
            transfer_info_data=_NotAMapping(),
            torrents=[],
        )

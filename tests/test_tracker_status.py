"""Test the `trackers status` domain model: collection and aggregation."""

from typing import Any

import pytest
from qbittorrentapi import (
    APIConnectionError,
    Forbidden403Error,
    InternalServerError500Error,
    NotFound404Error,
)

from qbit_core.errors import InvalidInputError, QbitAuthenticationError
from qbit_core.features.explain import explain_torrent, explain_tracker
from qbit_core.features.torrents import (
    build_torrent_filter,
    get_safe_tracker_details,
)
from qbit_core.features.tracker_status import (
    TrackerHealth,
    TrackerSortField,
    classify_raw_tracker_status,
    collect_tracker_status,
    parse_tracker_sort_field,
    sort_tracker_aggregates,
    tracker_status_exit_code,
    tracker_status_report_to_csv_rows,
    tracker_status_report_to_dict,
)
from qbit_core.features.trackers import (
    inspect_tracker,
    normalize_tracker_host,
)
from qbit_core.shared.selection import Range
from qbit_core.shared.sorting import SortDirection
from qbit_ops.cli.wording import cli_message
from tests.support import FakeQbitClient, make_torrent

HASH_A = "a" * 40
HASH_B = "b" * 40
HASH_C = "c" * 40
PASSKEY_URL = "https://tracker.example/announce/SUPERSECRETPASSKEY"


# --- Identity normalization -------------------------------------------------


def test_identity_strips_scheme_path_query_and_userinfo() -> None:
    identity = normalize_tracker_host(
        "https://user:pass@tracker.example/announce/PASSKEY?x=1"
    )
    assert identity == "tracker.example"


def test_identity_preserves_non_default_port() -> None:
    identity = normalize_tracker_host("https://tracker.example:6969/announce")
    assert identity == "tracker.example:6969"


def test_identity_does_not_collapse_default_port() -> None:
    """Deliberate: `normalize_tracker_host` is reused unchanged from the
    torrent- filter pipeline (`--tracker`), so it must behave identically
    everywhere.
    """
    assert normalize_tracker_host("https://tracker.example:443/x") == (
        "tracker.example:443"
    )
    assert normalize_tracker_host("https://tracker.example/x") == (
        "tracker.example"
    )


def test_dht_pex_lsd_are_excluded_from_the_report() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [
                {"url": "** [DHT] **", "status": 0},
                {"url": "** [PeX] **", "status": 0},
                {"url": "** [LSD] **", "status": 0},
            ]
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert report.trackers == ()
    assert report.overall_health is TrackerHealth.HEALTHY


def test_an_unparsable_reported_host_is_grouped_as_unknown_not_fatal() -> None:
    """`url` here is qBittorrent-reported, not operator-supplied, so this
    module must use `tracker_host_or_none` rather than the raising
    `normalize_tracker_host` (see `tracker_host_or_none`'s own
    docstring). An out-of-range port must be counted, not abort
    collection -- matching this module's own documented contract
    ("A lookup failure is caught and counted rather than aborting")."""
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [
                {"url": "http://tracker.example:99999/announce", "status": 2}
            ]
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert report.collection_errors == 0
    assert [tracker.identity for tracker in report.trackers] == ["unknown"]


# --- Raw status mapping ------------------------------------------------------


def test_classify_raw_tracker_status_maps_every_known_code() -> None:
    assert classify_raw_tracker_status(0) == (TrackerHealth.DISABLED, False)
    assert classify_raw_tracker_status(1) == (TrackerHealth.WARNING, True)
    assert classify_raw_tracker_status(2) == (TrackerHealth.HEALTHY, True)
    assert classify_raw_tracker_status(3) == (TrackerHealth.HEALTHY, True)
    assert classify_raw_tracker_status(4) == (TrackerHealth.CRITICAL, True)
    assert classify_raw_tracker_status(5) == (TrackerHealth.CRITICAL, True)
    assert classify_raw_tracker_status(6) == (TrackerHealth.CRITICAL, True)


def test_classify_raw_tracker_status_accepts_string_codes() -> None:
    assert classify_raw_tracker_status("2") == (TrackerHealth.HEALTHY, True)
    assert classify_raw_tracker_status("disabled") == (
        TrackerHealth.DISABLED,
        False,
    )


def test_classify_raw_tracker_status_handles_unknown_values() -> None:
    assert classify_raw_tracker_status(99) == (TrackerHealth.UNKNOWN, None)
    assert classify_raw_tracker_status("garbage") == (
        TrackerHealth.UNKNOWN,
        None,
    )
    assert classify_raw_tracker_status(None) == (TrackerHealth.UNKNOWN, None)


# --- Aggregation --------------------------------------------------------------


def test_deterministic_ordering_is_alphabetical_by_identity() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [
                {"url": "https://z.example/announce", "status": 2},
                {"url": "https://a.example/announce", "status": 2},
            ]
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert [t.identity for t in report.trackers] == [
        "a.example",
        "z.example",
    ]


def test_multiple_endpoints_for_the_same_tracker_on_one_torrent_merge() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [
                {"url": "https://tracker.example/announce1", "status": 2},
                {"url": "https://tracker.example/announce2", "status": 2},
            ]
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert len(report.trackers) == 1
    aggregate = report.trackers[0]
    assert aggregate.torrent_count == 1
    assert aggregate.endpoint_count == 2
    assert aggregate.healthy_count == 2


def test_same_tracker_across_multiple_torrents_counts_each_torrent_once() -> (
    None
):
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="T1"),
            make_torrent(hash=HASH_B, name="T2"),
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}],
            HASH_B: [{"url": "https://tracker.example/announce", "status": 2}],
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert len(report.trackers) == 1
    assert report.trackers[0].torrent_count == 2
    assert report.trackers[0].endpoint_count == 2


def test_mixed_healthy_and_failing_endpoints_produce_warning() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="T1"),
            make_torrent(hash=HASH_B, name="T2"),
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}],
            HASH_B: [{"url": "https://tracker.example/announce", "status": 4}],
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert report.trackers[0].health is TrackerHealth.WARNING
    assert report.overall_health is TrackerHealth.WARNING


def test_all_failing_endpoints_produce_critical() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 4}],
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert report.trackers[0].health is TrackerHealth.CRITICAL
    assert report.overall_health is TrackerHealth.CRITICAL


def test_disabled_only_tracker_is_disabled_not_critical() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 0}],
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert report.trackers[0].health is TrackerHealth.DISABLED
    assert report.overall_health is TrackerHealth.HEALTHY
    assert tracker_status_exit_code(report.overall_health) == 0


def test_disabled_endpoint_does_not_drag_down_a_working_tracker() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="T1"),
            make_torrent(hash=HASH_B, name="T2"),
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}],
            HASH_B: [{"url": "https://tracker.example/announce", "status": 0}],
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert report.trackers[0].health is TrackerHealth.HEALTHY
    assert report.trackers[0].disabled_count == 1


def test_all_unknown_endpoints_produce_unknown() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [
                {"url": "https://tracker.example/announce", "status": "weird"}
            ],
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert report.trackers[0].health is TrackerHealth.UNKNOWN
    assert report.overall_health is TrackerHealth.WARNING


# --- Partial collection failures ---------------------------------------------


def test_partial_collection_failure_keeps_other_observations() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="T1"),
            make_torrent(hash=HASH_B, name="T2"),
        ],
        trackers_by_hash={
            HASH_B: [{"url": "https://tracker.example/announce", "status": 2}],
        },
        tracker_error_hashes={HASH_A},
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert report.collection_errors == 1
    assert len(report.trackers) == 1
    assert report.trackers[0].health is TrackerHealth.HEALTHY
    assert report.overall_health is TrackerHealth.WARNING
    assert tracker_status_exit_code(report.overall_health) == 1


def test_total_collection_failure_is_unavailable() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        tracker_error_hashes={HASH_A},
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert report.collection_errors == 1
    assert report.overall_health is TrackerHealth.UNAVAILABLE
    assert tracker_status_exit_code(report.overall_health) == 3


def test_empty_selection_is_healthy_not_an_error() -> None:
    client = FakeQbitClient(torrents=[])

    report = collect_tracker_status(
        client, build_torrent_filter(categories=["nonexistent"])
    )

    assert report.matched_torrents == 0
    assert report.trackers == ()
    assert report.overall_health is TrackerHealth.HEALTHY
    assert tracker_status_exit_code(report.overall_health) == 0


# --- `--tracker` filtering ----------------------------------------------------


def test_tracker_filter_restricts_the_report_not_the_scan() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="T1"),
            make_torrent(hash=HASH_B, name="T2"),
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}],
            HASH_B: [{"url": "https://other.example/announce", "status": 2}],
        },
    )

    report = collect_tracker_status(
        client, build_torrent_filter(trackers=("tracker.example",))
    )

    assert [t.identity for t in report.trackers] == ["tracker.example"]
    assert client.torrents_trackers_calls == 2


def test_exclude_tracker_fails_explicitly_rather_than_being_dropped() -> None:
    """`collect_tracker_status` strips the tracker criteria from its cheap
    pass, because it inspects every selected torrent anyway. `--tracker`
    survives as a *report* restriction; `--exclude-tracker` has no such
    meaning here, so it must fail loudly instead of silently selecting
    more torrents than the operator asked for."""
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}],
        },
    )

    with pytest.raises(InvalidInputError) as error:
        collect_tracker_status(
            client,
            build_torrent_filter(trackers_excluded=["tracker.example"]),
        )

    assert "--exclude-tracker" in cli_message(error.value)
    assert client.torrents_info_calls == 0


def test_tracker_filter_matching_no_identity_is_healthy_empty() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 4}],
        },
    )

    report = collect_tracker_status(
        client, build_torrent_filter(trackers=("unrelated.example",))
    )

    assert report.trackers == ()
    assert report.overall_health is TrackerHealth.HEALTHY


# --- Representative message sanitization --------------------------------------


def test_representative_message_strips_embedded_urls() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [
                {
                    "url": "https://tracker.example/announce",
                    "status": 4,
                    "msg": f"Failure connecting to {PASSKEY_URL}",
                }
            ],
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    message = report.trackers[0].representative_message
    assert message is not None
    assert "SUPERSECRETPASSKEY" not in message
    assert "<redacted-url>" in message


def test_representative_message_prefers_the_most_severe_endpoint() -> None:
    """`torrent_a` (scanned first, by name order) is healthy with its own
    message; `torrent_b` is critical with a different message. The aggregate
    is WARNING (a mix, not all-critical) -- but the message an operator sees
    must come from the endpoint that is actually the problem, not whichever
    endpoint happened to be read first.
    """
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="A"),
            make_torrent(hash=HASH_B, name="B"),
        ],
        trackers_by_hash={
            HASH_A: [
                {
                    "url": "https://tracker.example/announce",
                    "status": 2,
                    "msg": "all good here",
                }
            ],
            HASH_B: [
                {
                    "url": "https://tracker.example/announce",
                    "status": 4,
                    "msg": "connection refused",
                }
            ],
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    aggregate = report.trackers[0]
    assert aggregate.health is TrackerHealth.WARNING
    assert aggregate.representative_message == "connection refused"


# --- Secret-freedom across every serialization --------------------------------


def test_no_passkey_leaks_in_json_dict_or_csv_rows() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [
                {
                    "url": PASSKEY_URL,
                    "status": 4,
                    "msg": f"error at {PASSKEY_URL}",
                }
            ],
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    payload = tracker_status_report_to_dict(report)
    csv_rows = tracker_status_report_to_csv_rows(report)

    assert "SUPERSECRETPASSKEY" not in str(payload)
    assert all(
        "SUPERSECRETPASSKEY" not in cell for row in csv_rows for cell in row
    )


# --- API-call behavior --------------------------------------------------------


def test_no_calls_for_torrents_filtered_out_by_cheap_filters() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="T1", category="movies"),
            make_torrent(hash=HASH_B, name="T2", category="tv"),
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}],
            HASH_B: [{"url": "https://tracker.example/announce", "status": 2}],
        },
    )

    collect_tracker_status(client, build_torrent_filter(categories=["movies"]))

    assert client.torrents_trackers_calls == 1


def test_at_most_one_lookup_per_surviving_torrent() -> None:
    """On a server that does not honor `include_trackers` (the default
    fake), the one library read is followed by one `torrents_trackers()`
    per surviving torrent."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="T1"),
            make_torrent(hash=HASH_B, name="T2"),
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}],
            HASH_B: [{"url": "https://tracker.example/announce", "status": 2}],
        },
    )

    collect_tracker_status(client, build_torrent_filter())

    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == 2


def test_a_capable_server_collapses_the_scan_to_one_call() -> None:
    """The whole point of `include_trackers`: on a server that honors it
    (Web API >= 2.11.4), the bulk `torrents_info(include_trackers=True)`
    call returns every tracker directly, and no per-torrent
    `torrents_trackers()` call is ever made -- regardless of library
    size. Reintroduce the regression (drop `include_trackers_supported`)
    to see this test fail: `torrents_trackers_calls` goes from 0 to 2."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="T1"),
            make_torrent(hash=HASH_B, name="T2"),
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}],
            HASH_B: [{"url": "https://tracker.example/announce", "status": 2}],
        },
        include_trackers_supported=True,
    )

    report = collect_tracker_status(client, build_torrent_filter())

    # One read for both SELECT and INSPECT, whatever the library size.
    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == 0
    assert report.matched_torrents == 2
    assert report.collection_errors == 0


# --- Per-tracker volume -----------------------------------------------------

TRACKER_ONE = "https://one.example/announce"
TRACKER_TWO = "https://two.example/announce"


def _healthy(url: str) -> dict[str, object]:
    return {"url": url, "status": 2}


def test_an_unknown_total_makes_its_tracker_total_unknown() -> None:
    """`-1` is qBittorrent's "never set" marker, written literally here
    rather than imported, so this assertion cannot drift along with the
    code it checks. A transfer total one torrent lacks is unknown, as the
    buffer is; the marker never reaches a sum.
    """
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A,
                name="T1",
                downloaded=1_000,
                uploaded=2_000,
                seeding_time=3_600,
            ),
            make_torrent(
                hash=HASH_B,
                name="T2",
                downloaded=-1,
                uploaded=-1,
                seeding_time=-1,
            ),
        ],
        trackers_by_hash={
            HASH_A: [_healthy(TRACKER_ONE)],
            HASH_B: [_healthy(TRACKER_ONE)],
        },
    )

    aggregate = collect_tracker_status(client, build_torrent_filter()).trackers[
        0
    ]

    assert aggregate.torrent_count == 2
    assert aggregate.downloaded_bytes is None
    assert aggregate.uploaded_bytes is None
    assert aggregate.aggregate_ratio is None
    assert aggregate.buffer_bytes is None
    assert aggregate.seeding_time_total_seconds == 3_600


def test_tracker_ratio_is_the_ratio_of_the_totals() -> None:
    """Never the mean of the per-torrent ratios: that would weigh a tiny
    torrent like a huge one. Here the two answers are far apart -- the
    mean is 1.0, the ratio of the totals is 0.2.
    """
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A, name="T1", downloaded=100, uploaded=200, ratio=2.0
            ),
            make_torrent(
                hash=HASH_B, name="T2", downloaded=900, uploaded=0, ratio=0.0
            ),
        ],
        trackers_by_hash={
            HASH_A: [_healthy(TRACKER_ONE)],
            HASH_B: [_healthy(TRACKER_ONE)],
        },
    )

    aggregate = collect_tracker_status(client, build_torrent_filter()).trackers[
        0
    ]

    assert aggregate.downloaded_bytes == 1_000
    assert aggregate.uploaded_bytes == 200
    assert aggregate.aggregate_ratio == pytest.approx(0.2)


def test_tracker_ratio_is_undefined_rather_than_zero_when_nothing_read() -> (
    None
):
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="T1", downloaded=0, uploaded=5)
        ],
        trackers_by_hash={HASH_A: [_healthy(TRACKER_ONE)]},
    )

    aggregate = collect_tracker_status(client, build_torrent_filter()).trackers[
        0
    ]

    assert aggregate.aggregate_ratio is None


def test_excl_counts_the_torrents_a_tracker_is_the_only_identity_of() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="Shared"),
            make_torrent(hash=HASH_B, name="Sole"),
        ],
        trackers_by_hash={
            HASH_A: [_healthy(TRACKER_ONE), _healthy(TRACKER_TWO)],
            HASH_B: [_healthy(TRACKER_ONE)],
        },
    )

    by_identity = {
        aggregate.identity: aggregate
        for aggregate in collect_tracker_status(
            client, build_torrent_filter()
        ).trackers
    }

    assert by_identity["one.example"].torrent_count == 2
    assert by_identity["one.example"].exclusive_torrent_count == 1
    assert by_identity["two.example"].torrent_count == 1
    assert by_identity["two.example"].exclusive_torrent_count == 0


def test_a_disabled_endpoint_still_counts_as_another_identity_for_excl() -> (
    None
):
    """The operator disabled that tracker, they did not remove it, and
    they can re-enable it -- so the torrent is not exclusive to the
    other one.
    """
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [_healthy(TRACKER_ONE), {"url": TRACKER_TWO, "status": 0}]
        },
    )

    aggregates = collect_tracker_status(client, build_torrent_filter()).trackers

    assert {aggregate.identity for aggregate in aggregates} == {
        "one.example",
        "two.example",
    }
    assert all(
        aggregate.exclusive_torrent_count == 0 for aggregate in aggregates
    )


def test_summing_a_column_over_trackers_can_exceed_the_library_total() -> None:
    """A torrent announcing to two trackers counts entirely in both, so
    the per-tracker columns do not partition the library. `EXCL` is what
    distinguishes the double-counted torrents from the rest.
    """
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="Shared", size=1_000),
            make_torrent(hash=HASH_B, name="Sole", size=500),
        ],
        trackers_by_hash={
            HASH_A: [_healthy(TRACKER_ONE), _healthy(TRACKER_TWO)],
            HASH_B: [_healthy(TRACKER_ONE)],
        },
    )

    aggregates = collect_tracker_status(client, build_torrent_filter()).trackers
    library_total = 1_500

    assert sum(a.total_size_bytes for a in aggregates) == 2_500
    assert sum(a.total_size_bytes for a in aggregates) > library_total
    assert sum(a.exclusive_torrent_count for a in aggregates) == 1


def test_volume_costs_no_call_beyond_the_health_collection() -> None:
    """The measures ride along with the pass `trackers status` already
    made: one listing, one bounded bulk-or-fallback tracker collection.
    """
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="T1", downloaded=10, uploaded=20),
            make_torrent(hash=HASH_B, name="T2", downloaded=30, uploaded=40),
        ],
        trackers_by_hash={
            HASH_A: [_healthy(TRACKER_ONE)],
            HASH_B: [_healthy(TRACKER_ONE)],
        },
    )

    aggregate = collect_tracker_status(client, build_torrent_filter()).trackers[
        0
    ]

    assert aggregate.downloaded_bytes == 40
    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == 2


def test_two_endpoints_of_one_host_count_the_torrent_and_its_bytes_once() -> (
    None
):
    """Private trackers commonly list several announce endpoints for one
    host. They merge into one identity, so the torrent must not be
    counted twice, and neither must its bytes.
    """
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A,
                name="T1",
                size=1_000,
                downloaded=100,
                uploaded=200,
                seeding_time=60,
            )
        ],
        trackers_by_hash={
            HASH_A: [
                _healthy("https://one.example/announce"),
                _healthy("https://one.example/announce2"),
            ]
        },
    )

    aggregates = collect_tracker_status(client, build_torrent_filter()).trackers

    assert len(aggregates) == 1
    aggregate = aggregates[0]
    assert aggregate.identity == "one.example"
    assert aggregate.endpoint_count == 2
    assert aggregate.torrent_count == 1
    assert aggregate.exclusive_torrent_count == 1
    assert aggregate.total_size_bytes == 1_000
    assert aggregate.downloaded_bytes == 100
    assert aggregate.uploaded_bytes == 200
    assert aggregate.seeding_time_total_seconds == 60


# --- `trackers list --sort` -------------------------------------------------


def _report_with_two_trackers() -> tuple:
    """Two identities: `busy.example` (2 torrents, more volume and a
    real ratio) and `quiet.example` (1 torrent, nothing downloaded --
    `aggregate_ratio` is `None`)."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A,
                name="A",
                size=100,
                downloaded=50,
                uploaded=200,
            ),
            make_torrent(
                hash=HASH_B,
                name="B",
                size=900,
                downloaded=50,
                uploaded=100,
            ),
            make_torrent(hash="c" * 40, name="C", size=10, uploaded=5),
        ],
        trackers_by_hash={
            HASH_A: [_healthy("https://busy.example/announce")],
            HASH_B: [_healthy("https://busy.example/announce")],
            "c" * 40: [_healthy("https://quiet.example/announce")],
        },
    )
    return collect_tracker_status(client, build_torrent_filter()).trackers


def test_sorts_by_torrents_most_first_by_default() -> None:
    trackers = sort_tracker_aggregates(
        _report_with_two_trackers(),
        TrackerSortField.TORRENTS,
        SortDirection.DESCENDING,
    )
    assert [t.identity for t in trackers] == ["busy.example", "quiet.example"]


def test_sorts_by_tracker_identity() -> None:
    trackers = sort_tracker_aggregates(
        _report_with_two_trackers(),
        TrackerSortField.TRACKER,
        SortDirection.ASCENDING,
    )
    assert [t.identity for t in trackers] == ["busy.example", "quiet.example"]


def test_sorts_by_size() -> None:
    trackers = sort_tracker_aggregates(
        _report_with_two_trackers(),
        TrackerSortField.SIZE,
        SortDirection.DESCENDING,
    )
    assert [t.identity for t in trackers] == ["busy.example", "quiet.example"]


def test_sorts_by_uploaded() -> None:
    trackers = sort_tracker_aggregates(
        _report_with_two_trackers(),
        TrackerSortField.UPLOADED,
        SortDirection.DESCENDING,
    )
    assert [t.identity for t in trackers] == ["busy.example", "quiet.example"]


def test_missing_ratio_sorts_last_both_directions() -> None:
    """`quiet.example` downloaded nothing, so its `aggregate_ratio` is
    `None` -- it must trail `busy.example`'s real ratio regardless of
    `--desc`, the same fixed-extremity rule torrent sorting follows."""
    for direction in (SortDirection.ASCENDING, SortDirection.DESCENDING):
        trackers = sort_tracker_aggregates(
            _report_with_two_trackers(), TrackerSortField.RATIO, direction
        )
        assert [t.identity for t in trackers] == [
            "busy.example",
            "quiet.example",
        ]


def test_parse_tracker_sort_field_accepts_every_declared_value() -> None:
    for field in TrackerSortField:
        assert parse_tracker_sort_field(field.value) is field


def test_parse_tracker_sort_field_rejects_unknown_and_lists_all_five() -> None:
    with pytest.raises(ValueError) as excinfo:
        parse_tracker_sort_field("host")

    message = cli_message(excinfo.value)
    assert "Unknown --sort value 'host'" in message
    for field in TrackerSortField:
        assert field.value in message


# --- A message that echoes a value of the torrent's tracker URLs ------------

_BARE_KEY = "UNMISTAKABLE-BARE-KEY-0123"
_SLASHED_KEY = "UNMISTAKABLE/SLASHED=KEY"
_SLASHED_URL = (
    "https://tracker.example/announce?key=UNMISTAKABLE%2FSLASHED%3DKEY"
)


def _every_surface(trackers: list[dict[str, object]]) -> tuple[object, ...]:
    """What the core hands to a surface for a torrent with `trackers`."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A, name="T1", state="stalledDL", progress=0.4
            )
        ],
        trackers_by_hash={HASH_A: trackers},
    )
    return (
        explain_torrent(client, HASH_A),
        collect_tracker_status(client, build_torrent_filter()),
        inspect_tracker(client, tracker="tracker.example"),
        get_safe_tracker_details(trackers),
    )


@pytest.mark.parametrize(
    ("url", "key"),
    [
        (f"https://tracker.example/announce/{_BARE_KEY}", _BARE_KEY),
        (f"https://tracker.example/{_BARE_KEY}/announce", _BARE_KEY),
        (f"https://tracker.example/announce?passkey={_BARE_KEY}", _BARE_KEY),
        (f"https://tracker.example/announce?{_BARE_KEY}", _BARE_KEY),
        (f"https://user:{_BARE_KEY}@tracker.example/announce", _BARE_KEY),
        (f"https://{_BARE_KEY}@tracker.example/announce", _BARE_KEY),
        (f"udp://tracker.example/announce#{_BARE_KEY}", _BARE_KEY),
        (_SLASHED_URL, _SLASHED_KEY),
        (_SLASHED_URL, "unmistakable%2fslashed%3dkey"),
    ],
)
def test_a_message_echoing_a_value_of_the_url_is_masked(
    url: str, key: str
) -> None:
    trackers = [{"url": url, "status": 4, "msg": f"unknown key {key}, retry"}]

    seen = repr(_every_surface(trackers))

    assert key not in seen
    assert seen.count("unknown key <secret>, retry") >= 3


def test_a_value_of_one_tracker_url_is_masked_in_another_message() -> None:
    trackers: list[dict[str, object]] = [
        {"url": f"https://off.example/{_BARE_KEY}/announce", "status": 2},
        {
            "url": "https://tracker.example/announce",
            "status": 4,
            "msg": f"unknown key {_BARE_KEY}",
        },
    ]

    assert _BARE_KEY not in repr(_every_surface(trackers))


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        ("https://tracker.example/announce", 1),
        ("https://tracker.example/announce.php?compact=1", 1),
        ("http://[::1/announce", 1),
        ("", 0),
        (None, 0),
    ],
    ids=repr,
)
def test_a_message_keeps_the_words_no_url_hides(url: object, kept: int) -> None:
    trackers = [{"url": url, "status": 4, "msg": "announce.php: compact"}]

    details = get_safe_tracker_details(trackers)

    assert [detail["message"] for detail in details] == (
        ["announce.php: compact"] * kept
    )


# --- What a tracker carries, from the same read ------------------------------


def _mixed_library(*, embeds_trackers: bool = False) -> FakeQbitClient:
    """Three torrents on one tracker: two unregistered, one working."""
    gone = {"url": TRACKER_ONE, "status": 4, "msg": "Unregistered torrent"}
    return FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A, size=100, state="uploading", upspeed=7, dlspeed=1
            ),
            make_torrent(
                hash=HASH_B, size=30, state="stalledUP", upspeed=0, dlspeed=0
            ),
            make_torrent(
                hash=HASH_C, size=4, state="stoppedDL", upspeed=2, dlspeed=5
            ),
        ],
        trackers_by_hash={
            HASH_A: [_healthy(TRACKER_ONE), _healthy(TRACKER_TWO)],
            HASH_B: [gone],
            HASH_C: [gone],
        },
        include_trackers_supported=embeds_trackers,
    )


def test_a_tracker_carries_sizes_states_and_rates() -> None:
    report = collect_tracker_status(_mixed_library(), build_torrent_filter())
    one, two = report.trackers

    assert one.unregistered_count == 2
    assert one.unregistered_size_bytes == 34
    assert one.unregistered_hashes == {HASH_B, HASH_C}
    assert one.torrent_hashes == {HASH_A, HASH_B, HASH_C}
    assert (one.upload_rate_bytes, one.download_rate_bytes) == (9, 6)
    assert one.state_counts["seeding"] == 1
    assert one.state_counts["stalled"] == 1
    assert one.state_counts["stopped"] == 1
    assert sum(one.state_counts.values()) == one.torrent_count
    assert two.unregistered_count == 0
    assert two.unregistered_size_bytes == 0
    assert two.torrent_hashes == {HASH_A}

    payload = tracker_status_report_to_dict(report)["trackers"][0]
    assert payload["unregistered_count"] == 2
    assert payload["unregistered_size_bytes"] == 34
    assert payload["state_counts"] == dict(one.state_counts)
    assert payload["upload_rate_bytes"] == 9
    assert payload["download_rate_bytes"] == 6


def test_both_read_paths_give_the_same_figures() -> None:
    listing = _mixed_library(embeds_trackers=True)
    per_torrent = _mixed_library(embeds_trackers=False)

    embedded = collect_tracker_status(listing, build_torrent_filter())
    asked = collect_tracker_status(per_torrent, build_torrent_filter())

    assert listing.torrents_trackers_calls == 0
    assert per_torrent.torrents_trackers_calls == 3
    assert asked.trackers == embedded.trackers
    assert asked.overall_health is embedded.overall_health
    assert asked.matched_torrents == embedded.matched_torrents


@pytest.mark.parametrize(
    ("endpoints", "answering"),
    [
        ([{"status": 2}], True),
        ([{"status": 3}], None),
        ([{"status": "3"}], None),
        ([{"status": 3, "msg": "Unregistered torrent"}], None),
        ([{"status": 2}, {"status": 3}], True),
        ([{"status": 5}, {"status": 3}], True),
        ([{"status": 4}, {"status": 3}], False),
        ([{"status": 6}, {"status": 3}], False),
        ([{"status": 1}, {"status": 3}], None),
        ([{"status": 4, "msg": "Operation timed out"}], False),
        ([{"status": 6}], False),
        ([{"status": 5, "msg": "Invalid passkey"}], True),
        ([{"status": "5", "msg": "Invalid passkey"}], True),
        ([{"status": 4, "msg": "Unregistered torrent"}], True),
        ([{"status": 4}, {"status": 2}], True),
        ([{"status": 4}, {"status": 1}], False),
        ([{"status": 1}], None),
        ([{"status": 0}], None),
        ([{"status": 99}], None),
        ([{}], None),
    ],
)
def test_a_tracker_says_whether_it_answers(
    endpoints: list[dict[str, object]], answering: bool | None
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A)],
        trackers_by_hash={
            HASH_A: [{"url": TRACKER_ONE, **extra} for extra in endpoints]
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert report.trackers[0].answering is answering
    payload = tracker_status_report_to_dict(report)["trackers"][0]
    assert payload["answering"] is answering
    assert payload["not_answering_since"] is None


def test_one_announce_in_flight_does_not_make_a_silent_tracker_answer() -> None:
    hashes = [f"{index:040x}" for index in range(100)]
    client = FakeQbitClient(
        torrents=[make_torrent(hash=value) for value in hashes],
        trackers_by_hash={
            value: [{"url": TRACKER_ONE, "status": 4 if index else 3}]
            for index, value in enumerate(hashes)
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    assert report.trackers[0].critical_count == 99
    assert report.trackers[0].answering is False
    assert report.trackers[0].health is TrackerHealth.CRITICAL
    assert tracker_status_exit_code(report.overall_health) == 2


@pytest.mark.parametrize(
    "others", [[3], [2], [3, 2], [4, 1]], ids=["in flight", "ok", "both", "new"]
)
def test_a_tracker_with_no_failure_or_an_answer_is_not_critical(
    others: list[int],
) -> None:
    refused = {"status": 4, "msg": "Unregistered torrent"}
    statuses = [refused, *({"status": status} for status in others)]

    assert _health_of(statuses) is TrackerHealth.WARNING


def test_one_failure_among_announces_in_flight_is_not_a_silent_tracker() -> (
    None
):
    failed = {"status": 4, "msg": "Connection timed out"}

    assert _health_of([failed, *[{"status": 3}] * 9]) is TrackerHealth.WARNING
    assert _health_of([failed, {"status": 3}]) is TrackerHealth.CRITICAL


def _health_of(statuses: list[dict[str, Any]]) -> TrackerHealth:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=f"{index:040x}") for index in range(len(statuses))
        ],
        trackers_by_hash={
            f"{index:040x}": [{"url": TRACKER_ONE, **status}]
            for index, status in enumerate(statuses)
        },
    )

    report = collect_tracker_status(client, build_torrent_filter())

    return report.trackers[0].health


# --- A server that embeds no tracker list -----------------------------------


def _four_torrents(status: int = 2, **client_options: object) -> FakeQbitClient:
    hashes = [f"{index:040x}" for index in range(4)]
    return FakeQbitClient(
        torrents=[make_torrent(hash=value, size=10) for value in hashes],
        trackers_by_hash={
            value: [{"url": TRACKER_ONE, "status": status}] for value in hashes
        },
        **client_options,  # type: ignore[arg-type]
    )


def test_a_bounded_read_says_what_it_did_not_read() -> None:
    client = _four_torrents()
    progress: list[tuple[int, int]] = []

    report = collect_tracker_status(
        client,
        build_torrent_filter(),
        on_progress=lambda done, total: progress.append((done, total)),
        max_lookups=3,
    )

    assert client.torrents_trackers_calls == 3
    assert (report.unread_torrents, report.lookup_limit) == (1, 3)
    assert report.matched_torrents == 3
    assert report.trackers[0].torrent_count == 3
    assert report.trackers[0].total_size_bytes == 30
    # Every tracker read is healthy: the report still is not.
    assert report.overall_health is TrackerHealth.WARNING
    assert progress[-1] == (4, 4)
    payload = tracker_status_report_to_dict(report)
    assert (payload["unread_torrents"], payload["lookup_limit"]) == (1, 3)


@pytest.mark.parametrize(
    ("limit", "embeds"), [(4, False), (None, False), (0, True)]
)
def test_a_complete_read_counts_nothing_unread(
    limit: int | None, embeds: bool
) -> None:
    client = _four_torrents(include_trackers_supported=embeds)

    report = collect_tracker_status(
        client, build_torrent_filter(), max_lookups=limit
    )

    assert report.unread_torrents == 0
    assert report.trackers[0].torrent_count == 4
    assert report.overall_health is TrackerHealth.HEALTHY


def test_a_partial_read_keeps_a_critical_verdict() -> None:
    report = collect_tracker_status(
        _four_torrents(status=4), build_torrent_filter(), max_lookups=1
    )

    assert report.overall_health is TrackerHealth.CRITICAL


def test_a_bounded_read_whose_every_lookup_fails_is_unavailable() -> None:
    client = _four_torrents(
        tracker_error_hashes={f"{index:040x}" for index in range(4)}
    )

    report = collect_tracker_status(
        client, build_torrent_filter(), max_lookups=2
    )

    assert (report.collection_errors, report.unread_torrents) == (2, 2)
    assert report.overall_health is TrackerHealth.UNAVAILABLE


def test_an_unread_torrent_passes_no_seeder_bound() -> None:
    client = _four_torrents()
    for torrent in client.torrents:
        torrent["num_complete"] = 1
        torrent["trackers_count"] = 1
    for trackers in client.trackers_by_hash.values():
        trackers[0]["num_seeds"] = 1

    report = collect_tracker_status(
        client,
        build_torrent_filter(swarm_seeds=Range(max=3)),
        max_lookups=3,
    )

    assert report.unread_torrents == 1
    assert report.matched_torrents == 3


# --- An instance that stops answering ---------------------------------------


def _gateway(status: int) -> Exception:
    """A proxy's answer for an instance it did not reach, as raised."""
    error = InternalServerError500Error("from a proxy")
    error.http_status_code = status
    return error


def _refused_login() -> Exception:
    """A refused login as the client raises it, mark included."""
    error = QbitAuthenticationError("refused")
    vars(error)["refused_login"] = True
    return error


def _failed_login() -> Exception:
    """A renewal answered 500, as the client raises it, mark included."""
    error = _gateway(500)
    vars(error)["failed_login"] = True
    return error


@pytest.mark.parametrize(
    ("error", "stops"),
    [
        (APIConnectionError("no answer"), True),
        (_gateway(502), True),
        (_gateway(503), True),
        (_gateway(504), True),
        (_refused_login(), True),
        (_failed_login(), True),
        (_gateway(500), False),
        (NotFound404Error("gone"), False),
        (Forbidden403Error("a session to renew"), False),
    ],
)
def test_a_lookup_no_one_answered_is_the_last_one_asked(
    monkeypatch: pytest.MonkeyPatch, error: Exception, stops: bool
) -> None:
    client = _four_torrents()
    read = client.torrents_trackers
    asked: list[str] = []

    def fail(torrent_hash: str) -> list[dict[str, Any]]:
        asked.append(torrent_hash)
        if len(asked) == 2:
            raise error
        return read(torrent_hash)

    monkeypatch.setattr(client, "torrents_trackers", fail)

    report = collect_tracker_status(
        client, build_torrent_filter(), max_lookups=3
    )

    assert len(asked) == (2 if stops else 3)
    assert report.collection_errors == (2 if stops else 1)
    assert report.unread_torrents == 1
    assert report.trackers[0].torrent_count == (1 if stops else 2)
    assert report.reading_stopped is stops


def test_a_library_caller_is_told_of_the_lookups_never_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`None` alone would read as a tracker nobody announces to."""
    client = _four_torrents()

    def fail(torrent_hash: str) -> list[dict[str, Any]]:
        raise APIConnectionError("no answer")

    monkeypatch.setattr(client, "torrents_trackers", fail)
    told: list[Any] = []

    explanation = explain_tracker(client, "late.example", on_unread=told.append)

    assert explanation is None
    assert [(r.collection_errors, r.reading_stopped) for r in told] == [
        (4, True)
    ]

"""Test tracker management helpers."""

import dataclasses
import importlib
import pkgutil
import time
from typing import Any

import pytest

import qbit_core
from qbit_core.features.trackers import (
    TrackerRemovalChange,
    TrackerRemovalPlan,
    TrackerReplacementChange,
    TrackerReplacementPlan,
    apply_tracker_addition,
    apply_tracker_passkey_replacement,
    apply_tracker_removal,
    apply_tracker_replacement,
    export_tracker_state,
    fill_passkey_template,
    has_tracker,
    inspect_tracker,
    list_tracker_usage,
    make_control_characters_visible,
    normalize_tracker_url,
    plan_tracker_addition,
    plan_tracker_passkey_replacement,
    plan_tracker_removal,
    plan_tracker_replacement,
    sanitize_tracker_text,
)
from qbit_core.shared.inspection import Inspection, select_and_inspect
from qbit_core.shared.selection import SelectionRequest

TrackersByHash = dict[str, list[dict[str, Any]]]


def test_normalize_tracker_url_strips_spaces() -> None:
    assert (
        normalize_tracker_url("  https://tracker.example/announce  ")
        == "https://tracker.example/announce"
    )


def test_normalize_tracker_url_removes_trailing_slash() -> None:
    assert (
        normalize_tracker_url("https://tracker.example/announce/")
        == "https://tracker.example/announce"
    )


def test_normalize_tracker_url_keeps_query_in_exact_mode() -> None:
    tracker_url = "https://tracker.example/announce?sig=a&announce_ts=1"

    assert normalize_tracker_url(tracker_url) == tracker_url


def test_normalize_tracker_url_removes_query_in_without_query_mode() -> None:
    assert (
        normalize_tracker_url(
            "https://tracker.example/announce/?sig=a&announce_ts=1",
            match_mode="without-query",
        )
        == "https://tracker.example/announce"
    )


def test_has_tracker_matches_existing_tracker_with_trailing_slash() -> None:
    trackers = ["https://tracker.example/announce/"]

    assert has_tracker(trackers, "https://tracker.example/announce")


def test_has_tracker_returns_false_when_absent() -> None:
    trackers = ["https://tracker-a.example/announce"]

    assert not has_tracker(trackers, "https://tracker-b.example/announce")


def test_has_tracker_matches_query_variants_without_query() -> None:
    trackers = ["https://tracker.example/announce?sig=a&announce_ts=1"]

    assert not has_tracker(trackers, "https://tracker.example/announce")
    assert has_tracker(
        trackers,
        "https://tracker.example/announce",
        match_mode="without-query",
    )


def test_list_tracker_usage_counts_unique_trackers_per_torrent() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker-a.example/announce/"},
                {"url": " https://tracker-b.example/announce "},
                {"url": "https://tracker-b.example/announce/"},
            ],
            "hash-b": [
                {"url": "https://tracker-a.example/announce"},
            ],
        }
    )

    assert list_tracker_usage(client) == {
        "https://tracker-a.example/announce": 2,
        "https://tracker-b.example/announce": 1,
    }


def test_list_tracker_usage_groups_query_variants_with_without_query() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker.example/announce?sig=a"},
                {"url": "https://tracker.example/announce?sig=b"},
            ],
            "hash-b": [
                {"url": "https://tracker.example/announce?sig=c"},
            ],
        }
    )

    assert list_tracker_usage(client, match_mode="without-query") == {
        "https://tracker.example/announce": 2,
    }


def test_list_tracker_usage_ignores_disabled_trackers() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "** [DHT] **", "status": "0"},
                {"url": "** [PeX] **", "status": "disabled"},
                {"url": "https://tracker.example/announce", "status": "2"},
            ],
        }
    )

    assert list_tracker_usage(client) == {
        "https://tracker.example/announce": 1,
    }


def test_inspect_tracker_lists_matching_torrents() -> None:
    """Two different query-string variants on the same host both match --
    inspection is host[:port]-based, not exact-URL-based -- and the output never
    carries a raw URL, only structural fields.
    """
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {
                    "url": "https://tracker.example/announce?sig=a",
                    "status": 2,
                },
                {"url": "https://other.example/announce", "status": 2},
            ],
            "hash-b": [
                {
                    "url": "https://tracker.example/announce?sig=b",
                    "status": 4,
                },
            ],
        }
    )

    report = inspect_tracker(client, tracker="tracker.example")

    assert report == {
        "tracker": "tracker.example",
        "scanned": 2,
        "matched_tracker": 2,
        "torrents": [
            {
                "hash": "hash-a",
                "name": "hash-a",
                "state": "",
                "size": 0,
                "progress": 0.0,
                "ratio": 0.0,
                "active_tracker_count": 2,
                "matching_endpoints": [
                    {
                        "raw_status": 2,
                        "health": "healthy",
                        "enabled": True,
                        "message": None,
                        "scheme": "https",
                        "path_shape": "/<secret>",
                        "query_keys": ["sig"],
                    },
                ],
            },
            {
                "hash": "hash-b",
                "name": "hash-b",
                "state": "",
                "size": 0,
                "progress": 0.0,
                "ratio": 0.0,
                "active_tracker_count": 1,
                "matching_endpoints": [
                    {
                        "raw_status": 4,
                        "health": "critical",
                        "enabled": True,
                        "message": None,
                        "scheme": "https",
                        "path_shape": "/<secret>",
                        "query_keys": ["sig"],
                    },
                ],
            },
        ],
    }


def test_inspect_tracker_reports_a_disabled_matching_endpoint() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker.example/announce", "status": 0},
            ],
        }
    )

    report = inspect_tracker(client, tracker="tracker.example")

    assert report["matched_tracker"] == 1
    endpoint = report["torrents"][0]["matching_endpoints"][0]
    assert endpoint["enabled"] is False
    assert endpoint["health"] == "disabled"
    # A disabled endpoint is never counted in active_tracker_count either.
    assert report["torrents"][0]["active_tracker_count"] == 0


def test_export_tracker_state_exports_normalized_identities_only() -> None:
    """The DHT pseudo-tracker is excluded entirely (no host to normalize)."""
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker.example/announce?sig=a"},
                {"url": "** [DHT] **", "status": "0"},
            ],
        }
    )

    assert export_tracker_state(client) == {
        "summary": {
            "torrents": 1,
            "unique_trackers": 1,
        },
        "torrents": [
            {
                "hash": "hash-a",
                "name": "hash-a",
                "normalized_trackers": [
                    "tracker.example",
                ],
            },
        ],
    }


def test_plan_tracker_addition_reports_matching_torrents() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [{"url": "https://tracker-a.example/announce"}],
            "hash-b": [{"url": "https://tracker-c.example/announce"}],
        }
    )

    plan = plan_tracker_addition(
        _inspection(client),
        source_tracker="https://tracker-a.example/announce",
        target_tracker="https://tracker-b.example/announce",
    )

    assert plan.scanned == 2
    assert plan.matched_source == 1
    assert plan.already_had_target == ()
    assert len(plan.changes) == 1
    assert plan.changes[0].hash == "hash-a"
    assert plan.changes[0].name == "hash-a"


def test_apply_tracker_addition_adds_target_tracker() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [{"url": "https://tracker-a.example/announce"}],
        }
    )

    plan = plan_tracker_addition(
        _inspection(client),
        source_tracker="https://tracker-a.example/announce",
        target_tracker="https://tracker-b.example/announce",
    )
    apply_tracker_addition(client, plan)

    assert client.added_trackers == [
        ("hash-a", "https://tracker-b.example/announce")
    ]


def test_plan_tracker_addition_reports_already_had_target() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker-a.example/announce"},
                {"url": "https://tracker-b.example/announce"},
            ],
        }
    )

    plan = plan_tracker_addition(
        _inspection(client),
        source_tracker="https://tracker-a.example/announce",
        target_tracker="https://tracker-b.example/announce",
    )

    assert plan.matched_source == 1
    assert plan.changes == ()
    assert len(plan.already_had_target) == 1
    assert plan.already_had_target[0].hash == "hash-a"


# --- --source/--tracker identification: host and '{passkey}' shape ------
#
# `--source` (add-if-present, replace) and `--tracker` (remove) are never
# compared as a literal URL: a bare host is matched by host[:port]
# (`normalize_tracker_host`/`tracker_host_or_none`, the same vocabulary
# `--tracker` filters use elsewhere), and a '{passkey}' placeholder is
# matched by shape, ignoring whatever value currently occupies it. Either
# way, no passkey is ever required to name the tracker being acted on.


def test_plan_tracker_addition_matches_source_by_bare_host() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [{"url": "https://tracker-a.example/announce"}],
            "hash-b": [{"url": "https://tracker-c.example/announce"}],
        }
    )

    plan = plan_tracker_addition(
        _inspection(client),
        source_tracker="tracker-a.example",
        target_tracker="https://tracker-b.example/announce",
    )

    assert plan.matched_source == 1
    assert len(plan.changes) == 1
    assert plan.changes[0].hash == "hash-a"


def test_plan_tracker_addition_matches_source_without_its_passkey() -> None:
    """A `--source` that never carries a secret still matches a torrent
    whose real announce URL embeds one -- the réflexe de contrôle for the
    security fix this behavior exists for."""
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {
                    "url": "https://tracker-a.example/announce/"
                    "UNMISTAKABLE-REAL-PASSKEY"
                }
            ],
        }
    )

    plan = plan_tracker_addition(
        _inspection(client),
        source_tracker="https://tracker-a.example/announce",
        target_tracker="https://tracker-b.example/announce",
    )

    assert plan.matched_source == 1
    assert len(plan.changes) == 1


def test_plan_tracker_addition_matches_source_by_passkey_template() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker-a.example/announce/REAL-PASSKEY"}
            ],
            "hash-b": [{"url": "https://tracker-a.example/other-path/x"}],
        }
    )

    plan = plan_tracker_addition(
        _inspection(client),
        source_tracker="https://tracker-a.example/announce/{passkey}",
        target_tracker="https://tracker-b.example/announce",
    )

    assert plan.matched_source == 1
    assert plan.changes[0].hash == "hash-a"


def test_plan_tracker_addition_refuses_ambiguous_source() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [{"url": "https://tracker-a.example/announce?sig=a"}],
            "hash-b": [{"url": "https://tracker-a.example/announce?sig=b"}],
        }
    )

    with pytest.raises(RuntimeError, match="distinct identities"):
        plan_tracker_addition(
            _inspection(client),
            source_tracker="tracker-a.example",
            target_tracker="https://tracker-b.example/announce",
        )


def test_plan_tracker_addition_source_index_narrows_which_torrents_match() -> (
    None
):
    """Two torrents, each carrying one of two distinct identities under the
    same host: without `source_index` both would be ambiguous together;
    picking one index selects only the torrent carrying that identity."""
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [{"url": "https://tracker-a.example/announce?sig=a"}],
            "hash-b": [{"url": "https://tracker-a.example/announce?sig=b"}],
        }
    )

    plan = plan_tracker_addition(
        _inspection(client),
        source_tracker="tracker-a.example",
        target_tracker="https://tracker-b.example/announce",
        source_index=1,
    )

    assert plan.matched_source == 1
    assert plan.changes[0].hash == "hash-a"


def test_plan_tracker_removal_matches_tracker_without_a_passkey() -> None:
    """The sibling of the add-if-present/replace fix: `remove --tracker`
    never writes anything, so it should never have needed a passkey
    either -- confirmed here the same way."""
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {
                    "url": "https://tracker-a.example/announce/"
                    "UNMISTAKABLE-REAL-PASSKEY"
                }
            ],
        }
    )

    plan = plan_tracker_removal(
        _inspection(client),
        tracker="tracker-a.example",
    )

    assert plan.matched_tracker == 1


def test_plan_tracker_removal_reports_matching_torrents() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [{"url": "https://tracker.example/announce/"}],
            "hash-b": [{"url": "https://other.example/announce"}],
        }
    )

    plan = plan_tracker_removal(
        _inspection(client),
        tracker="https://tracker.example/announce",
    )

    assert plan.scanned == 2
    assert plan.matched_tracker == 1
    assert plan.removed_url_count == 1
    assert client.removed_trackers == []


def test_apply_tracker_removal_matches_query_variants_by_host() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker.example/announce?sig=a"},
                {"url": "https://tracker.example/announce?sig=b"},
            ],
        }
    )

    plan = plan_tracker_removal(
        _inspection(client),
        tracker="https://tracker.example/announce",
    )
    apply_tracker_removal(client, plan)

    assert plan.scanned == 1
    assert plan.matched_tracker == 1
    assert plan.removed_url_count == 2
    assert client.removed_trackers == [
        (
            "hash-a",
            [
                "https://tracker.example/announce?sig=a",
                "https://tracker.example/announce?sig=b",
            ],
        )
    ]


def test_plan_tracker_removal_reports_matching_urls_per_torrent() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [{"url": "https://tracker.example/announce/"}],
        }
    )

    plan = plan_tracker_removal(
        _inspection(client),
        tracker="https://tracker.example/announce",
    )

    assert plan.matched_tracker == 1
    assert len(plan.changes) == 1
    assert plan.changes[0].hash == "hash-a"
    assert plan.changes[0].urls == ("https://tracker.example/announce/",)


def test_apply_tracker_removal_removes_matching_raw_urls() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker.example/announce/"},
                {"url": " https://tracker.example/announce "},
            ],
            "hash-b": [{"url": "https://other.example/announce"}],
        }
    )

    plan = plan_tracker_removal(
        _inspection(client),
        tracker="https://tracker.example/announce",
    )
    apply_tracker_removal(client, plan)

    assert plan.scanned == 2
    assert plan.matched_tracker == 1
    assert plan.removed_url_count == 2
    assert client.removed_trackers == [
        (
            "hash-a",
            [
                "https://tracker.example/announce/",
                " https://tracker.example/announce ",
            ],
        )
    ]


def test_plan_tracker_replacement_reports_matching_torrents() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [{"url": "https://tracker-a.example/announce"}],
            "hash-b": [{"url": "https://tracker-c.example/announce"}],
        }
    )

    plan = plan_tracker_replacement(
        _inspection(client),
        source_tracker="https://tracker-a.example/announce",
        target_tracker="https://tracker-b.example/announce",
    )

    assert plan.scanned == 2
    assert plan.matched_source == 1
    assert plan.replaced_url_count == 1
    assert plan.removed_url_count == 0
    assert client.edited_trackers == []
    assert client.removed_trackers == []


def test_apply_tracker_replacement_replaces_source_url() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [{"url": "https://tracker-a.example/announce/"}],
        }
    )

    plan = plan_tracker_replacement(
        _inspection(client),
        source_tracker="https://tracker-a.example/announce",
        target_tracker="https://tracker-b.example/announce",
    )
    apply_tracker_replacement(client, plan)

    assert plan.matched_source == 1
    assert plan.replaced_url_count == 1
    assert plan.removed_url_count == 0
    assert client.edited_trackers == [
        (
            "hash-a",
            "https://tracker-a.example/announce/",
            "https://tracker-b.example/announce",
        )
    ]


def test_plan_tracker_replacement_removes_source_when_target_exists() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker-a.example/announce"},
                {"url": "https://tracker-b.example/announce"},
            ],
        }
    )

    plan = plan_tracker_replacement(
        _inspection(client),
        source_tracker="https://tracker-a.example/announce",
        target_tracker="https://tracker-b.example/announce",
    )
    apply_tracker_replacement(client, plan)

    assert plan.matched_source == 1
    assert len(plan.changes) == 1
    change = plan.changes[0]
    assert change.already_had_target is True
    assert change.replace_url is None
    assert change.remove_urls == ("https://tracker-a.example/announce",)
    assert client.edited_trackers == []
    assert client.removed_trackers == [
        ("hash-a", ["https://tracker-a.example/announce"])
    ]


def test_plan_tracker_replacement_refuses_ambiguous_source() -> None:
    """Two distinct raw URLs sharing a host -- a stale passkey left beside
    the current one is the real-world shape of this -- is exactly what a
    bare-host `--source` cannot safely pick `[0]` from: refuse instead of
    silently choosing one."""
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker-a.example/announce?sig=a"},
                {"url": "https://tracker-a.example/announce?sig=b"},
            ],
        }
    )

    with pytest.raises(RuntimeError, match="distinct identities"):
        plan_tracker_replacement(
            _inspection(client),
            source_tracker="https://tracker-a.example/announce",
            target_tracker="https://tracker-b.example/announce",
        )


def test_plan_tracker_replacement_refusal_never_shows_a_secret() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker-a.example/announce/OLD-SECRET"},
                {"url": "https://tracker-a.example/announce/NEW-SECRET"},
            ],
        }
    )

    with pytest.raises(RuntimeError) as excinfo:
        plan_tracker_replacement(
            _inspection(client),
            source_tracker="https://tracker-a.example/announce",
            target_tracker="https://tracker-b.example/announce",
        )

    assert "OLD-SECRET" not in str(excinfo.value)
    assert "NEW-SECRET" not in str(excinfo.value)


def test_apply_tracker_replacement_resolves_ambiguity_by_index() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker-a.example/announce?sig=a"},
                {"url": "https://tracker-a.example/announce?sig=b"},
            ],
        }
    )

    plan = plan_tracker_replacement(
        _inspection(client),
        source_tracker="https://tracker-a.example/announce",
        target_tracker="https://tracker-b.example/announce",
        source_index=1,
    )
    apply_tracker_replacement(client, plan)

    assert plan.matched_source == 1
    assert plan.replaced_url_count == 1
    assert plan.removed_url_count == 0
    assert client.edited_trackers == [
        (
            "hash-a",
            "https://tracker-a.example/announce?sig=a",
            "https://tracker-b.example/announce",
        )
    ]
    assert client.removed_trackers == []


def test_plan_tracker_replacement_rejects_out_of_range_source_index() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker-a.example/announce?sig=a"},
                {"url": "https://tracker-a.example/announce?sig=b"},
            ],
        }
    )

    with pytest.raises(RuntimeError, match="out of range"):
        plan_tracker_replacement(
            _inspection(client),
            source_tracker="https://tracker-a.example/announce",
            target_tracker="https://tracker-b.example/announce",
            source_index=3,
        )


def test_replace_tracker_passkey_rejects_template_without_placeholder() -> None:
    client = FakeQbitClient(trackers_by_hash={})

    with pytest.raises(RuntimeError, match="placeholder"):
        plan_tracker_passkey_replacement(
            _inspection(client),
            tracker_template="https://tracker.example/announce",
            new_passkey="new",
        )


# The four passkey tests below each exercise one real URL shape, and the
# host names say which: `-query` carries the passkey as a query parameter,
# `-prefix` puts it before `/announce`, `-suffix` after it, and `-port`
# adds an explicit port. They named four real private trackers until this
# audit; the shapes are the whole point of the tests, the hosts never
# were. `.example` is reserved by RFC 2606 and can never resolve, which
# is the property that matters here -- a real host published in a public
# repository names a tracker somebody is a member of.


def test_plan_passkey_replacement_updates_query_placeholder() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker-query.example/announce?passkey=old"}
            ],
            "hash-b": [{"url": "https://tracker-c.example/announce"}],
        }
    )

    plan = plan_tracker_passkey_replacement(
        _inspection(client),
        tracker_template="https://tracker-query.example/announce?passkey={passkey}",
        new_passkey="UNMISTAKABLE-NEW-PASSKEY-VALUE",
    )
    apply_tracker_passkey_replacement(client, plan)

    assert plan.scanned == 2
    assert plan.matched_source == 1
    assert plan.already_up_to_date == 0
    assert len(plan.changes) == 1
    assert plan.changes[0].stale_url_count == 1
    assert client.edited_trackers == [
        (
            "hash-a",
            "https://tracker-query.example/announce?passkey=old",
            "https://tracker-query.example/announce"
            "?passkey=UNMISTAKABLE-NEW-PASSKEY-VALUE",
        )
    ]


def test_plan_passkey_replacement_preserves_other_query_params() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker.example/announce?a=1&passkey=old&b=2"},
            ],
        }
    )

    plan = plan_tracker_passkey_replacement(
        _inspection(client),
        tracker_template="https://tracker.example/announce?passkey={passkey}",
        new_passkey="UNMISTAKABLE-NEW-PASSKEY-VALUE",
    )
    apply_tracker_passkey_replacement(client, plan)

    assert len(plan.changes) == 1
    assert client.edited_trackers == [
        (
            "hash-a",
            "https://tracker.example/announce?a=1&passkey=old&b=2",
            "https://tracker.example/announce"
            "?a=1&passkey=UNMISTAKABLE-NEW-PASSKEY-VALUE&b=2",
        )
    ]


def test_plan_passkey_replacement_updates_path_before_announce() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker-prefix.example/old-passkey/announce"}
            ],
        }
    )

    plan = plan_tracker_passkey_replacement(
        _inspection(client),
        tracker_template="https://tracker-prefix.example/{passkey}/announce",
        new_passkey="UNMISTAKABLE-NEW-PASSKEY-VALUE",
    )
    apply_tracker_passkey_replacement(client, plan)

    assert len(plan.changes) == 1
    assert client.edited_trackers == [
        (
            "hash-a",
            "https://tracker-prefix.example/old-passkey/announce",
            "https://tracker-prefix.example/"
            "UNMISTAKABLE-NEW-PASSKEY-VALUE/announce",
        )
    ]


def test_plan_passkey_replacement_updates_path_segment_after_announce() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker-suffix.example/announce/old-passkey"}
            ],
        }
    )

    plan = plan_tracker_passkey_replacement(
        _inspection(client),
        tracker_template="https://tracker-suffix.example/announce/{passkey}",
        new_passkey="UNMISTAKABLE-NEW-PASSKEY-VALUE",
    )
    apply_tracker_passkey_replacement(client, plan)

    assert len(plan.changes) == 1
    assert client.edited_trackers == [
        (
            "hash-a",
            "https://tracker-suffix.example/announce/old-passkey",
            "https://tracker-suffix.example/announce/UNMISTAKABLE-NEW-PASSKEY-VALUE",
        )
    ]


def test_plan_passkey_replacement_preserves_dynamic_query_params() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {
                    "url": "http://tracker-port.example:8080/old-passkey"
                    "/announce?announce_sig=abc&announce_ts=1"
                },
            ],
        }
    )

    plan = plan_tracker_passkey_replacement(
        _inspection(client),
        tracker_template="http://tracker-port.example:8080/{passkey}/announce",
        new_passkey="UNMISTAKABLE-NEW-PASSKEY-VALUE",
    )
    apply_tracker_passkey_replacement(client, plan)

    assert len(plan.changes) == 1
    assert client.edited_trackers == [
        (
            "hash-a",
            "http://tracker-port.example:8080/old-passkey/announce"
            "?announce_sig=abc&announce_ts=1",
            "http://tracker-port.example:8080/UNMISTAKABLE-NEW-PASSKEY-VALUE"
            "/announce?announce_sig=abc&announce_ts=1",
        )
    ]


def test_plan_passkey_replacement_never_leaks_secret_in_repr() -> None:
    """`PasskeyReplacementChange.stale_urls` uses `field(repr=False)`
    specifically so an accidental `print(change)` or `logger.debug(plan)`
    cannot leak a passkey; this asserts that guarantee directly with an
    unmistakable secret fixture.
    """
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {"url": "https://tracker-suffix.example/announce/OLD-SECRET"}
            ],
        }
    )

    plan = plan_tracker_passkey_replacement(
        _inspection(client),
        tracker_template="https://tracker-suffix.example/announce/{passkey}",
        new_passkey="UNMISTAKABLE-NEW-PASSKEY-VALUE",
    )

    rendered = repr(plan.changes[0])
    assert "UNMISTAKABLE-NEW-PASSKEY-VALUE" not in rendered
    assert "OLD-SECRET" not in rendered


# Every field a plan or a change shows in its `repr`. A field that holds a
# raw tracker URL, or the content of a .torrent file, stays off this list and
# is declared with `repr=False`; a new field has to be classified here.
FIELDS_SHOWN_IN_REPR = {
    "BackupRestoreCategoryChange": {"hash", "name", "category"},
    "BackupRestorePlan": {
        "matched",
        "unmatched_hashes",
        "categories_to_create",
        "category_changes",
        "tag_changes",
        "tracker_changes",
    },
    "BackupRestoreTagChange": {"hash", "name", "added_tags"},
    "BackupRestoreTrackerChange": {"hash", "name"},
    "BulkTorrentActionPlan": {
        "action",
        "torrent_hash",
        "select_all",
        "filters",
        "scanned",
        "matched",
        "changes",
        "skipped",
        "delete_files",
        "category",
        "tags",
        "category_needs_creation",
        "download_limit",
        "upload_limit",
    },
    "BulkTorrentChange": {"hash", "name"},
    "PasskeyReplacementChange": {"hash", "name", "stale_url_count"},
    "PasskeyReplacementPlan": {
        "scanned",
        "matched",
        "matched_source",
        "already_up_to_date",
        "changes",
    },
    "TorrentAddPlan": {
        "sources",
        "present",
        "category_exists",
        "save_path",
        "save_path_from",
    },
    "TorrentImportCandidate": {"source_name", "info_hash", "display_name"},
    "TorrentImportPlan": {
        "discovered",
        "candidates",
        "ready",
        "existing_hashes",
        "duplicate_hashes",
        "invalid_entries",
    },
    "TrackerAdditionChange": {"hash", "name"},
    "TrackerAdditionPlan": {
        "match",
        "scanned",
        "matched",
        "matched_source",
        "already_had_target",
        "changes",
    },
    "TrackerRemovalChange": {"hash", "name"},
    "TrackerRemovalPlan": {
        "scanned",
        "matched",
        "matched_tracker",
        "changes",
    },
    "TrackerReplacementChange": {"hash", "name", "already_had_target"},
    "TrackerReplacementPlan": {
        "match",
        "scanned",
        "matched",
        "matched_source",
        "changes",
    },
}


def test_plans_and_changes_declare_every_field_shown_in_repr() -> None:
    shown: dict[str, set[str]] = {}
    for module_info in pkgutil.walk_packages(
        qbit_core.__path__, f"{qbit_core.__name__}."
    ):
        module = importlib.import_module(module_info.name)
        for name, value in vars(module).items():
            if (
                name.endswith(("Plan", "Change", "Candidate"))
                and not name.startswith("_")
                and dataclasses.is_dataclass(value)
                and value.__module__ == module.__name__
            ):
                shown[name] = {
                    field.name
                    for field in dataclasses.fields(value)
                    if field.repr
                }

    assert shown == FIELDS_SHOWN_IN_REPR


def test_tracker_plan_repr_omits_the_urls_it_was_built_from() -> None:
    url = "https://tracker.example/announce?passkey=UNMISTAKABLE-PASSKEY"
    removal = TrackerRemovalPlan(
        tracker=url,
        scanned=1,
        matched=1,
        matched_tracker=1,
        changes=(TrackerRemovalChange(hash="a", name="n", urls=(url,)),),
    )
    replacement = TrackerReplacementPlan(
        source_tracker=url,
        target_tracker=url,
        match="exact",
        scanned=1,
        matched=1,
        matched_source=1,
        changes=(
            TrackerReplacementChange(
                hash="a",
                name="n",
                replace_url=url,
                remove_urls=(url,),
                already_had_target=False,
            ),
        ),
    )

    assert "UNMISTAKABLE-PASSKEY" not in repr(removal)
    assert "UNMISTAKABLE-PASSKEY" not in repr(replacement)


def test_plan_passkey_replacement_is_pure_and_does_not_mutate() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [{"url": "https://tracker-suffix.example/announce/old"}],
        }
    )

    plan = plan_tracker_passkey_replacement(
        _inspection(client),
        tracker_template="https://tracker-suffix.example/announce/{passkey}",
        new_passkey="UNMISTAKABLE-NEW-PASSKEY-VALUE",
    )

    assert plan.scanned == 1
    assert plan.matched_source == 1
    assert plan.already_up_to_date == 0
    assert plan.replaced_url_count == 1
    assert client.edited_trackers == []


def test_plan_passkey_replacement_skips_torrents_already_up_to_date() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [
                {
                    "url": "https://tracker-suffix.example/announce/ALREADY-CURRENT"
                }
            ],
        }
    )

    plan = plan_tracker_passkey_replacement(
        _inspection(client),
        tracker_template="https://tracker-suffix.example/announce/{passkey}",
        new_passkey="ALREADY-CURRENT",
    )
    apply_tracker_passkey_replacement(client, plan)

    assert plan.scanned == 1
    assert plan.matched_source == 1
    assert plan.already_up_to_date == 1
    assert plan.changes == ()
    assert client.edited_trackers == []


def test_plan_passkey_replacement_ignores_unmatched_trackers() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [{"url": "https://tracker-b.example/announce/old"}],
        }
    )

    plan = plan_tracker_passkey_replacement(
        _inspection(client),
        tracker_template="https://tracker-suffix.example/announce/{passkey}",
        new_passkey="UNMISTAKABLE-NEW-PASSKEY-VALUE",
    )
    apply_tracker_passkey_replacement(client, plan)

    assert plan.scanned == 1
    assert plan.matched_source == 0
    assert plan.already_up_to_date == 0
    assert plan.changes == ()
    assert client.edited_trackers == []


# --- fill_passkey_template: resolving --target's own '{passkey}' -------


def test_fill_passkey_template_fills_a_query_placeholder() -> None:
    filled = fill_passkey_template(
        "https://tracker.example/announce?passkey={passkey}",
        "UNMISTAKABLE-NEW-PASSKEY-VALUE",
    )

    assert filled == (
        "https://tracker.example/announce?passkey=UNMISTAKABLE-NEW-PASSKEY-VALUE"
    )


def test_fill_passkey_template_preserves_other_query_params() -> None:
    filled = fill_passkey_template(
        "https://tracker.example/announce?a=1&passkey={passkey}&b=2",
        "UNMISTAKABLE-NEW-PASSKEY-VALUE",
    )

    assert filled == (
        "https://tracker.example/announce"
        "?a=1&passkey=UNMISTAKABLE-NEW-PASSKEY-VALUE&b=2"
    )


def test_fill_passkey_template_fills_a_path_segment() -> None:
    filled = fill_passkey_template(
        "https://tracker.example/announce/{passkey}",
        "UNMISTAKABLE-NEW-PASSKEY-VALUE",
    )

    assert filled == (
        "https://tracker.example/announce/UNMISTAKABLE-NEW-PASSKEY-VALUE"
    )


def test_fill_passkey_template_rejects_a_template_without_a_placeholder() -> (
    None
):
    with pytest.raises(RuntimeError, match="placeholder"):
        fill_passkey_template(
            "https://tracker.example/announce", "UNMISTAKABLE-NEW-PASSKEY-VALUE"
        )


def test_fill_passkey_template_rejects_a_duplicated_placeholder() -> None:
    with pytest.raises(RuntimeError, match="exactly one"):
        fill_passkey_template(
            "https://tracker.example/{passkey}/announce/{passkey}",
            "UNMISTAKABLE-NEW-PASSKEY-VALUE",
        )


# --- NO_MATCH vs NO_CHANGES: matched count vs actual changes -----------
#
# `matched` and `len(plan.changes)` are deliberately different signals:
# a plan can match targets with nothing left to change (NO_CHANGES), or
# match nothing at all (NO_MATCH). Callers (qbit_ops/main.py::_run_mutation)
# use `matched == 0` to report NO_MATCH and `not plan.changes` (with
# matched > 0) to report NO_CHANGES -- never APPLIED for either.


def test_plan_tracker_addition_matches_nothing() -> None:
    client = FakeQbitClient(
        trackers_by_hash={"hash-a": [{"url": "https://other.example/announce"}]}
    )

    plan = plan_tracker_addition(
        _inspection(client),
        source_tracker="https://tracker-a.example/announce",
        target_tracker="https://tracker-b.example/announce",
    )

    assert plan.matched_source == 0
    assert plan.changes == ()
    assert plan.already_had_target == ()


def test_plan_tracker_removal_matches_nothing() -> None:
    """`matched_tracker` always equals `len(changes)` for removal (a match
    always implies a removal) so this plan type never reaches NO_CHANGES --
    only NO_MATCH or a real change.
    """
    client = FakeQbitClient(
        trackers_by_hash={"hash-a": [{"url": "https://other.example/announce"}]}
    )

    plan = plan_tracker_removal(
        _inspection(client), tracker="https://tracker-a.example/announce"
    )

    assert plan.matched_tracker == 0
    assert plan.changes == ()


def test_plan_tracker_replacement_matches_nothing() -> None:
    """`matched_source` always equals `len(changes)` for replacement (a match
    always implies at least a removal), so this plan type never reaches
    NO_CHANGES either -- only NO_MATCH or a real change.
    """
    client = FakeQbitClient(
        trackers_by_hash={"hash-a": [{"url": "https://other.example/announce"}]}
    )

    plan = plan_tracker_replacement(
        _inspection(client),
        source_tracker="https://tracker-a.example/announce",
        target_tracker="https://tracker-b.example/announce",
    )

    assert plan.matched_source == 0
    assert plan.changes == ()


def _sanitizing_time(text: str) -> float:
    """Best CPU time of three runs, so a busy machine weighs little."""
    timings = []
    for _ in range(3):
        started = time.process_time()
        sanitize_tracker_text(text)
        timings.append(time.process_time() - started)
    return min(timings)


@pytest.mark.parametrize("letters", ["a", "a1", "%3a"])
def test_sanitizing_eight_times_the_text_costs_eight_times_the_time(
    letters: str,
) -> None:
    """Linear work takes 8 times as long, quadratic work 64 times."""
    short = letters * (8_000 // len(letters))

    ratio = _sanitizing_time(short * 8) / _sanitizing_time(short)

    assert ratio < 32


@pytest.mark.parametrize(
    "code",
    [
        0x061C,
        0x200E,
        0x200F,
        *range(0x202A, 0x202F),
        *range(0x2066, 0x206A),
    ],
)
def test_a_bidirectional_control_is_shown(code: int) -> None:
    text = f"a{chr(code)}b"

    assert make_control_characters_visible(text) == f"a\\u{code:04x}b"
    assert make_control_characters_visible(text, keep_layout=True) == (
        f"a\\u{code:04x}b"
    )


@pytest.mark.parametrize(
    "text",
    [
        "\u05e9\u05dc\u05d5\u05dd \u0645\u0631\u062d\u0628\u0627",
        "\U0001f468\u200d\U0001f469\u200d\U0001f467",
        "soft\u00adhyphen\u200bzero\u200cjoiner\u2060word\ufeff",
    ],
)
def test_text_without_a_bidirectional_control_is_left_alone(text: str) -> None:
    assert make_control_characters_visible(text) == text


def _inspection(client: "FakeQbitClient") -> Inspection:
    """Run the real SELECT + INSPECT stages against a fake client.

    Planning itself needs no client; this only builds the input the
    planner consumes, exercising the same composition the CLI uses.
    """
    return select_and_inspect(client, SelectionRequest())


class FakeQbitClient:
    """Provide the qBittorrent methods needed by tracker tests."""

    def __init__(self, trackers_by_hash: TrackersByHash) -> None:
        """Store fake tracker data by torrent hash."""
        self.trackers_by_hash = trackers_by_hash
        self.removed_trackers: list[tuple[str, list[str]]] = []
        self.edited_trackers: list[tuple[str, str, str]] = []
        self.added_trackers: list[tuple[str, str]] = []

    def torrents_info(
        self,
        torrent_hashes: list[str] | None = None,
        include_trackers: bool | None = None,
    ) -> list[dict[str, str]]:
        """Return fake torrents.

        Never embeds a `"trackers"` field regardless of
        `include_trackers`: this double models a server that does not
        support it, so `select_and_inspect` always falls back to
        `torrents_trackers()` -- exactly what this file's tests expect.
        """
        return [
            {"hash": torrent_hash, "name": torrent_hash}
            for torrent_hash in self.trackers_by_hash
        ]

    def torrents_trackers(self, torrent_hash: str) -> list[dict[str, Any]]:
        """Return fake trackers for a torrent."""
        return self.trackers_by_hash[torrent_hash]

    def torrents_remove_trackers(
        self,
        torrent_hash: str,
        urls: list[str],
    ) -> None:
        """Record fake tracker removals."""
        self.removed_trackers.append((torrent_hash, urls))

    def torrents_add_trackers(
        self,
        torrent_hash: str,
        urls: str,
    ) -> None:
        """Record fake tracker additions."""
        self.added_trackers.append((torrent_hash, urls))

    def torrents_edit_tracker(
        self,
        torrent_hash: str,
        original_url: str,
        new_url: str,
    ) -> None:
        """Record fake tracker replacements."""
        self.edited_trackers.append((torrent_hash, original_url, new_url))

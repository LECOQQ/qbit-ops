"""Test tracker management helpers."""

import dataclasses
import importlib
import pkgutil
import time
import traceback
from itertools import combinations, permutations
from typing import Any, get_args

import pytest
import qbittorrentapi

import qbit_core
from qbit_core.errors import InvalidInputError
from qbit_core.features.trackers import (
    PasskeyReplacementPlan,
    TrackerMatchMode,
    TrackerRemovalChange,
    TrackerRemovalPlan,
    TrackerReplacementChange,
    TrackerReplacementPlan,
    apply_tracker_addition,
    apply_tracker_passkey_replacement,
    apply_tracker_removal,
    apply_tracker_replacement,
    check_passkey_pair,
    check_passkey_template,
    export_tracker_state,
    fill_passkey_template,
    has_tracker,
    inspect_tracker,
    list_tracker_usage,
    make_control_characters_visible,
    normalize_tracker_url,
    plan_passkey_rotation,
    plan_tracker_addition,
    plan_tracker_passkey_replacement,
    plan_tracker_removal,
    plan_tracker_replacement,
    redact_tracker_identity,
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


# One address per place a key can sit, then those that hold none.
HELD_ADDRESSES = (
    "https://t.example/announce?passkey=old",
    "https://t.example/old/announce",
    "https://t.example/announce/old",
    "https://t.example/announce/",
    "https://t.example/announce",
    "https://t.example:8443/announce?passkey=old",
)


def _targets_for(address: str) -> set[str]:
    """What an operator may put in place of `address`, near it or not."""
    bare = address.partition("?")[0]
    return {
        address.replace("old", "new"),
        address.rstrip("/"),
        f"{address}/",
        bare,
        f"{bare}?passkey=new",
        "https://new.example/announce",
    } - {address}


@pytest.mark.parametrize("match_mode", get_args(TrackerMatchMode))
@pytest.mark.parametrize(
    ("source", "source_index"),
    [
        (source, source_index)
        for source in (
            "t.example",
            "t.example:8443",
            "https://t.example/announce",
            "https://t.example/{passkey}/announce",
            "https://t.example/announce/{passkey}",
            "https://t.example/announce?passkey={passkey}",
        )
        for source_index in (None, 1, 2)
    ],
)
def test_replacement_always_leaves_the_target_in_place_of_the_source(
    source: str, source_index: int | None, match_mode: TrackerMatchMode
) -> None:
    libraries = [
        *({"a": [one]} for one in HELD_ADDRESSES),
        *({"a": list(pair)} for pair in permutations(HELD_ADDRESSES, 2)),
        *(
            {"a": [one], "b": [other]}
            for one, other in combinations(HELD_ADDRESSES, 2)
        ),
    ]
    written = 0

    for library in libraries:
        for target in set().union(*map(_targets_for, HELD_ADDRESSES)):
            client = _AppliesChanges(
                {
                    key: [{"url": u} for u in urls]
                    for key, urls in library.items()
                }
            )
            try:
                plan = plan_tracker_replacement(
                    _inspection(client),
                    source_tracker=source,
                    target_tracker=target,
                    match_mode=match_mode,
                    source_index=source_index,
                )
            except RuntimeError:
                continue  # refused: nothing is written
            apply_tracker_replacement(client, plan)
            for change in plan.changes:
                left = [e["url"] for e in client.trackers_by_hash[change.hash]]
                gone = {change.replace_url, *change.remove_urls} - {None}
                assert has_tracker(left, target, match_mode), (library, target)
                assert not gone & set(left), (library, target)
                written += 1

    assert written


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


# (template, address), the key written `old` and the rest as no library
# would write it back.
ADDRESSES_WRITTEN_THEIR_OWN_WAY = [
    (
        "https://t.example/announce?passkey={passkey}",
        "https://t.example/announce?name=a%20b&v2&passkey=old&x=",
    ),
    (
        "https://t.example/announce?passkey={passkey}",
        "https://t.example/announce/?passkey=old&note=old#",
    ),
    (
        "https://t.example/announce/{passkey}",
        "HTTPS://t.example/announce/old?name=a%20b&v2",
    ),
    ("https://t.example/{passkey}/announce", "https://t.example/old/announce?"),
    ("https://t.example/{passkey}/old", "https://t.example/old/old#"),
]


@pytest.mark.parametrize(
    ("template", "address"), ADDRESSES_WRITTEN_THEIR_OWN_WAY
)
def test_passkey_replacement_changes_nothing_but_the_key(
    template: str, address: str
) -> None:
    client = _AppliesChanges(trackers_by_hash={"hash-a": [{"url": address}]})

    apply_tracker_passkey_replacement(client, _passkey_plan(client, template))

    changed = address.replace("old", NEW_KEY, 1)
    assert client.trackers_by_hash["hash-a"] == [{"url": changed}]
    again = _passkey_plan(client, template)
    assert (again.already_up_to_date, again.changes) == (1, ())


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
        "rules_status",
        "rule_changes",
        "identical_rules",
        "differing_rules",
        "kept_categories",
    },
    "BackupRestoreRuleChange": {"name"},
    "BackupRestoreTagChange": {"hash", "name", "added_tags"},
    "BackupRestoreTrackerChange": {"hash", "name"},
    "BulkTorrentActionPlan": {
        "action",
        "torrent_hash",
        "select_all",
        "from_list",
        "filters",
        "scanned",
        "matched",
        "changes",
        "skipped",
        "delete_files",
        "delete_shared_files",
        "files",
        "moves",
        "category",
        "tags",
        "category_needs_creation",
        "download_limit",
        "upload_limit",
        "wasted_unreported",
        "links_counted",
        "left_out_by_links",
    },
    "BulkTorrentChange": {"hash", "name"},
    "PasskeyReplacementChange": {"hash", "name", "stale_url_count"},
    "PasskeyReplacementPlan": {
        "scanned",
        "matched",
        "matched_source",
        "already_up_to_date",
        "changes",
        "forms",
        "not_covered",
        "written_otherwise",
    },
    "TorrentAddPlan": {
        "sources",
        "present",
        "category_exists",
        "save_path",
        "save_path_from",
    },
    "TorrentImportCandidate": {
        "source_name",
        "info_hash",
        "identities",
        "display_name",
        "size",
    },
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
    "TrackerReplacementChange": {
        "hash",
        "name",
        "already_had_target",
        "loses_key",
    },
    "TrackerReplacementPlan": {
        "match",
        "scanned",
        "matched",
        "matched_source",
        "changes",
    },
    "UndoPlan": {"changes", "left", "gone", "already", "scanned"},
    "ValueChange": {"kind", "before", "after", "tier"},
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


def test_fill_passkey_template_leaves_the_rest_as_written() -> None:
    template = "https://t.example/announce?name=a%20b&v2&passkey={passkey}#"

    assert fill_passkey_template(template, NEW_KEY) == template.replace(
        "{passkey}", NEW_KEY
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
    """Best CPU time of a call in three runs, so a busy machine weighs little.

    A run repeats the call for a tenth of a second: the CPU clock of Windows
    moves in steps of 16 ms.
    """
    timings = []
    for _ in range(3):
        calls = 0
        started = time.process_time()
        while (elapsed := time.process_time() - started) < 0.1:
            sanitize_tracker_text(text)
            calls += 1
        timings.append(elapsed / calls)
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


OLD_KEY = "UNMISTAKABLE-OLD-PASSKEY"
NEW_KEY = "UNMISTAKABLE-NEW-PASSKEY"

# One entry per shape a key can take in an announce URL; `{k}` is the key.
_KEY_SHAPES = {
    "path-after-announce": "https://t.example/announce/{k}",
    "path-before-announce": "https://t.example/{k}/announce",
    "named-parameter": "https://t.example/announce?passkey={k}",
    "http": "http://t.example/announce/{k}",
    "second-host": "https://t2.example/announce/{k}",
    "second-port": "http://t.example:2053/announce/{k}",
    "number-per-torrent": "https://t.example/{k}/1/announce",
    "host-in-capitals": "https://T.EXAMPLE/announce/{k}",
    "trailing-slash": "https://t.example/announce/{k}/",
    "bare-parameter": "https://t.example/announce?{k}",
    "subdomain": "https://{k}.t.example/announce",
    "prefixed-segment": "https://t.example/u-{k}/announce",
    "userinfo": "https://{k}@t.example/announce",
    "other-bytes-kept": (
        "HTTPS://T.Example:443/a%2fb/{k}/?z=%7E1&passkey={k}&a=+%20#frag"
    ),
    "encoded-separators": "https://t.example/go?u=%2Fannounce%2F{k}%26x",
    "two-keys-in-one-url": "https://t.example/{k}/announce?authkey={k}",
    "key-also-inside-the-host": "https://x{k}x.example/announce/{k}",
}


@pytest.mark.parametrize("shape", _KEY_SHAPES.values(), ids=_KEY_SHAPES)
def test_passkey_rotation_replaces_the_key_and_no_other_byte(
    shape: str,
) -> None:
    url = shape.replace("/{k}", f"/{OLD_KEY}").replace("{k}", OLD_KEY)
    expected = url
    for before, after in (
        (f"/{OLD_KEY}", f"/{NEW_KEY}"),
        (f"={OLD_KEY}", f"={NEW_KEY}"),
        (f"?{OLD_KEY}", f"?{NEW_KEY}"),
        (f"//{OLD_KEY}", f"//{NEW_KEY}"),
        (f"u-{OLD_KEY}", f"u-{NEW_KEY}"),
        (f"%2F{OLD_KEY}", f"%2F{NEW_KEY}"),
    ):
        expected = expected.replace(before, after)
    client = FakeQbitClient(trackers_by_hash={"hash-a": [{"url": url}]})

    plan = plan_passkey_rotation(_inspection(client), OLD_KEY, NEW_KEY)
    apply_tracker_passkey_replacement(client, plan)

    assert client.edited_trackers == [("hash-a", url, expected)]


@pytest.mark.parametrize(
    "url",
    [
        "https://t.example/announce",
        f"https://x{OLD_KEY}.example/announce",
        f"https://t.example/announce/{OLD_KEY}9",
        f"https://t.example/announce/{OLD_KEY.lower()}",
        f"https://t.example/announce/%41{OLD_KEY}",
        f"https://t.example/announce/{OLD_KEY}%41",
        f"https://t.example/announce/%{OLD_KEY}",
        "https://other.example/announce/UNMISTAKABLE-OTHER-PASSKEY",
        f"https://t.example/announce/{OLD_KEY}_x",
        f"https://t.example/announce/x_{OLD_KEY}",
        f"https://t.example/announce/{OLD_KEY}~x",
        f"https://t.example/announce/{OLD_KEY}%5Fx",
    ],
    ids=[
        "no-key",
        "piece-of-a-host-label",
        "piece-of-a-longer-word",
        "other-case",
        "after-an-encoded-letter",
        "before-an-encoded-letter",
        "inside-an-escape",
        "another-tracker",
        "before-an-underscore",
        "after-an-underscore",
        "before-a-tilde",
        "before-an-encoded-underscore",
    ],
)
def test_passkey_rotation_leaves_a_url_that_does_not_hold_the_key(
    url: str,
) -> None:
    client = FakeQbitClient(trackers_by_hash={"hash-a": [{"url": url}]})

    plan = plan_passkey_rotation(_inspection(client), OLD_KEY, NEW_KEY)
    apply_tracker_passkey_replacement(client, plan)

    assert client.edited_trackers == []
    assert plan.matched_source == 0


def test_passkey_rotation_counts_each_torrent_once_per_masked_form() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [{"url": f"https://t.example/{OLD_KEY}/1/announce"}],
            "hash-b": [{"url": f"https://t.example/{OLD_KEY}/2/announce"}],
            "hash-c": [
                {"url": f"http://t.example:2053/announce/{OLD_KEY}"},
                {"url": "https://other.example/announce/keep-this-one"},
            ],
            "hash-d": [{"url": f"https://t.example/announce/{NEW_KEY}"}],
        }
    )

    plan = plan_passkey_rotation(_inspection(client), OLD_KEY, NEW_KEY)

    assert [(form.form, form.torrent_count) for form in plan.forms] == [
        ("https://t.example/<key>/<n>/announce", 2),
        ("http://t.example:2053/announce/<key>", 1),
    ]
    assert plan.matched_source == 4
    assert plan.already_up_to_date == 1
    assert len(plan.changes) == 3


def test_passkey_forms_and_repr_show_no_key_and_no_other_secret() -> None:
    url = (
        f"https://bob:hunter2pw@x{OLD_KEY.lower()}x.example/"
        f"SECRET-SEGMENT-ONE/{OLD_KEY}?auth=SECRET-VALUE-TWO"
        f"&SECRET-BARE-THREE&{NEW_KEY}=1&k=pre{OLD_KEY.lower()}#SECRET-FOUR"
    )
    client = FakeQbitClient(trackers_by_hash={"hash-a": [{"url": url}]})

    plan = plan_passkey_rotation(_inspection(client), OLD_KEY, NEW_KEY)

    shown = f"{plan!r} {plan.forms!r}"
    for secret in (OLD_KEY, NEW_KEY, "hunter2pw", "SECRET-"):
        assert secret.lower() not in shown.lower()
    assert len(plan.forms) == 1
    assert "<key>" in plan.forms[0].form


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("", NEW_KEY),
        (OLD_KEY, ""),
        (OLD_KEY, OLD_KEY),
        ("announce", NEW_KEY),
        ("abcdefghi", NEW_KEY),
        (OLD_KEY, "abcdefghi"),
        (f"{OLD_KEY} x", NEW_KEY),
        (f"{OLD_KEY}\t", NEW_KEY),
        (f"{OLD_KEY}\x1b", NEW_KEY),
        (f"{OLD_KEY}/x", NEW_KEY),
        (OLD_KEY, f"{NEW_KEY}?x"),
        (OLD_KEY, f"{NEW_KEY}&x"),
        (OLD_KEY, f"{NEW_KEY}.x"),
        (OLD_KEY, f"{NEW_KEY}%2F"),
        (OLD_KEY, f"{NEW_KEY}é"),
        # A second run would replace inside the new key.
        (OLD_KEY, f"{OLD_KEY}-v2"),
    ],
)
def test_passkey_rotation_refuses_keys_it_cannot_replace_safely(
    old: str, new: str
) -> None:
    client = FakeQbitClient(trackers_by_hash={})

    with pytest.raises(InvalidInputError) as refused:
        plan_passkey_rotation(_inspection(client), old, new)

    for key in (old, new):
        assert not key or key not in str(refused.value)


def test_passkey_rotation_accepts_a_key_of_the_shortest_length() -> None:
    check_passkey_pair("abcdefghij", "klmnopqrst")


def test_passkey_template_leaves_a_url_without_a_key_as_it_is() -> None:
    client = FakeQbitClient(
        trackers_by_hash={
            "hash-a": [{"url": "https://t.example/announce?passkey=old"}],
            "hash-b": [{"url": "https://t.example/announce"}],
            "hash-c": [{"url": "https://t.example/announce?passkey="}],
            "hash-d": [{"url": "https://t.example/announce?passkey"}],
        }
    )

    plan = plan_tracker_passkey_replacement(
        _inspection(client),
        tracker_template="https://t.example/announce?passkey={passkey}",
        new_passkey=NEW_KEY,
    )

    assert [change.hash for change in plan.changes] == ["hash-a"]
    assert plan.not_covered == 3


@pytest.mark.parametrize(
    "template",
    [
        "https://t.example/announce/{passkey}",
        "https://t.example/announce?passkey={passkey}",
    ],
    ids=["path", "query"],
)
def test_passkey_template_counts_same_host_torrents_it_does_not_cover(
    template: str,
) -> None:
    covered = template.replace("{passkey}", "old")
    client = FakeQbitClient(
        trackers_by_hash={
            "covered": [{"url": covered}],
            "other-scheme-and-port": [{"url": "http://t.example:2053/x/old"}],
            "host-in-capitals": [{"url": "https://T.Example/x/old"}],
            "covered-and-not": [
                {"url": covered},
                {"url": "https://t.example/x/old"},
            ],
            "other-host": [{"url": "https://other.example/x/old"}],
        }
    )

    plan = plan_tracker_passkey_replacement(
        _inspection(client), template, NEW_KEY
    )

    assert plan.not_covered == 3
    assert len(plan.changes) == 2


@pytest.mark.parametrize(
    "template",
    [
        "https://t.example/announce",
        "https://t.example/announce/{passkey}/{passkey}",
        "https://{passkey}.t.example/announce",
        "https://t.example/u-{passkey}/announce",
        "https://t.example/announce?{passkey}",
        "t.example/announce/{passkey}",
        "https:///announce/{passkey}",
        "https://[t.example/announce/{passkey}",
        "https://t.example:port/announce/{passkey}",
        "https://t.example:99999/announce/{passkey}",
    ],
)
def test_passkey_template_check_refuses_as_invalid_input(
    template: str,
) -> None:
    with pytest.raises(InvalidInputError) as refused:
        check_passkey_template(template)

    assert "t.example" not in str(refused.value)


def test_passkey_apply_failure_says_how_far_it_got_and_names_no_key() -> None:
    class _FailsOnSecond(FakeQbitClient):
        def torrents_edit_tracker(
            self, torrent_hash: str, original_url: str, new_url: str
        ) -> None:
            if torrent_hash == "hash-b":
                raise RuntimeError(
                    f"rejected {new_url} (was {OLD_KEY.lower()}, {NEW_KEY})"
                )
            super().torrents_edit_tracker(torrent_hash, original_url, new_url)

    client = _FailsOnSecond(
        trackers_by_hash={
            name: [{"url": f"https://t.example/announce/{OLD_KEY}"}]
            for name in ("hash-a", "hash-b", "hash-c")
        }
    )
    plan = plan_passkey_rotation(_inspection(client), OLD_KEY, NEW_KEY)

    with pytest.raises(RuntimeError) as failed:
        apply_tracker_passkey_replacement(client, plan)

    shown = "".join(traceback.format_exception(failed.value))
    assert "1 of 3" in str(failed.value)
    for key in (OLD_KEY, NEW_KEY):
        assert key.lower() not in shown.lower()


def _announce(*keys: str) -> list[dict[str, str]]:
    return [{"url": f"https://t.example/announce/{key}"} for key in keys]


def _urls(client: "FakeQbitClient") -> dict[str, list[str]]:
    return {
        name: [entry["url"] for entry in entries]
        for name, entries in client.trackers_by_hash.items()
    }


_PATH_TEMPLATE = "https://t.example/announce/{passkey}"
OTHER_KEY = "UNMISTAKABLE-OTHER-PASSKEY"


@pytest.mark.parametrize(
    ("held", "template"),
    [
        # The new URL is already on the torrent, after or before the old one.
        ([OLD_KEY, NEW_KEY], None),
        ([NEW_KEY, OLD_KEY], None),
        ([OLD_KEY, NEW_KEY], _PATH_TEMPLATE),
        # Two old keys of one template lead to the same new URL.
        ([OLD_KEY, OTHER_KEY], _PATH_TEMPLATE),
        ([OLD_KEY, OTHER_KEY, NEW_KEY], _PATH_TEMPLATE),
    ],
)
def test_passkey_change_removes_an_old_url_it_cannot_edit(
    held: list[str], template: str | None
) -> None:
    client = _AppliesChanges(
        trackers_by_hash={
            "hash-a": _announce(OLD_KEY),
            "hash-b": _announce(*held),
            "hash-c": _announce(OLD_KEY),
        }
    )
    plan = _passkey_plan(client, template)

    stale = [key for key in held if key != NEW_KEY]
    edits = 0 if NEW_KEY in held else 1
    assert plan.replaced_url_count == 2 + edits
    assert plan.removed_url_count == len(stale) - edits
    apply_tracker_passkey_replacement(client, plan)

    assert _urls(client) == {
        name: [f"https://t.example/announce/{NEW_KEY}"]
        for name in ("hash-a", "hash-b", "hash-c")
    }
    assert _passkey_plan(client, template).changes == ()


def test_passkey_change_stopped_between_edit_and_removal_finishes_again() -> (
    None
):
    class _RemovalFailsOnce(_AppliesChanges):
        failed = False

        def torrents_remove_trackers(
            self, torrent_hash: str, urls: list[str]
        ) -> None:
            if not self.failed:
                self.failed = True
                raise RuntimeError("gone")
            super().torrents_remove_trackers(torrent_hash, urls)

    client = _RemovalFailsOnce(
        trackers_by_hash={"hash-a": _announce(OLD_KEY, OTHER_KEY)}
    )
    with pytest.raises(RuntimeError, match="0 of 1"):
        apply_tracker_passkey_replacement(
            client, _passkey_plan(client, _PATH_TEMPLATE)
        )

    apply_tracker_passkey_replacement(
        client, _passkey_plan(client, _PATH_TEMPLATE)
    )

    assert _urls(client) == {
        "hash-a": [f"https://t.example/announce/{NEW_KEY}"]
    }


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        (
            "https://t.example/{old}?{other}==",
            "https://t.example/<key>?<secret>",
        ),
        (
            "https://t.example/{old}?{other}=1",
            "https://t.example/<key>?<secret>=<n>",
        ),
        (
            "https://t.example/{old}?authkey=1&torrent_pass={other}",
            "https://t.example/<key>?authkey=<n>&torrent_pass=<secret>",
        ),
        (
            "https://t.example/{old}?abcdefghijklmnopq=1",
            "https://t.example/<key>?<secret>=<n>",
        ),
        (
            "https://user:{other}/x@t.example/{old}",
            "https://<secret>/<secret>/<key>",
        ),
        ("https://%4F{rest}.t.example/{old}", "https://<secret>/<key>"),
        ("https://{other};t.example/{old}", "https://<secret>/<key>"),
        ("https://{other}\\t.example/{old}", "https://<secret>/<key>"),
        ("https://[2001:db8::1]:80/{old}", "https://[2001:db8::1]:80/<key>"),
        (
            "t.example/{other}?u=https://a.example/{old}",
            "t.example/<secret>?u=<secret><key>",
        ),
        ("{other}!://t.example/{old}", "<secret>//<secret>/<key>"),
    ],
    ids=[
        "padded-bare-parameter",
        "secret-as-a-name",
        "word-names",
        "long-name",
        "slash-in-a-password",
        "encoded-host",
        "semicolon-in-the-host",
        "backslash-in-the-host",
        "ipv6-host",
        "no-scheme-with-a-marker-later",
        "malformed-scheme",
    ],
)
def test_passkey_form_masks_what_may_be_a_second_secret(
    url: str, shown: str
) -> None:
    other = "UNMISTAKABLE-OTHER-PASSKEY"
    url = url.format(old=OLD_KEY, other=other, rest=OLD_KEY[1:])
    client = FakeQbitClient(trackers_by_hash={"hash-a": [{"url": url}]})

    plan = plan_passkey_rotation(_inspection(client), OLD_KEY, NEW_KEY)

    (form,) = plan.forms
    assert form.form == shown


@pytest.mark.parametrize(
    "url",
    [
        "https://{key}.t.example/announce",
        "https://t.example/{key}/announce",
    ],
    ids=["host", "path"],
)
def test_passkey_form_hides_an_old_key_holding_the_new_one(url: str) -> None:
    old_key = "UNMISTAKABLE-INNERPASSKEY-REMAINDER"
    client = FakeQbitClient(
        trackers_by_hash={"hash-a": [{"url": url.format(key=old_key)}]}
    )

    plan = plan_passkey_rotation(_inspection(client), old_key, "INNERPASSKEY")

    (form,) = plan.forms
    assert "REMAINDER" not in form.form.upper()


@pytest.mark.parametrize(
    ("template", "url"),
    [
        (None, "https://t.example/announce/{key}"),
        (_PATH_TEMPLATE, "https://t.example/announce/{key}"),
        (
            "https://t.example/announce?passkey={passkey}",
            "https://t.example/announce?passkey={key}",
        ),
    ],
    ids=["rotation", "path-template", "query-template"],
)
def test_passkey_apply_failure_keeps_no_trace_of_the_library_error(
    template: str | None, url: str
) -> None:
    class _QuotesTheOldKey(FakeQbitClient):
        def torrents_edit_tracker(
            self, torrent_hash: str, original_url: str, new_url: str
        ) -> None:
            if torrent_hash == "hash-b":
                raise RuntimeError(f"rejected {OLD_KEY}")
            super().torrents_edit_tracker(torrent_hash, original_url, new_url)

    client = _QuotesTheOldKey(
        trackers_by_hash={
            name: [{"url": url.format(key=OLD_KEY)}]
            for name in ("hash-a", "hash-b")
        }
    )
    plan = _passkey_plan(client, template)
    # A torrent name that quotes the old key must not show it either.
    plan = dataclasses.replace(
        plan,
        changes=tuple(
            dataclasses.replace(change, name=f"{change.name} {OLD_KEY}")
            for change in plan.changes
        ),
    )

    with pytest.raises(RuntimeError) as failed:
        apply_tracker_passkey_replacement(client, plan)

    assert failed.value.__context__ is None
    assert failed.value.__cause__ is None
    assert "1 of 2" in str(failed.value)
    assert OLD_KEY not in "".join(traceback.format_exception(failed.value))


@pytest.mark.parametrize(
    "new_key", ["a_b_c_d_e_f", f"{OLD_KEY}_v2", f"v2~{OLD_KEY}"]
)
def test_passkey_rotation_twice_changes_nothing(new_key: str) -> None:
    client = _AppliesChanges(trackers_by_hash={"hash-a": _announce(OLD_KEY)})

    apply_tracker_passkey_replacement(
        client, plan_passkey_rotation(_inspection(client), OLD_KEY, new_key)
    )

    again = plan_passkey_rotation(_inspection(client), OLD_KEY, new_key)
    assert again.changes == ()
    assert again.already_up_to_date == 1


def test_passkey_change_refused_with_409_says_what_to_do() -> None:
    class _Conflicts(FakeQbitClient):
        def torrents_edit_tracker(
            self, torrent_hash: str, original_url: str, new_url: str
        ) -> None:
            raise qbittorrentapi.Conflict409Error(f"{new_url} already there")

    client = _Conflicts(trackers_by_hash={"hash-a": _announce(OLD_KEY)})
    plan = plan_passkey_rotation(_inspection(client), OLD_KEY, NEW_KEY)

    with pytest.raises(RuntimeError) as failed:
        apply_tracker_passkey_replacement(client, plan)

    message = str(failed.value)
    assert "409" in message
    assert "remove the old URL" in message
    assert "Once the cause is fixed" not in message
    assert NEW_KEY not in message


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("https://[2001:db8::1]:8443/announce", "https://[2001:db8::1]:8443"),
        ("udp://[2001:db8::1]/announce", "udp://[2001:db8::1]"),
        ("[2001:db8::1]:80", "[2001:db8::1]:80"),
    ],
)
def test_redact_tracker_identity_keeps_the_brackets_of_an_ipv6_address(
    url: str, shown: str
) -> None:
    assert redact_tracker_identity(url) == shown


def _passkey_plan(
    client: "FakeQbitClient", template: str | None
) -> PasskeyReplacementPlan:
    """Plan a rotation from `OLD_KEY`, or a template change to `NEW_KEY`."""
    inspection = _inspection(client)
    if template is None:
        return plan_passkey_rotation(inspection, OLD_KEY, NEW_KEY)
    return plan_tracker_passkey_replacement(inspection, template, NEW_KEY)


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
        """Record fake tracker replacements.

        Like qBittorrent, refuses a new URL the torrent already has.
        """
        urls = [entry["url"] for entry in self.trackers_by_hash[torrent_hash]]
        if new_url in urls:
            raise qbittorrentapi.Conflict409Error()
        self.edited_trackers.append((torrent_hash, original_url, new_url))


class _AppliesChanges(FakeQbitClient):
    """A tracker double whose edits and removals change what it holds."""

    def torrents_edit_tracker(
        self,
        torrent_hash: str,
        original_url: str,
        new_url: str,
    ) -> None:
        super().torrents_edit_tracker(torrent_hash, original_url, new_url)
        self.trackers_by_hash[torrent_hash] = [
            {"url": new_url} if entry["url"] == original_url else entry
            for entry in self.trackers_by_hash[torrent_hash]
        ]

    def torrents_remove_trackers(
        self,
        torrent_hash: str,
        urls: list[str],
    ) -> None:
        super().torrents_remove_trackers(torrent_hash, urls)
        self.trackers_by_hash[torrent_hash] = [
            entry
            for entry in self.trackers_by_hash[torrent_hash]
            if entry["url"] not in urls
        ]

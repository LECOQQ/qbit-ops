"""Test the `explain` domain model: torrent and tracker explanations."""

from typing import Any

import pytest

from qbit_core.features.explain import (
    ExplanationFinding,
    ExplanationSeverity,
    NextAction,
    NextStep,
    build_torrent_explanation,
    evidence_to_dict,
    explain_torrent,
    explain_tracker,
    explanation_exit_code,
    explanation_report_to_dict,
    finding_to_dict,
)
from qbit_core.features.status import (
    Health,
    collect_status_snapshot,
    status_exit_code,
)
from qbit_core.features.torrents import get_safe_tracker_details
from qbit_core.shared.selection import AmbiguousTorrentHashError
from qbit_ops.command_lines import cli_command
from tests.support import FakeQbitClient, make_torrent

HASH_A = "a" * 40
HASH_B = "b" * 40
SECRET_PASSKEY = "SUPER_SECRET_PASSKEY_918273"
PASSKEY_URL = f"https://tracker.example/announce/{SECRET_PASSKEY}"


def _commands(finding: ExplanationFinding) -> tuple[str, ...]:
    """The finding's next steps as the command lines the CLI prints."""
    return tuple(filter(None, map(cli_command, finding.next_steps)))


# --- Torrent explanation: severity/exit code mapping -------------------------


def test_explanation_exit_code_mapping() -> None:
    assert explanation_exit_code(ExplanationSeverity.INFO) == 0
    assert explanation_exit_code(ExplanationSeverity.WARNING) == 1
    assert explanation_exit_code(ExplanationSeverity.UNKNOWN) == 1
    assert explanation_exit_code(ExplanationSeverity.CRITICAL) == 2


# --- Torrent explanation: state rules -----------------------------------------


def test_stalled_upload_explanation() -> None:
    """A `stalledUP` torrent that did receive data from the network (a
    genuine, actionable stall) keeps `WARNING`."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A,
                name="T1",
                state="stalledUP",
                progress=1.0,
                upspeed=0,
                downloaded=500_000_000,
            )
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}]
        },
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    assert len(report.findings) == 1
    finding = report.findings[0]
    assert finding.code == "TORRENT_STALLED_UP"
    assert finding.severity is ExplanationSeverity.WARNING
    assert report.overall_severity is ExplanationSeverity.WARNING
    assert explanation_exit_code(report.overall_severity) == 1
    assert "reannounce" in " ".join(_commands(finding))
    assert not any(
        evidence.code == "downloaded" for evidence in finding.evidence
    )
    assert not any(
        "network" in limitation.lower() or "failure" in limitation.lower()
        for limitation in finding.limitations
    )


def test_stalled_upload_without_network_load_is_info() -> None:
    """`downloaded == 0` and `progress == 1` on a `stalledUP` torrent is
    an arithmetic contradiction: it was completed from local data, needs
    no action, and must be reported as `INFO`, not `WARNING`."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A,
                name="T1",
                state="stalledUP",
                progress=1.0,
                upspeed=0,
                downloaded=0,
            )
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}]
        },
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TORRENT_STALLED_UP"
    assert finding.severity is ExplanationSeverity.INFO
    assert report.overall_severity is ExplanationSeverity.INFO
    assert explanation_exit_code(report.overall_severity) == 0
    downloaded_evidence = [
        item for item in finding.evidence if item.code == "downloaded"
    ]
    assert len(downloaded_evidence) == 1
    assert downloaded_evidence[0].value == 0
    assert any(item.code == "tracker_health" for item in finding.evidence)
    assert "network" in finding.explanation.lower()
    assert any(
        "reset" in limitation.lower() for limitation in finding.limitations
    )


def test_stalled_upload_with_downloaded_bytes_stays_a_warning() -> None:
    """AC2: same torrent, `downloaded > 0` -- unchanged `WARNING`, no
    `downloaded` evidence, no reset limitation."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A,
                name="T1",
                state="stalledUP",
                progress=1.0,
                upspeed=0,
                downloaded=1,
            )
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}]
        },
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TORRENT_STALLED_UP"
    assert finding.severity is ExplanationSeverity.WARNING
    assert not any(item.code == "downloaded" for item in finding.evidence)
    assert not any(
        "reset" in limitation.lower() for limitation in finding.limitations
    )


@pytest.mark.parametrize("raw", [{}, {"downloaded": None}, {"downloaded": -1}])
def test_an_unknown_downloaded_count_is_not_read_as_zero(
    raw: dict[str, int | None],
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A,
                name="T1",
                state="stalledUP",
                progress=1.0,
                upspeed=0,
                **raw,
            )
        ],
        trackers_by_hash={HASH_A: []},
    )

    report = explain_torrent(client, HASH_A)
    status = collect_status_snapshot(client)

    assert report is not None
    finding = report.findings[0]
    assert finding.severity is ExplanationSeverity.WARNING
    assert not any(item.code == "downloaded" for item in finding.evidence)
    # The library-wide verdict agrees with the per-torrent one.
    assert [alert.code for alert in status.alerts] == ["torrents_stalled"]


def test_stopped_up_with_the_same_arithmetic_is_unaffected() -> None:
    """AC7: `stoppedUP` satisfying the same arithmetic is out of scope --
    it keeps `TORRENT_STOPPED`, untouched by the `stalledUP` rule."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A,
                name="T1",
                state="stoppedUP",
                progress=1.0,
                downloaded=0,
            )
        ],
        trackers_by_hash={HASH_A: []},
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TORRENT_STOPPED"
    assert finding.severity is ExplanationSeverity.INFO
    assert not any(item.code == "downloaded" for item in finding.evidence)


def test_stalled_download_with_healthy_trackers() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A,
                name="T1",
                state="stalledDL",
                progress=0.5,
                dlspeed=0,
            )
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}]
        },
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TORRENT_STALLED_DL"
    values = {item.code: item.value for item in finding.evidence}
    assert values["tracker_health"] == "healthy"
    assert finding.next_steps == (
        NextStep(NextAction.REANNOUNCE_TORRENT, HASH_A),
    )


def test_stalled_download_with_failing_trackers() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A, name="T1", state="stalledDL", progress=0.5
            )
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 4}]
        },
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TORRENT_STALLED_DL"
    values = {item.code: item.value for item in finding.evidence}
    assert values["tracker_health"] == "critical"
    assert values["tracker"] == "tracker.example"
    assert "tracker.example" in finding.explanation
    assert any(
        "trackers status --tracker tracker.example" in command
        for command in _commands(finding)
    )


def test_stalled_download_with_failing_pseudo_tracker_suggests_nothing() -> (
    None
):
    """A DHT/PeX/LSD pseudo-tracker never appears in a suggested `trackers
    status --tracker` command, since that command cannot look it up
    (`trackers status` excludes pseudo-trackers entirely).
    """
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1", state="stalledDL")],
        trackers_by_hash={HASH_A: [{"url": "** [DHT] **", "status": 4}]},
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    finding = report.findings[0]
    for command in _commands(finding):
        assert "trackers status --tracker" not in command


def test_error_state_explanation() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1", state="error")],
        trackers_by_hash={
            HASH_A: [
                {
                    "url": "https://tracker.example/announce",
                    "status": 4,
                    "msg": "unregistered torrent",
                }
            ]
        },
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TORRENT_ERROR_STATE"
    assert finding.severity is ExplanationSeverity.CRITICAL
    assert report.overall_severity is ExplanationSeverity.CRITICAL
    assert explanation_exit_code(report.overall_severity) == 2
    messages = [item.value for item in finding.evidence]
    assert "unregistered torrent" in messages


def test_checking_state_explanation() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1", state="checkingDL")],
        trackers_by_hash={HASH_A: []},
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TORRENT_CHECKING"
    assert finding.severity is ExplanationSeverity.INFO
    assert explanation_exit_code(report.overall_severity) == 0


def test_healthy_seeding_explanation() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1", state="uploading")],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}]
        },
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TORRENT_HEALTHY_SEEDING"
    assert finding.severity is ExplanationSeverity.INFO
    assert finding.limitations == ()


def test_healthy_downloading_explanation() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1", state="downloading")],
        trackers_by_hash={HASH_A: []},
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TORRENT_HEALTHY_DOWNLOADING"
    assert finding.severity is ExplanationSeverity.INFO


def test_stopped_torrent_is_not_reported_as_healthy_seeding() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1", state="stoppedUP")],
        trackers_by_hash={HASH_A: []},
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TORRENT_STOPPED"
    assert finding.severity is ExplanationSeverity.INFO


def test_unknown_torrent_state_explanation() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="T1", state="totallyNewState")
        ],
        trackers_by_hash={HASH_A: []},
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TORRENT_UNKNOWN_STATE"
    assert finding.severity is ExplanationSeverity.UNKNOWN
    assert explanation_exit_code(report.overall_severity) == 1
    assert "qbit-ops doctor" in _commands(finding)


def test_torrent_download_and_upload_rates_reach_evidence() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A,
                name="T1",
                state="downloading",
                dlspeed=6789,
                upspeed=12345,
            )
        ],
        trackers_by_hash={HASH_A: []},
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    evidence_by_code = {
        item.code: item.value for item in report.findings[0].evidence
    }
    assert evidence_by_code["download_rate"] == 6789
    assert evidence_by_code["upload_rate"] == 12345


def test_torrent_not_found_returns_none() -> None:
    client = FakeQbitClient(torrents=[make_torrent(hash=HASH_A, name="T1")])

    assert explain_torrent(client, "deadbeef") is None


def test_ambiguous_hash_propagates() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="abc123def456", name="T1"),
            make_torrent(hash="abc987fed654", name="T2"),
        ]
    )

    with pytest.raises(AmbiguousTorrentHashError):
        explain_torrent(client, "abc")


def test_tracker_collection_failure_is_a_limitation_not_a_crash() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1", state="stalledDL")],
        tracker_error_hashes={HASH_A},
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    finding = report.findings[0]
    assert any(
        "could not be collected" in limitation
        for limitation in finding.limitations
    )


# --- Torrent explanation: API-call budget -------------------------------------


def test_torrent_explanation_uses_at_most_one_tracker_lookup() -> None:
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

    explain_torrent(client, HASH_A)

    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == 1
    assert client.calls[-1] == ("torrents_trackers", (HASH_A,), {})


# --- Pure builder: build_torrent_explanation ----------------------------------
#
# `explain_torrent` (client-calling, ambiguity-aware) is now a thin wrapper
# around `build_torrent_explanation` (pure, zero-API) -- the TUI's `e`
# binding calls the builder directly with already-fetched data (see
# `qbit_ops.tui.state.TuiController.build_explanation`), so both interfaces must
# produce identical findings for identical evidence, with no second,
# TUI-only rule catalogue.


_MIB = 1024 * 1024


@pytest.mark.parametrize(
    ("wasted", "size", "named"),
    [
        (64 * _MIB, 6400 * _MIB, True),
        (64 * _MIB - 1, 100 * _MIB, False),
        (64 * _MIB, 6400 * _MIB + 1, False),
        (None, 100 * _MIB, False),
        (-1, 100 * _MIB, False),
    ],
    ids=["at-both", "below-floor", "below-share", "unlisted", "negative"],
)
def test_wasted_data_is_named_from_a_floor_and_a_share_of_the_size(
    wasted: int | None, size: int, named: bool
) -> None:
    torrent = make_torrent(
        hash=HASH_A, state="uploading", size=size, total_wasted=wasted
    )
    client = FakeQbitClient(torrents=[torrent])

    report = explain_torrent(client, HASH_A)
    plain = explain_torrent(
        FakeQbitClient(torrents=[{**torrent, "total_wasted": None}]), HASH_A
    )

    assert report is not None and plain is not None
    codes = [finding.code for finding in report.findings]
    expected = [finding.code for finding in plain.findings]
    assert codes == expected + ["TORRENT_WASTED_DATA"] * named
    assert report.summary == plain.summary
    assert report.overall_severity == plain.overall_severity
    if named:
        signal = report.findings[-1]
        assert signal.severity is ExplanationSeverity.INFO
        assert evidence_to_dict(signal.evidence[0])["value"] == wasted


def test_pure_builder_matches_explain_torrent_for_the_same_torrent() -> None:
    torrent = make_torrent(hash=HASH_A, name="T1", state="stalledDL")
    raw_trackers = [{"url": "https://tracker.example/announce", "status": 2}]
    client = FakeQbitClient(
        torrents=[torrent], trackers_by_hash={HASH_A: raw_trackers}
    )

    via_client = explain_torrent(client, HASH_A)
    via_builder = build_torrent_explanation(
        torrent,
        get_safe_tracker_details(raw_trackers),
        generated_at=via_client.generated_at if via_client else None,
        connection_status=client.connection_status,
    )

    assert via_client is not None
    assert via_client.target_identity == via_builder.target_identity
    assert via_client.summary == via_builder.summary
    assert via_client.overall_severity == via_builder.overall_severity
    assert via_client.findings == via_builder.findings


def test_pure_builder_performs_zero_api_calls() -> None:
    """`build_torrent_explanation` never touches a client at all -- it
    does not even accept one."""
    import inspect

    signature = inspect.signature(build_torrent_explanation)
    assert "client" not in signature.parameters


def test_pure_builder_treats_none_tracker_details_as_collection_failure() -> (
    None
):
    torrent = make_torrent(hash=HASH_A, name="T1", state="stalledDL")

    report = build_torrent_explanation(torrent, None)

    finding = report.findings[0]
    assert any(
        "could not be collected" in limitation
        for limitation in finding.limitations
    )


def test_pure_builder_treats_empty_list_as_no_endpoints_reported() -> None:
    torrent = make_torrent(hash=HASH_A, name="T1", state="stalledDL")

    report = build_torrent_explanation(torrent, [])

    finding = report.findings[0]
    assert any(
        "No tracker endpoints were reported" in limitation
        for limitation in finding.limitations
    )


def test_pure_builder_uses_the_supplied_generated_at() -> None:
    from datetime import UTC, datetime

    torrent = make_torrent(hash=HASH_A, name="T1")
    fixed = datetime(2026, 1, 1, tzinfo=UTC)

    report = build_torrent_explanation(torrent, [], generated_at=fixed)

    assert report.generated_at == fixed


def test_explain_torrent_output_unchanged_after_extraction() -> None:
    """Regression: extracting the pure builder must not change
    `explain_torrent`'s own output for an existing, already-covered
    scenario (healthy seeding, no trackers)."""
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1", state="uploading")],
        trackers_by_hash={HASH_A: []},
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    assert report.findings[0].code == "TORRENT_HEALTHY_SEEDING"
    assert report.overall_severity == ExplanationSeverity.INFO


# --- Tracker explanation ------------------------------------------------------


def test_critical_tracker_explanation() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="T1"),
            make_torrent(hash=HASH_B, name="T2"),
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 4}],
            HASH_B: [{"url": "https://tracker.example/announce", "status": 4}],
        },
    )

    report = explain_tracker(client, "tracker.example")

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TRACKER_ALL_ENDPOINTS_FAILING"
    assert finding.severity is ExplanationSeverity.CRITICAL
    evidence_by_code = {item.code: item.value for item in finding.evidence}
    assert evidence_by_code["enabled_endpoints"] == 2
    assert evidence_by_code["critical_endpoints"] == 2
    assert evidence_by_code["healthy_endpoints"] == 0
    assert explanation_exit_code(report.overall_severity) == 2


def test_mixed_tracker_warning() -> None:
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

    report = explain_tracker(client, "tracker.example")

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TRACKER_MIXED_ENDPOINT_HEALTH"
    assert finding.severity is ExplanationSeverity.WARNING
    assert explanation_exit_code(report.overall_severity) == 1


def test_disabled_only_tracker_explanation() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 0}]
        },
    )

    report = explain_tracker(client, "tracker.example")

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TRACKER_DISABLED_ONLY"
    assert finding.severity is ExplanationSeverity.INFO
    assert explanation_exit_code(report.overall_severity) == 0


def test_unknown_tracker_states_explanation() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [
                {"url": "https://tracker.example/announce", "status": "weird"}
            ]
        },
    )

    report = explain_tracker(client, "tracker.example")

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TRACKER_UNKNOWN_STATES"
    assert finding.severity is ExplanationSeverity.UNKNOWN
    assert explanation_exit_code(report.overall_severity) == 1


def test_healthy_tracker_explanation() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}]
        },
    )

    report = explain_tracker(client, "tracker.example")

    assert report is not None
    finding = report.findings[0]
    assert finding.code == "TRACKER_HEALTHY"
    assert finding.severity is ExplanationSeverity.INFO


def test_partial_tracker_collection_failure_adds_a_secondary_finding() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="T1"),
            make_torrent(hash=HASH_B, name="T2"),
        ],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}],
        },
        tracker_error_hashes={HASH_B},
    )

    report = explain_tracker(client, "tracker.example")

    assert report is not None
    codes = [finding.code for finding in report.findings]
    assert "TRACKER_HEALTHY" in codes
    assert "TRACKER_PARTIAL_COLLECTION" in codes
    partial = next(
        f for f in report.findings if f.code == "TRACKER_PARTIAL_COLLECTION"
    )
    assert partial.severity is ExplanationSeverity.WARNING
    assert report.overall_severity is ExplanationSeverity.WARNING
    assert any(
        "may be incomplete" in limitation for limitation in partial.limitations
    )


def test_tracker_with_no_observations_returns_none() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [{"url": "https://other.example/announce", "status": 2}]
        },
    )

    assert explain_tracker(client, "tracker.example") is None


def test_tracker_explanation_reuses_tracker_status_collection() -> None:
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

    explain_tracker(client, "tracker.example")

    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == 2


def test_tracker_explanation_accepts_a_full_url() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}]
        },
    )

    report = explain_tracker(client, "https://tracker.example/announce/PASSKEY")

    assert report is not None
    assert report.target_identity == "tracker.example"


# --- Safe next-command generation ---------------------------------------------


def test_next_commands_never_include_mutation_flags() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1", state="stalledDL")],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 4}]
        },
    )

    report = explain_torrent(client, HASH_A)

    assert report is not None
    for finding in report.findings:
        for command in _commands(finding):
            assert "--no-dry-run" not in command
            assert "--yes" not in command


def test_next_commands_use_resolved_full_hash() -> None:
    client = FakeQbitClient(torrents=[make_torrent(hash=HASH_A, name="T1")])

    report = explain_torrent(client, HASH_A[:8])

    assert report is not None
    assert any(HASH_A in command for command in _commands(report.findings[0]))


# --- Secret sanitization ------------------------------------------------------


def test_torrent_explanation_never_leaks_a_secret() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1", state="error")],
        trackers_by_hash={
            HASH_A: [
                {
                    "url": PASSKEY_URL,
                    "status": 4,
                    "msg": f"failed to reach {PASSKEY_URL}",
                }
            ]
        },
    )

    report = explain_torrent(client, HASH_A)
    assert report is not None
    payload = str(explanation_report_to_dict(report))
    assert SECRET_PASSKEY not in payload
    assert PASSKEY_URL not in payload


def test_tracker_explanation_never_leaks_a_secret() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [
                {
                    "url": PASSKEY_URL,
                    "status": 4,
                    "msg": f"failed to reach {PASSKEY_URL}",
                }
            ]
        },
    )

    report = explain_tracker(client, "tracker.example")
    assert report is not None
    payload = str(explanation_report_to_dict(report))
    assert SECRET_PASSKEY not in payload
    assert PASSKEY_URL not in payload


# --- Serialization ------------------------------------------------------------


def test_evidence_and_finding_serialize_to_plain_dicts() -> None:
    import json

    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="T1")],
        trackers_by_hash={
            HASH_A: [{"url": "https://tracker.example/announce", "status": 2}]
        },
    )
    report = explain_torrent(client, HASH_A)
    assert report is not None

    payload = explanation_report_to_dict(report)
    json.dumps(payload)  # must not raise
    assert payload["findings"][0] == finding_to_dict(report.findings[0])
    assert payload["findings"][0]["evidence"][0] == evidence_to_dict(
        report.findings[0].evidence[0]
    )


# --- Catalogue size -----------------------------------------------------------


def test_torrent_finding_catalogue_still_has_eight_codes() -> None:
    """AC5: giving `TORRENT_STALLED_UP` a conditional `INFO` severity must
    not grow the catalogue -- one code per state-group rule, still
    eight."""
    scenarios = [
        {"state": "error"},
        {"state": "checkingDL"},
        # `downloaded == 0`: exercises the conditional `INFO` branch --
        # the one this feature added -- not just the unchanged `WARNING`
        # path already covered by `downloaded > 0` elsewhere.
        {"state": "stalledUP", "progress": 1.0, "downloaded": 0},
        {"state": "stalledDL", "progress": 0.5},
        {"state": "stoppedUP"},
        {"state": "uploading"},
        {"state": "downloading"},
        {"state": "somethingNew"},
    ]

    codes = {
        build_torrent_explanation(
            make_torrent(hash=HASH_A, name="T1", **overrides), []
        )
        .findings[0]
        .code
        for overrides in scenarios
    }

    assert codes == {
        "TORRENT_ERROR_STATE",
        "TORRENT_CHECKING",
        "TORRENT_STALLED_UP",
        "TORRENT_STALLED_DL",
        "TORRENT_STOPPED",
        "TORRENT_HEALTHY_SEEDING",
        "TORRENT_HEALTHY_DOWNLOADING",
        "TORRENT_UNKNOWN_STATE",
    }
    assert len(codes) == 8


# --- Cross-surface parity: `status` vs `explain` (AC6) ------------------------
#
# The most important acceptance criterion: `status` and `explain torrent`
# must never disagree about the same torrent. Both read
# `is_stalled_up_without_network_load` -- this pins the agreement down
# directly rather than trusting each surface's own tests not to drift
# apart.


def test_status_and_explain_agree_on_a_locally_completed_stall() -> None:
    torrent = make_torrent(
        hash=HASH_A, name="T1", state="stalledUP", progress=1.0, downloaded=0
    )
    client = FakeQbitClient(torrents=[torrent], trackers_by_hash={HASH_A: []})

    status_snapshot = collect_status_snapshot(client)
    explain_report = explain_torrent(client, HASH_A)

    assert explain_report is not None
    assert status_snapshot.health == Health.HEALTHY
    assert explain_report.overall_severity == ExplanationSeverity.INFO
    assert status_exit_code(status_snapshot.health) == 0
    assert explanation_exit_code(explain_report.overall_severity) == 0


def test_status_and_explain_agree_on_an_unexplained_stall() -> None:
    torrent = make_torrent(
        hash=HASH_A, name="T1", state="stalledUP", progress=1.0, downloaded=1
    )
    client = FakeQbitClient(torrents=[torrent], trackers_by_hash={HASH_A: []})

    status_snapshot = collect_status_snapshot(client)
    explain_report = explain_torrent(client, HASH_A)

    assert explain_report is not None
    assert status_snapshot.health == Health.WARNING
    assert explain_report.overall_severity == ExplanationSeverity.WARNING
    assert status_exit_code(status_snapshot.health) == 1
    assert explanation_exit_code(explain_report.overall_severity) == 1


# --- One rule per situation of a stuck torrent -------------------------------

_WORKING = {"url": "https://tracker.example/announce", "status": 2}
_REANNOUNCE = f"qbit-ops torrents reannounce --hash {HASH_A} --dry-run"
_START = f"qbit-ops torrents start --hash {HASH_A} --dry-run"


def _failing(msg: str = "", host: str = "tracker.example") -> dict[str, object]:
    return {"url": f"https://{host}/announce", "status": 4, "msg": msg}


def _client(
    trackers: list[dict[str, object]] | None = None,
    *,
    preferences: dict[str, object] | None = None,
    connection_status: str = "connected",
    **torrent: object,
) -> FakeQbitClient:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="movie.mkv", **torrent)],
        trackers_by_hash={HASH_A: trackers or []},
        connection_status=connection_status,
    )
    if preferences is not None:
        client.preferences = preferences
    return client


def _finding(client: FakeQbitClient) -> ExplanationFinding:
    report = explain_torrent(client, HASH_A)
    assert report is not None
    return report.findings[0]


def _values(finding: ExplanationFinding) -> dict[str, object]:
    return {item.code: item.value for item in finding.evidence}


def _reads(client: FakeQbitClient) -> list[str]:
    return [
        name
        for name, _, _ in client.calls
        if name in ("app_preferences", "transfer_info")
    ]


def test_missing_files_name_the_folder_they_are_gone_from() -> None:
    finding = _finding(
        _client(state="missingFiles", save_path="/downloads/movies")
    )

    assert finding.code == "TORRENT_ERROR_STATE"
    assert "movie.mkv" in finding.explanation
    assert "/downloads/movies" in finding.explanation
    assert _values(finding)["save_path"] == "/downloads/movies"
    assert _commands(finding) == (_START,)


def test_missing_files_without_a_known_folder_invent_none() -> None:
    finding = _finding(_client(state="missingFiles", save_path=None))

    assert "save_path" not in _values(finding)
    assert "None" not in finding.explanation


@pytest.mark.parametrize(
    ("state", "progress"), [("stalledDL", 0.42), ("stalledUP", 1.0)]
)
def test_a_stall_with_every_tracker_failing_quotes_the_answer(
    state: str, progress: float
) -> None:
    finding = _finding(
        _client(
            [_failing("Host not found (authoritative)")],
            state=state,
            progress=progress,
            downloaded=1,
            availability=0.4,
            connection_status="firewalled",
        )
    )

    values = _values(finding)
    assert "Host not found (authoritative)" in finding.explanation
    assert values["tracker_message"] == "Host not found (authoritative)"
    # The first proved cause wins.
    assert "availability" not in values
    assert _commands(finding) == (
        "qbit-ops trackers status --tracker tracker.example",
    )


def test_a_failing_tracker_is_quoted_before_a_disabled_one() -> None:
    disabled = {
        "url": "https://off.example/announce",
        "status": 0,
        "msg": "switched off",
    }

    finding = _finding(
        _client([disabled, _failing()], state="stalledDL", progress=0.4)
    )

    assert _values(finding)["tracker"] == "tracker.example"
    assert "switched off" not in finding.explanation


def test_every_failing_tracker_is_counted() -> None:
    finding = _finding(
        _client(
            [_failing("down"), _failing("down", "other.example")],
            state="stalledDL",
            progress=0.4,
        )
    )

    assert "all 2 " in finding.explanation


@pytest.mark.parametrize(
    ("seen_complete", "shown"), [(1_700_000_000, "2023-11-14"), (-1, "never")]
)
def test_a_stall_no_peer_can_complete_says_when_it_was_last_whole(
    seen_complete: int, shown: str
) -> None:
    finding = _finding(
        _client(
            [_WORKING],
            state="stalledDL",
            progress=0.42,
            availability=0.42,
            num_seeds=0,
            num_complete=0,
            seen_complete=seen_complete,
        )
    )

    values = _values(finding)
    assert values["availability"] == 0.42
    assert values["seen_complete"] == shown
    assert "whole file" in finding.explanation
    assert _commands(finding) == (_REANNOUNCE,)


def test_an_almost_whole_availability_is_not_rounded_up() -> None:
    finding = _finding(
        _client(
            [_WORKING],
            state="stalledDL",
            progress=0.4,
            availability=0.99999,
            num_seeds=0,
            num_complete=0,
        )
    )

    assert _values(finding)["availability"] == 0.999


@pytest.mark.parametrize(
    "torrent",
    [
        {"state": "stalledDL", "num_seeds": 0, "num_complete": 0},
        {"state": "stalledDL", "availability": None},
        {"state": "stalledDL", "availability": -1},
        {"state": "stalledDL", "availability": "0.4"},
        {"state": "stalledDL", "availability": 1.0},
        {"state": "stalledDL", "availability": 0.4, "num_seeds": 1},
        {"state": "stalledDL", "availability": 0.4, "num_complete": 3},
        {"state": "stalledUP", "availability": 0.4, "downloaded": 1},
    ],
    ids=repr,
)
def test_an_unproved_stall_says_the_cause_is_not_known(
    torrent: dict[str, Any],
) -> None:
    # No seed anywhere unless the case says otherwise, so each case fails
    # the availability rule on its own field alone.
    fields = {"num_seeds": 0, "num_complete": 0, **torrent}
    finding = _finding(_client([_WORKING], progress=0.4, **fields))

    assert "cause is not known" in finding.explanation
    assert "availability" not in _values(finding)
    assert "seen_complete" not in _values(finding)
    assert _commands(finding) == (_REANNOUNCE,)


def test_a_firewalled_connection_is_a_possible_cause_of_a_stall() -> None:
    client = _client(
        [_WORKING],
        state="stalledDL",
        progress=0.4,
        connection_status="firewalled",
    )

    finding = _finding(client)

    assert _values(finding)["connection_status"] == "firewalled"
    assert "possible cause" in finding.explanation
    assert _reads(client) == ["transfer_info"]


def test_a_closed_port_stays_a_limitation_of_a_proved_cause() -> None:
    finding = _finding(
        _client(
            [_WORKING],
            state="stalledDL",
            progress=0.4,
            availability=0.4,
            num_seeds=0,
            num_complete=0,
            connection_status="firewalled",
        )
    )

    assert "availability" in _values(finding)
    assert any("firewalled" in line for line in finding.limitations)


@pytest.mark.parametrize("status", ["connected", "disconnected", ""])
def test_an_open_or_unknown_connection_blames_no_port(status: str) -> None:
    finding = _finding(
        _client(
            [_WORKING],
            state="stalledDL",
            progress=0.4,
            connection_status=status,
        )
    )

    assert "possible cause" not in finding.explanation
    assert not finding.limitations


def test_an_unreadable_connection_status_leaves_the_explanation() -> None:
    class NoTransferInfo(FakeQbitClient):
        def transfer_info(self) -> dict[str, object]:
            raise RuntimeError("unreachable")

    client = NoTransferInfo(
        torrents=[make_torrent(hash=HASH_A, state="stalledDL", progress=0.4)],
        trackers_by_hash={HASH_A: []},
    )

    assert "connection_status" not in _values(_finding(client))


_DISABLED = {"url": "https://off.example/announce", "status": 0}
_BESIDE_A_FAILING_ONE = pytest.mark.parametrize(
    "others", [[], [_DISABLED]], ids=["one", "one_and_a_disabled_one"]
)


@_BESIDE_A_FAILING_ONE
def test_every_tracker_failing_beats_completed_from_disk(
    others: list[dict[str, object]],
) -> None:
    endpoints = [_failing("Connection timed out"), *others]

    finding = _finding(
        _client(endpoints, state="stalledUP", progress=1.0, downloaded=0)
    )

    assert finding.code == "TORRENT_STALLED_UP"
    assert finding.severity is ExplanationSeverity.WARNING
    assert "Connection timed out" in finding.explanation
    assert "needs no peer" not in finding.explanation
    assert _commands(finding) == (
        "qbit-ops trackers status --tracker tracker.example",
    )


@_BESIDE_A_FAILING_ONE
def test_every_tracker_refusing_beats_completed_from_disk(
    others: list[dict[str, object]],
) -> None:
    endpoints = [_failing("Unregistered torrent"), *others]

    finding = _finding(
        _client(endpoints, state="stalledUP", progress=1.0, downloaded=0)
    )

    assert finding.code == "TORRENT_UNREGISTERED"
    assert finding.severity is ExplanationSeverity.WARNING
    assert "Unregistered torrent" in finding.explanation
    assert "needs no peer" not in finding.explanation
    assert _commands(finding) == (
        f"qbit-ops torrents delete --hash {HASH_A} --dry-run",
    )


@pytest.mark.parametrize(
    "endpoints",
    [
        [],
        [{"url": "https://tracker.example/announce", "status": 1}],
        [_failing("down"), {**_WORKING, "url": "https://other.example/a"}],
    ],
    ids=["no_tracker", "not_contacted", "one_healthy"],
)
def test_completed_from_disk_needs_no_peer_without_a_proved_failure(
    endpoints: list[dict[str, object]],
) -> None:
    finding = _finding(
        _client(endpoints, state="stalledUP", progress=1.0, downloaded=0)
    )

    assert finding.severity is ExplanationSeverity.INFO
    assert "needs no peer" in finding.explanation


def test_completed_from_disk_says_its_trackers_could_not_be_read() -> None:
    client = _client(state="stalledUP", progress=1.0, downloaded=0)
    client.tracker_error_hashes = {HASH_A}

    finding = _finding(client)

    assert "needs no peer" in finding.explanation
    assert any("could not be collected" in item for item in finding.limitations)


_CONTACTING = {"url": "https://tracker.example/announce", "status": 1}
_NO_SEED = {"num_seeds": 0, "num_complete": 0}


@pytest.mark.parametrize(
    ("trackers", "connection_status", "torrent"),
    [
        pytest.param(
            [_CONTACTING], "connected", _NO_SEED, id="no_tracker_answered"
        ),
        pytest.param([], "connected", _NO_SEED, id="no_tracker_at_all"),
        pytest.param([_WORKING], "connected", {}, id="no_seed_count"),
        pytest.param(
            [_WORKING], "connected", {"num_seeds": 0}, id="no_swarm_count"
        ),
        pytest.param(
            [_WORKING], "connected", {"num_complete": 0}, id="no_seed_heard"
        ),
        pytest.param(
            [_WORKING], "disconnected", _NO_SEED, id="disconnected_client"
        ),
        pytest.param(
            [_failing("Host not found"), _CONTACTING],
            "connected",
            {**_NO_SEED, "availability": 0.0},
            id="one_failing_one_silent",
        ),
        pytest.param(
            [],
            "connected",
            {"num_seeds": 0, "num_leechs": 2, "trackers_count": 0},
            id="no_tracker_and_no_swarm_count",
        ),
        pytest.param(
            [],
            "connected",
            {"num_seeds": 0, "num_complete": 3, "trackers_count": 0},
            id="no_tracker_and_a_listed_seed",
        ),
    ],
)
def test_an_absent_swarm_proves_no_missing_piece(
    trackers: list[dict[str, object]],
    connection_status: str,
    torrent: dict[str, Any],
) -> None:
    fields = {"availability": 0.42, **torrent}

    finding = _finding(
        _client(
            trackers,
            connection_status=connection_status,
            state="stalledDL",
            progress=0.4,
            **fields,
        )
    )

    assert "whole file" not in finding.explanation
    assert "availability" not in _values(finding)


def test_a_failed_tracker_read_proves_no_missing_piece() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=HASH_A,
                state="stalledDL",
                progress=0.4,
                availability=0.42,
                num_seeds=0,
                num_complete=0,
            )
        ],
        tracker_error_hashes={HASH_A},
    )

    finding = _finding(client)

    assert "whole file" not in finding.explanation


@pytest.mark.parametrize(
    ("trackers", "connection_status", "torrent"),
    [
        pytest.param(
            [_CONTACTING], "connected", {"num_leechs": 2}, id="a_peer"
        ),
        pytest.param(
            [],
            "connected",
            {"num_leechs": 2, "trackers_count": 0},
            id="a_peer_and_no_tracker",
        ),
        pytest.param(
            [_failing("down"), _WORKING], "connected", {}, id="a_tracker"
        ),
        pytest.param([_WORKING], "firewalled", {}, id="firewalled"),
        pytest.param([_WORKING], "", {}, id="status_not_sent"),
    ],
)
def test_a_heard_swarm_without_a_whole_file_is_the_cause(
    trackers: list[dict[str, object]],
    connection_status: str,
    torrent: dict[str, Any],
) -> None:
    finding = _finding(
        _client(
            trackers,
            connection_status=connection_status,
            state="stalledDL",
            progress=0.4,
            availability=0.42,
            **{**_NO_SEED, **torrent},
        )
    )

    assert "whole file" in finding.explanation


@pytest.mark.parametrize(
    ("state", "progress"), [("stalledDL", 0.4), ("metaDL", 0.0)]
)
def test_the_command_targets_the_quoted_tracker(
    state: str, progress: float
) -> None:
    trackers = [
        _failing("Unregistered torrent", "zulu.example"),
        _failing("", "alpha.example"),
    ]

    finding = _finding(_client(trackers, state=state, progress=progress))

    assert _values(finding)["tracker"] == "zulu.example"
    assert _commands(finding) == (
        "qbit-ops trackers status --tracker zulu.example",
    )


_INCOMPLETE = "/downloads/incomplete"


@pytest.mark.parametrize(
    ("paths", "named"),
    [
        (
            {
                "content_path": f"{_INCOMPLETE}/movie.mkv",
                "download_path": _INCOMPLETE,
            },
            f"{_INCOMPLETE}/movie.mkv",
        ),
        ({"download_path": _INCOMPLETE}, _INCOMPLETE),
        ({}, None),
        ({"content_path": "", "download_path": 5}, None),
    ],
    ids=["content_path", "download_path", "neither", "malformed"],
)
def test_missing_files_of_an_unfinished_torrent_name_no_final_folder(
    paths: dict[str, Any], named: str | None
) -> None:
    finding = _finding(
        _client(
            state="missingFiles",
            progress=0.4,
            save_path="/downloads/movies",
            **paths,
        )
    )

    assert "/downloads/movies" not in finding.explanation
    assert "/downloads/movies" not in _values(finding).values()
    assert "None" not in finding.explanation
    if named is not None:
        assert named in finding.explanation
        assert named in _values(finding).values()
    else:
        assert not {"content_path", "download_path"} & set(_values(finding))


_LIMITS = {
    "queueing_enabled": True,
    "max_active_downloads": 3,
    "max_active_uploads": 4,
    "max_active_torrents": 5,
}


@pytest.mark.parametrize(
    ("state", "own", "allowed"),
    [
        ("queuedDL", "max_active_downloads", 3),
        ("queuedUP", "max_active_uploads", 4),
    ],
)
def test_a_queued_torrent_gives_its_position_and_the_limits(
    state: str, own: str, allowed: int
) -> None:
    client = _client(preferences=_LIMITS, state=state, priority=7)

    finding = _finding(client)

    values = _values(finding)
    assert finding.code == "TORRENT_QUEUED"
    assert finding.severity is ExplanationSeverity.INFO
    assert values["queue_position"] == 7
    assert values[own] == allowed
    assert values["max_active_torrents"] == 5
    assert "position 7" in finding.explanation
    assert _commands(finding) == ("qbit-ops torrents list --active",)
    assert _reads(client) == ["app_preferences"]


@pytest.mark.parametrize(
    "preferences",
    [
        {},
        {**_LIMITS, "queueing_enabled": False},
        {**_LIMITS, "queueing_enabled": None},
        {
            "queueing_enabled": True,
            "max_active_downloads": -1,
            "max_active_torrents": "5",
        },
        {
            "queueing_enabled": True,
            "max_active_downloads": True,
            "max_active_torrents": None,
        },
    ],
    ids=repr,
)
def test_an_unknown_or_absent_queue_limit_is_not_named(
    preferences: dict[str, object],
) -> None:
    finding = _finding(_client(preferences=preferences, state="queuedDL"))

    assert not [code for code in _values(finding) if code.startswith("max_")]
    assert "at most" not in finding.explanation
    assert "queue_position" not in _values(finding)


def test_unreadable_preferences_leave_the_queue_explanation() -> None:
    client = _client(state="queuedDL", priority=2)
    client.transfer_settings_error = RuntimeError("unreachable")

    finding = _finding(client)

    assert finding.code == "TORRENT_QUEUED"
    assert _values(finding)["queue_position"] == 2
    assert "at most" not in finding.explanation


@pytest.mark.parametrize("state", ["metaDL", "forcedMetaDL"])
@pytest.mark.parametrize(
    ("trackers", "command"),
    [
        ([_WORKING], _REANNOUNCE),
        ([_failing()], "qbit-ops trackers status --tracker tracker.example"),
        ([], f"qbit-ops torrents inspect --hash {HASH_A}"),
    ],
    ids=["working", "failing", "none"],
)
def test_a_magnet_without_metadata_is_still_looking_for_its_file_list(
    state: str, trackers: list[dict[str, object]], command: str
) -> None:
    client = _client(trackers, state=state, progress=0.0)

    finding = _finding(client)

    assert finding.code == "TORRENT_FETCHING_METADATA"
    assert "magnet" in finding.explanation
    assert _commands(finding) == (command,)
    assert _reads(client) == []


@pytest.mark.parametrize("state", ["pausedUP", "stoppedUP"])
@pytest.mark.parametrize(
    "torrent",
    [
        {"ratio": 2.0, "max_ratio": 2.0},
        {"seeding_time": 600, "max_seeding_time": 10},
        {"seeding_time": 0, "max_seeding_time": 0},
    ],
    ids=repr,
)
def test_a_reached_share_limit_leaves_nothing_to_do(
    state: str, torrent: dict[str, Any]
) -> None:
    finding = _finding(_client(state=state, progress=1.0, **torrent))

    assert finding.title == "Share limit reached"
    assert "nothing to do" in finding.explanation
    assert finding.next_steps == ()


@pytest.mark.parametrize(
    "torrent",
    [
        # qBittorrent counts seconds, its limit counts minutes.
        {"seeding_time": 599, "max_seeding_time": 10},
        {"seeding_time": 60, "max_seeding_time": 10},
        {"seeding_time": None, "max_seeding_time": 10},
        {"seeding_time": 6000, "max_seeding_time": -1},
        {"seeding_time": 6000, "max_seeding_time": None},
        {"ratio": 1.99, "max_ratio": 2.0},
        {"ratio": 5.0, "max_ratio": -1},
        {"ratio": 5.0, "max_ratio": None},
        {"ratio": None, "max_ratio": 0},
        {"state": "pausedDL", "ratio": 5.0, "max_ratio": 2.0},
        {"progress": 0.5, "ratio": 5.0, "max_ratio": 2.0},
    ],
    ids=repr,
)
def test_an_unproved_share_limit_is_not_claimed(
    torrent: dict[str, object],
) -> None:
    fields = {"state": "pausedUP", "progress": 1.0, **torrent}

    finding = _finding(_client(**fields))

    assert finding.title == "Torrent is stopped"
    assert "cause is not known" in finding.explanation
    assert _commands(finding) == (_START,)


@pytest.mark.parametrize(
    "state", ["stalledDL", "error", "metaDL", "queuedDL", "pausedDL"]
)
def test_a_tracker_message_is_bounded_and_carries_no_passkey(
    state: str,
) -> None:
    message = f"refused {PASSKEY_URL} " + "x" * 2000

    report = explain_torrent(
        _client([_failing(message)], state=state, progress=0.4), HASH_A
    )

    assert report is not None
    assert SECRET_PASSKEY not in repr(report)
    assert len(report.summary) < 400
    assert all(
        len(str(item.value)) <= 200 for item in report.findings[0].evidence
    )


def test_a_healthy_torrent_costs_no_extra_read() -> None:
    client = _client(state="downloading", progress=0.4)

    _finding(client)

    assert _reads(client) == []

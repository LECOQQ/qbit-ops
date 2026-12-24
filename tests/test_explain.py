"""Test the `explain` domain model: torrent and tracker explanations."""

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
    return tuple(map(cli_command, finding.next_steps))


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

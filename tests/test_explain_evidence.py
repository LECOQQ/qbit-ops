"""How `explain` writes the proof of each finding on the command line."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from qbit_core.features.explain import (
    Evidence,
    ExplanationFinding,
    ExplanationReport,
    ExplanationSeverity,
    explain_torrent,
    format_evidence_value,
)
from qbit_ops.cli import rendering
from tests.support import FakeQbitClient, make_torrent


def _printed(report: ExplanationReport) -> list[str]:
    with rendering.console.capture() as capture:
        rendering.render_explanation(report)
    return [line.rstrip() for line in capture.get().splitlines()]


def _rows(report: ExplanationReport) -> list[str]:
    """The proof the command owes: what its sentence does not already say."""
    return [
        f"  {item.label:<20} {format_evidence_value(item)}".rstrip()
        for finding in report.findings
        for item in finding.evidence
        if item.code not in rendering._CONTEXT_EVIDENCE
    ]


@pytest.mark.parametrize(
    ("code", "value", "text"),
    [
        ("tracker_health", "critical", "Critical"),
        ("category", None, "(none)"),
        ("flag", True, "yes"),
        ("flag", False, "no"),
        ("progress", 1, "100.0%"),
        ("progress", 0.255, "25.5%"),
        ("download_rate", 2048, "2.0 KiB/s"),
        ("upload_rate", 2048.0, "2.0 KiB/s"),
        ("downloaded", 0, "0"),
        ("name", "[b]x", "[b]x"),
    ],
)
def test_every_type_of_evidence_value_has_one_written_form(
    code: str, value: str | int | float | bool | None, text: str
) -> None:
    evidence = Evidence(code, "Row", value, "test")

    assert format_evidence_value(evidence) == text


def test_the_command_prints_each_proof_in_its_written_form() -> None:
    finding = ExplanationFinding(
        code="SAMPLE",
        severity=ExplanationSeverity.INFO,
        title="Sample",
        explanation="Sample.",
        evidence=(
            Evidence("tracker_health", "Health", "critical", "test"),
            Evidence("flag", "Marked", False, "test"),
            Evidence("downloaded", "Downloaded", 0, "test"),
            Evidence("message", "Message", "[b]x", "test"),
        ),
    )
    report = ExplanationReport(
        schema_version="1",
        generated_at=datetime.now(UTC),
        target_type="torrent",
        target_identity="x",
        summary="Sample.",
        findings=(finding,),
        overall_severity=ExplanationSeverity.INFO,
    )

    printed = _printed(report)

    assert [line for line in printed if line.startswith("  ")] == [
        "  Health               Critical",
        "  Marked               no",
        "  Downloaded           0",
        "  Message              [b]x",
    ]


@pytest.mark.parametrize(
    ("state", "progress", "downloaded", "finding"),
    [
        ("error", 0.5, 10, "TORRENT_ERROR_STATE"),
        ("checkingDL", 0.5, 10, "TORRENT_CHECKING"),
        ("stalledUP", 1.0, 0, "TORRENT_STALLED_UP"),
        ("stalledUP", 1.0, 10, "TORRENT_STALLED_UP"),
        ("stalledDL", 0.25, 10, "TORRENT_STALLED_DL"),
        ("pausedDL", 0.25, 10, "TORRENT_STOPPED"),
        ("uploading", 1.0, 10, "TORRENT_HEALTHY_SEEDING"),
        ("downloading", 1, 10, "TORRENT_HEALTHY_DOWNLOADING"),
        ("someNewState", 0.5, 10, "TORRENT_UNKNOWN_STATE"),
    ],
)
def test_the_command_prints_the_proof_of_every_torrent_finding(
    state: str, progress: float, downloaded: int, finding: str
) -> None:
    torrent = make_torrent(
        state=state, progress=progress, downloaded=downloaded, dlspeed=2048
    )
    failing = {"url": "http://tracker.example/a", "status": 4, "msg": "down"}
    client = FakeQbitClient(
        torrents=[torrent], trackers_by_hash={torrent["hash"]: [failing]}
    )
    report = explain_torrent(client, torrent["hash"])
    assert report is not None
    assert finding in [each.code for each in report.findings]

    printed = _printed(report)

    rows = _rows(report)
    assert [line for line in printed if line in rows] == rows
    if state in ("error", "stalledUP", "stalledDL"):
        assert any(line.endswith((" Critical", " down")) for line in rows)

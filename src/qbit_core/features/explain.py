"""Build deterministic, evidence-based explanations for one torrent or tracker.

Every finding comes from a small, explicit rule catalogue evaluated
over already-classified data -- no generic rule engine, no confidence
scoring. When qbit-ops cannot classify something, it says so via
`ExplanationSeverity.UNKNOWN` or an explicit limitation rather than
guessing. Tracker-derived evidence is always the same secret-free
structural data `qbit_core.features.trackers` produces.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from qbit_core.features.torrents import (
    build_torrent_filter,
    compute_torrent_tracker_health,
    get_safe_tracker_details,
)
from qbit_core.features.tracker_status import (
    TrackerAggregate,
    TrackerStatusReport,
    collect_tracker_status,
)
from qbit_core.features.trackers import TrackerHealth
from qbit_core.qbit.fields import get_field_as_string
from qbit_core.shared.parsers import format_byte_rate
from qbit_core.shared.selection import (
    ResolvedTorrent,
    TorrentNotFoundError,
    resolve_torrent_hash,
)
from qbit_core.shared.torrent_states import (
    TorrentStateGroup,
    build_torrent_snapshot,
    is_stalled_up_without_network_load,
)

__all__ = [
    "Evidence",
    "ExplanationFinding",
    "ExplanationReport",
    "ExplanationSeverity",
    "NextAction",
    "NextStep",
    "build_torrent_explanation",
    "explain_torrent",
    "explain_torrent_by_hash",
    "explain_tracker",
    "explanation_exit_code",
    "explanation_report_to_dict",
    "format_evidence_value",
]

SCHEMA_VERSION = "1"


class ExplanationSeverity(StrEnum):
    """Classify how urgently an explanation finding deserves attention."""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


# Most severe first: `_overall_severity` picks the first value present
# among a report's findings, and `explanation_exit_code` relies on this
# same ordering being the one true precedence used everywhere.
_SEVERITY_PRECEDENCE = (
    ExplanationSeverity.CRITICAL,
    ExplanationSeverity.WARNING,
    ExplanationSeverity.UNKNOWN,
    ExplanationSeverity.INFO,
)


@dataclass(frozen=True)
class Evidence:
    """One concrete, machine-checkable fact backing a finding."""

    code: str
    label: str
    value: str | int | float | bool | None
    source: str


def format_evidence_value(evidence: Evidence) -> str:
    """Write `evidence.value` for a human reader, keyed off `evidence.code`.

    The result may carry text of the server (a torrent name, a tracker
    message): each surface neutralizes it for its own renderer.
    """
    value = evidence.value
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return "(none)"
    if evidence.code == "progress" and isinstance(value, int | float):
        return f"{value * 100:.1f}%"
    if evidence.code in ("download_rate", "upload_rate") and isinstance(
        value, int | float
    ):
        return format_byte_rate(int(value))
    if evidence.code == "tracker_health" and isinstance(value, str):
        return value.title()
    return str(value)


class NextAction(StrEnum):
    """What a reader of a finding can do next, whatever the surface."""

    INSPECT_TORRENT = "inspect_torrent"
    REANNOUNCE_TORRENT = "reannounce_torrent"
    TRACKER_STATUS = "tracker_status"
    INSPECT_TRACKER = "inspect_tracker"
    DIAGNOSE = "diagnose"


@dataclass(frozen=True)
class NextStep:
    """One suggested action, which each surface words in its own terms.

    `target` is the infohash or the tracker identity the action is about,
    `None` for one about the instance.
    """

    action: NextAction
    target: str | None = None


@dataclass(frozen=True)
class ExplanationFinding:
    """One deterministic conclusion, its evidence, and its known limits.

    `next_commands` is empty as built here: it holds a surface's own
    wording of `next_steps`, for a surface that serializes it.
    """

    code: str
    severity: ExplanationSeverity
    title: str
    explanation: str
    evidence: tuple[Evidence, ...]
    limitations: tuple[str, ...] = ()
    next_commands: tuple[str, ...] = ()
    next_steps: tuple[NextStep, ...] = ()


@dataclass(frozen=True)
class ExplanationReport:
    """The deterministic result of explaining one torrent or tracker."""

    schema_version: str
    generated_at: datetime
    target_type: str
    target_identity: str
    summary: str
    findings: tuple[ExplanationFinding, ...]
    overall_severity: ExplanationSeverity


_EXIT_CODE_BY_SEVERITY: dict[ExplanationSeverity, int] = {
    ExplanationSeverity.INFO: 0,
    ExplanationSeverity.WARNING: 1,
    ExplanationSeverity.UNKNOWN: 1,
    ExplanationSeverity.CRITICAL: 2,
}


def explanation_exit_code(severity: ExplanationSeverity) -> int:
    """Map a report's overall severity to its documented CLI exit code.

    `TARGET_UNAVAILABLE` (a torrent hash or tracker identity with no
    data at all) is deliberately not part of this mapping -- it is a
    distinct condition callers detect from a `None` report, not a
    severity value (see `explain_torrent`/`explain_tracker`).
    """
    return _EXIT_CODE_BY_SEVERITY[severity]


def _overall_severity(
    findings: tuple[ExplanationFinding, ...],
) -> ExplanationSeverity:
    """Compute a report's overall severity as the most severe finding's."""
    present = {finding.severity for finding in findings}
    for candidate in _SEVERITY_PRECEDENCE:
        if candidate in present:
            return candidate
    return ExplanationSeverity.INFO


# --- Torrent explanation -----------------------------------------------------

_MESSAGE_PRIORITY = (
    TrackerHealth.CRITICAL.value,
    TrackerHealth.WARNING.value,
    TrackerHealth.UNKNOWN.value,
    TrackerHealth.DISABLED.value,
    TrackerHealth.HEALTHY.value,
)


def explain_torrent(
    client: Any,
    torrent_hash: str,
) -> ExplanationReport | None:
    """Explain one torrent's current state using deterministic evidence.

    Bounded to `torrents_info()` once, then at most one
    `torrents_trackers()` call for the resolved torrent. Returns `None`
    when nothing matches; propagates `AmbiguousTorrentHashError`/
    `InvalidTorrentSelectorError` so the caller can present candidates
    instead of guessing. Resolves the hash, then delegates every
    rule-evaluation decision to `build_torrent_explanation` -- the pure
    builder is the single catalogue.
    """
    all_torrents = list(client.torrents_info())

    try:
        resolved = resolve_torrent_hash(all_torrents, torrent_hash)
    except TorrentNotFoundError:
        return None

    torrent = next(
        item
        for item in all_torrents
        if get_field_as_string(item, "hash").lower() == resolved.hash.lower()
    )

    return _explain_listed_torrent(client, torrent, resolved.hash)


def explain_torrent_by_hash(
    client: Any, torrent_hash: str
) -> ExplanationReport | None:
    """`explain_torrent` for one full infohash: `torrents_info()` is asked
    for that torrent alone, and not at all for a blank hash.
    """
    wanted = torrent_hash.strip().lower()
    matches = client.torrents_info(torrent_hashes=[wanted]) if wanted else []
    for torrent in matches:
        found = get_field_as_string(torrent, "hash")
        if found.lower() == wanted:
            return _explain_listed_torrent(client, torrent, found)
    return None


def _explain_listed_torrent(
    client: Any, torrent: Any, torrent_hash: str
) -> ExplanationReport:
    try:
        raw_trackers = list(client.torrents_trackers(torrent_hash))
        safe_tracker_details: list[dict[str, Any]] | None = (
            get_safe_tracker_details(raw_trackers)
        )
    except Exception:
        safe_tracker_details = None

    return build_torrent_explanation(torrent, safe_tracker_details)


def build_torrent_explanation(
    torrent_item: Any,
    safe_tracker_details: list[dict[str, Any]] | None,
    *,
    generated_at: datetime | None = None,
) -> ExplanationReport:
    """Pure, deterministic torrent explanation builder -- zero API calls.

    The single rule catalogue behind `explain_torrent`: takes an
    already-fetched raw `torrents_info()` item and already-computed safe
    tracker details, evaluating the same findings for any caller
    (there is no second, TUI-only catalogue). `None` and `[]` are
    deliberately distinct: `None` means tracker data could not be
    obtained (an explicit limitation is attached); `[]` means it was
    obtained and the torrent has no tracker endpoints.
    """
    snapshot = build_torrent_snapshot(torrent_item)
    resolved = ResolvedTorrent(hash=snapshot.hash, name=snapshot.name)

    finding = _build_torrent_finding(
        resolved=resolved,
        state=snapshot.state,
        group=snapshot.state_group,
        progress=snapshot.progress,
        download_rate=snapshot.download_rate,
        upload_rate=snapshot.upload_rate,
        downloaded=snapshot.downloaded,
        category=snapshot.category,
        endpoints=(
            safe_tracker_details if safe_tracker_details is not None else []
        ),
        tracker_collection_failed=safe_tracker_details is None,
    )

    return ExplanationReport(
        schema_version=SCHEMA_VERSION,
        generated_at=generated_at or datetime.now(UTC),
        target_type="torrent",
        target_identity=resolved.hash,
        summary=finding.explanation,
        findings=(finding,),
        overall_severity=finding.severity,
    )


def _summarize_torrent_tracker_health(
    endpoints: list[dict[str, Any]],
    *,
    tracker_collection_failed: bool,
) -> tuple[TrackerHealth | None, str | None]:
    """Summarize a torrent's own tracker endpoints into one health value.

    The verdict comes from `compute_torrent_tracker_health`, the same
    path `--tracker-health` uses, so report and filter can never
    diverge. Only the limitation wording -- "collection failed" vs "no
    endpoint reported" -- is decided here.
    """
    if tracker_collection_failed:
        return None, "Tracker data could not be collected for this torrent."
    if not endpoints:
        return None, "No tracker endpoints were reported for this torrent."

    return compute_torrent_tracker_health(endpoints), None


def _pick_representative_message(
    endpoints: list[dict[str, Any]],
) -> str | None:
    """Pick one already-sanitized tracker message, most severe first.

    Mirrors `qbit_core.features.tracker_status`'s aggregate message-selection
    precedence (critical > warning > unknown > disabled > healthy) so an
    operator never sees a healthy endpoint's message while a failing one
    is available.
    """
    by_health: dict[str, str] = {}
    for endpoint in endpoints:
        message = endpoint.get("message")
        health = endpoint["health"]
        if message and health not in by_health:
            by_health[health] = message

    for health in _MESSAGE_PRIORITY:
        if health in by_health:
            return by_health[health]
    return None


def _stalled_download_detail(tracker_health: TrackerHealth | None) -> str:
    """Say what the trackers' health does and does not explain."""
    if tracker_health is TrackerHealth.CRITICAL:
        return (
            "All enabled tracker endpoints for this torrent are "
            "currently failing, which may explain why no peers are "
            "being discovered."
        )
    if tracker_health is TrackerHealth.HEALTHY:
        return (
            "Tracker endpoints for this torrent are healthy; the "
            "stall is not attributable to tracker connectivity based "
            "on current evidence."
        )
    if tracker_health in (TrackerHealth.WARNING, TrackerHealth.UNKNOWN):
        return (
            "Tracker endpoints for this torrent show mixed or "
            "unclassified health; a tracker connectivity issue "
            "cannot be ruled out."
        )
    return "No usable tracker health information is available for this torrent."


def _build_torrent_finding(
    *,
    resolved: ResolvedTorrent,
    state: str,
    group: TorrentStateGroup,
    progress: float,
    download_rate: int,
    upload_rate: int,
    downloaded: int | None,
    category: str,
    endpoints: list[dict[str, Any]],
    tracker_collection_failed: bool,
) -> ExplanationFinding:
    """Evaluate the small, explicit torrent-state rule catalogue.

    Exactly one finding is produced: `classify_torrent_state` groups are
    mutually exclusive by construction, so a torrent's state always
    triggers exactly one rule here.
    """
    common_evidence = (
        Evidence("name", "Name", resolved.name, "torrents_info"),
        Evidence("state", "State", state, "torrents_info"),
        Evidence("progress", "Progress", progress, "torrents_info"),
        Evidence(
            "download_rate", "Download rate", download_rate, "torrents_info"
        ),
        Evidence("upload_rate", "Upload rate", upload_rate, "torrents_info"),
        Evidence(
            "category",
            "Category",
            category or "(uncategorized)",
            "torrents_info",
        ),
    )
    inspect = NextStep(NextAction.INSPECT_TORRENT, resolved.hash)
    reannounce = NextStep(NextAction.REANNOUNCE_TORRENT, resolved.hash)

    tracker_health, tracker_limitation = _summarize_torrent_tracker_health(
        endpoints, tracker_collection_failed=tracker_collection_failed
    )
    representative_message = _pick_representative_message(endpoints)
    problem_identities = sorted(
        {
            endpoint["tracker"]
            for endpoint in endpoints
            # `scheme is None` marks a pseudo-tracker or unparsable
            # identity, which `trackers status --tracker` can't look up.
            if endpoint["scheme"] is not None
            and endpoint["health"]
            in (TrackerHealth.CRITICAL.value, TrackerHealth.UNKNOWN.value)
        }
    )

    if group == "errored":
        evidence = common_evidence
        if representative_message:
            evidence += (
                Evidence(
                    "tracker_message",
                    "Tracker message",
                    representative_message,
                    "torrents_trackers",
                ),
            )
        limitations = [
            "qbit-ops does not determine the underlying cause beyond the "
            "reported state and any tracker message."
        ]
        if tracker_limitation:
            limitations.append(tracker_limitation)
        next_steps = [inspect, reannounce]
        next_steps.extend(
            NextStep(NextAction.TRACKER_STATUS, identity)
            for identity in problem_identities
        )
        return ExplanationFinding(
            code="TORRENT_ERROR_STATE",
            severity=ExplanationSeverity.CRITICAL,
            title="Torrent is in an error state",
            explanation=(
                f"qBittorrent reports this torrent in an error state "
                f"('{state}')."
            ),
            evidence=evidence,
            limitations=tuple(limitations),
            next_steps=tuple(next_steps),
        )

    if group == "checking":
        return ExplanationFinding(
            code="TORRENT_CHECKING",
            severity=ExplanationSeverity.INFO,
            title="Torrent data is being checked",
            explanation=(
                "qBittorrent is validating this torrent's data. Normal "
                "transfer activity is expected to be paused until "
                "checking completes."
            ),
            evidence=common_evidence,
            limitations=(
                "qbit-ops cannot estimate remaining checking time from "
                "current data.",
            ),
            next_steps=(inspect,),
        )

    if group == "stalled":
        evidence = common_evidence
        if tracker_health is not None:
            evidence += (
                Evidence(
                    "tracker_health",
                    "Trackers",
                    tracker_health.value,
                    "torrents_trackers",
                ),
            )
        limitations = []
        if tracker_limitation:
            limitations.append(tracker_limitation)
        next_steps = [inspect, reannounce]

        if state == "stalledUP":
            limitations.insert(
                0,
                "qBittorrent does not indicate whether a peer currently "
                "requests data from this torrent.",
            )

            if is_stalled_up_without_network_load(state, downloaded, progress):
                evidence += (
                    Evidence(
                        "downloaded", "Downloaded", downloaded, "torrents_info"
                    ),
                )
                limitations.append(
                    "A torrent whose transfer counters were reset would "
                    "show the same downloaded=0 reading; qbit-ops cannot "
                    "distinguish that case from a genuine local "
                    "completion."
                )
                return ExplanationFinding(
                    code="TORRENT_STALLED_UP",
                    severity=ExplanationSeverity.INFO,
                    title="Stalled upload",
                    explanation=(
                        "The torrent is complete, but nothing was "
                        "downloaded from the network: it was assembled "
                        "from data already on disk. No peer activity is "
                        "required."
                    ),
                    evidence=evidence,
                    limitations=tuple(limitations),
                    next_steps=tuple(next_steps),
                )

            return ExplanationFinding(
                code="TORRENT_STALLED_UP",
                severity=ExplanationSeverity.WARNING,
                title="Stalled upload",
                explanation=(
                    "The torrent is complete but currently has no active "
                    "upload transfer. This may simply mean no peer is "
                    "requesting data."
                ),
                evidence=evidence,
                limitations=tuple(limitations),
                next_steps=tuple(next_steps),
            )

        # stalledDL
        detail = _stalled_download_detail(tracker_health)
        limitations.insert(
            0,
            "qBittorrent does not directly report why no peers are "
            "currently exchanging data.",
        )
        next_steps.extend(
            NextStep(NextAction.TRACKER_STATUS, identity)
            for identity in problem_identities
        )
        return ExplanationFinding(
            code="TORRENT_STALLED_DL",
            severity=ExplanationSeverity.WARNING,
            title="Stalled download",
            explanation=(
                f"The torrent is incomplete and currently has no active "
                f"download transfer. {detail}"
            ),
            evidence=evidence,
            limitations=tuple(limitations),
            next_steps=tuple(next_steps),
        )

    if group == "stopped":
        return ExplanationFinding(
            code="TORRENT_STOPPED",
            severity=ExplanationSeverity.INFO,
            title="Torrent is stopped",
            explanation=(
                "The torrent is stopped and not currently "
                "transferring, consistent with its reported state."
            ),
            evidence=common_evidence,
            next_steps=(inspect,),
        )

    if group in ("seeding", "downloading"):
        if group == "seeding":
            code, title, explanation = (
                "TORRENT_HEALTHY_SEEDING",
                "Healthy seeding",
                "The torrent is actively seeding with no observed issues.",
            )
        else:
            code, title, explanation = (
                "TORRENT_HEALTHY_DOWNLOADING",
                "Healthy downloading",
                (
                    "The torrent is actively downloading with no observed "
                    "issues."
                ),
            )
        return ExplanationFinding(
            code=code,
            severity=ExplanationSeverity.INFO,
            title=title,
            explanation=explanation,
            evidence=common_evidence,
            next_steps=(inspect,),
        )

    # group == "unknown"
    return ExplanationFinding(
        code="TORRENT_UNKNOWN_STATE",
        severity=ExplanationSeverity.UNKNOWN,
        title="Unrecognized torrent state",
        explanation=(
            f"qBittorrent reports state '{state}', which the current "
            "qbit-ops classifier does not recognize."
        ),
        evidence=common_evidence,
        limitations=(
            "qbit-ops cannot classify this state and makes no claim "
            "about the torrent's actual condition.",
        ),
        next_steps=(inspect, NextStep(NextAction.DIAGNOSE)),
    )


# --- Tracker explanation ------------------------------------------------------

_TRACKER_HEALTH_FINDING: dict[
    TrackerHealth, tuple[str, ExplanationSeverity, str, str]
] = {
    TrackerHealth.CRITICAL: (
        "TRACKER_ALL_ENDPOINTS_FAILING",
        ExplanationSeverity.CRITICAL,
        "All observed endpoints are failing",
        "All enabled observations for this tracker are failing.",
    ),
    TrackerHealth.WARNING: (
        "TRACKER_MIXED_ENDPOINT_HEALTH",
        ExplanationSeverity.WARNING,
        "Mixed endpoint health",
        "Observations are mixed: some endpoints work while others fail "
        "or remain unknown.",
    ),
    TrackerHealth.DISABLED: (
        "TRACKER_DISABLED_ONLY",
        ExplanationSeverity.INFO,
        "Only disabled endpoints observed",
        "No enabled endpoint was observed. Disabled endpoints do not "
        "independently indicate a connectivity failure.",
    ),
    TrackerHealth.UNKNOWN: (
        "TRACKER_UNKNOWN_STATES",
        ExplanationSeverity.UNKNOWN,
        "Unrecognized tracker states",
        "qBittorrent returned states that qbit-ops does not currently "
        "classify.",
    ),
    TrackerHealth.HEALTHY: (
        "TRACKER_HEALTHY",
        ExplanationSeverity.INFO,
        "All observed endpoints are healthy",
        "All enabled observations for this tracker are healthy.",
    ),
}


def explain_tracker(
    client: Any,
    tracker: str,
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> ExplanationReport | None:
    """Explain one tracker's aggregate health using deterministic evidence.

    Reuses `qbit_core.features.tracker_status.collect_tracker_status`,
    restricted afterward to the requested identity -- never a second
    collection pass. Returns `None` when qBittorrent reported no
    observation for the requested identity, deliberately distinct from
    `trackers status --tracker`'s empty-selection-is-healthy convention.
    """
    filters = build_torrent_filter(trackers=(tracker,))
    report = collect_tracker_status(client, filters, on_progress=on_progress)

    if not report.trackers:
        return None

    aggregate = report.trackers[0]
    findings = [_build_tracker_finding(aggregate)]

    if report.collection_errors > 0:
        findings.append(_build_partial_collection_finding(report, aggregate))

    findings_tuple = tuple(findings)

    return ExplanationReport(
        schema_version=SCHEMA_VERSION,
        generated_at=datetime.now(UTC),
        target_type="tracker",
        target_identity=aggregate.identity,
        summary=findings_tuple[0].explanation,
        findings=findings_tuple,
        overall_severity=_overall_severity(findings_tuple),
    )


def _build_tracker_finding(aggregate: TrackerAggregate) -> ExplanationFinding:
    """Evaluate the small, explicit tracker-health rule catalogue."""
    code, severity, title, explanation = _TRACKER_HEALTH_FINDING[
        aggregate.health
    ]
    enabled_endpoints = aggregate.endpoint_count - aggregate.disabled_count

    evidence = [
        Evidence(
            "torrent_count",
            "Torrents",
            aggregate.torrent_count,
            "trackers_status",
        ),
        Evidence(
            "endpoint_count",
            "Endpoints",
            aggregate.endpoint_count,
            "trackers_status",
        ),
        Evidence(
            "enabled_endpoints",
            "Enabled endpoints",
            enabled_endpoints,
            "trackers_status",
        ),
        Evidence(
            "healthy_endpoints",
            "Healthy endpoints",
            aggregate.healthy_count,
            "trackers_status",
        ),
        Evidence(
            "warning_endpoints",
            "Warning endpoints",
            aggregate.warning_count,
            "trackers_status",
        ),
        Evidence(
            "critical_endpoints",
            "Critical endpoints",
            aggregate.critical_count,
            "trackers_status",
        ),
        Evidence(
            "disabled_endpoints",
            "Disabled endpoints",
            aggregate.disabled_count,
            "trackers_status",
        ),
        Evidence(
            "unknown_endpoints",
            "Unknown endpoints",
            aggregate.unknown_count,
            "trackers_status",
        ),
    ]
    if aggregate.representative_message:
        evidence.append(
            Evidence(
                "representative_message",
                "Representative message",
                aggregate.representative_message,
                "trackers_status",
            )
        )

    limitations: list[str] = []
    next_steps = [NextStep(NextAction.INSPECT_TRACKER, aggregate.identity)]

    if aggregate.health in (TrackerHealth.CRITICAL, TrackerHealth.WARNING):
        limitations.append(
            "qbit-ops cannot determine whether a failing endpoint "
            "reflects a tracker-side outage, a network issue, or a "
            "torrent-specific rejection."
        )
        next_steps.append(NextStep(NextAction.DIAGNOSE))
    elif aggregate.health is TrackerHealth.UNKNOWN:
        limitations.append(
            "qbit-ops does not recognize the raw status code(s) "
            "reported for this tracker and makes no health claim "
            "beyond 'unknown'."
        )

    return ExplanationFinding(
        code=code,
        severity=severity,
        title=title,
        explanation=explanation,
        evidence=tuple(evidence),
        limitations=tuple(limitations),
        next_steps=tuple(next_steps),
    )


def _build_partial_collection_finding(
    report: TrackerStatusReport,
    aggregate: TrackerAggregate,
) -> ExplanationFinding:
    """Build the secondary finding surfacing a partial collection failure."""
    return ExplanationFinding(
        code="TRACKER_PARTIAL_COLLECTION",
        severity=ExplanationSeverity.WARNING,
        title="Partial tracker collection failure",
        explanation=(
            f"Tracker data collection failed for {report.collection_errors} "
            "of the torrents scanned."
        ),
        evidence=(
            Evidence(
                "collection_errors",
                "Collection errors",
                report.collection_errors,
                "trackers_status",
            ),
            Evidence(
                "matched_torrents",
                "Matched torrents",
                report.matched_torrents,
                "trackers_status",
            ),
        ),
        limitations=(
            "Tracker collection failed for some torrents scanned in this "
            "report; those torrents may or may not use this tracker, so "
            "the endpoint counts above may be incomplete.",
        ),
        next_steps=(NextStep(NextAction.INSPECT_TRACKER, aggregate.identity),),
    )


# --- Serialization ------------------------------------------------------------


def evidence_to_dict(evidence: Evidence) -> dict[str, Any]:
    """Convert one evidence item into a JSON-serializable structure."""
    return {
        "code": evidence.code,
        "label": evidence.label,
        "value": evidence.value,
        "source": evidence.source,
    }


def finding_to_dict(finding: ExplanationFinding) -> dict[str, Any]:
    """Convert one finding into a JSON-serializable structure."""
    return {
        "code": finding.code,
        "severity": finding.severity.value,
        "title": finding.title,
        "explanation": finding.explanation,
        "evidence": [evidence_to_dict(item) for item in finding.evidence],
        "limitations": list(finding.limitations),
        "next_commands": list(finding.next_commands),
    }


def explanation_report_to_dict(report: ExplanationReport) -> dict[str, Any]:
    """Convert an explanation report into a JSON-serializable structure."""
    return {
        "schema_version": report.schema_version,
        "generated_at": report.generated_at.isoformat(),
        "target_type": report.target_type,
        "target_identity": report.target_identity,
        "summary": report.summary,
        "overall_severity": report.overall_severity.value,
        "findings": [finding_to_dict(finding) for finding in report.findings],
    }

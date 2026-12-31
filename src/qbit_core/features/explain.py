"""Build deterministic, evidence-based explanations for one torrent or tracker.

Every finding comes from a small, explicit rule catalogue evaluated
over already-classified data -- no generic rule engine, no confidence
scoring. When qbit-ops cannot classify something, it says so via
`ExplanationSeverity.UNKNOWN` or an explicit limitation rather than
guessing. Tracker-derived evidence is the same sanitized data
`qbit_core.features.trackers` produces.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from qbit_core.features.torrents import (
    _judged_tracker,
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
from qbit_core.features.unregistered import are_unregistered
from qbit_core.qbit.fields import get_field_as_string, get_optional_field
from qbit_core.shared.parsers import format_byte_rate, format_bytes
from qbit_core.shared.selection import (
    ResolvedTorrent,
    TorrentNotFoundError,
    resolve_torrent_hash,
)
from qbit_core.shared.torrent_states import (
    TorrentSnapshot,
    build_torrent_snapshot,
    classify_torrent_state,
    is_stalled_up_without_network_load,
    listed_seed_count,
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
    "read_queue_preferences",
]

SCHEMA_VERSION = "1"

_QUEUED_STATES = frozenset({"queuedDL", "queuedUP"})
# Four of the largest common pieces: a few bad ones are not worth naming.
_WASTED_FLOOR = 64 * 1024 * 1024
_METADATA_STATES = frozenset({"metaDL", "forcedMetaDL"})
# Longest tracker text a sentence carries.
_MESSAGE_LIMIT = 200


class ExplanationSeverity(StrEnum):
    """Classify how urgently an explanation finding deserves attention."""

    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"
    UNKNOWN = "unknown"


# Most severe first: `_overall_severity` picks the first value present
# among a report's findings.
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
    if evidence.code in ("wasted", "size") and isinstance(value, int):
        return format_bytes(value)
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
    START_TORRENT = "start_torrent"
    LIST_ACTIVE = "list_active"
    PREVIEW_REMOVAL = "preview_removal"
    LIST_UNREGISTERED = "list_unregistered"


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
    `torrents_trackers()` call for the resolved torrent, and at most one
    more read: the preferences of a queued torrent, or the connection
    status of a stalled one. Returns `None`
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
    client: Any, torrent_hash: str, *, with_paths: bool = True
) -> ExplanationReport | None:
    """`explain_torrent` for one full infohash: `torrents_info()` is asked
    for that torrent alone, and not at all for a blank hash.

    `with_paths=False` leaves every folder of the server out of the report.
    """
    wanted = torrent_hash.strip().lower()
    matches = client.torrents_info(torrent_hashes=[wanted]) if wanted else []
    for torrent in matches:
        found = get_field_as_string(torrent, "hash")
        if found.lower() == wanted:
            return _explain_listed_torrent(
                client, torrent, found, with_paths=with_paths
            )
    return None


def read_queue_preferences(client: Any, torrent_item: Any) -> Any | None:
    """Read the preferences for a queued torrent, the only one they explain.

    `None` for any other torrent, without a call, and when the read fails.
    """
    if get_field_as_string(torrent_item, "state") not in _QUEUED_STATES:
        return None
    try:
        return client.app_preferences()
    except Exception:
        return None


def _read_connection_status(client: Any, torrent_item: Any) -> str | None:
    """The same, for the connection status of a stalled torrent."""
    state = get_field_as_string(torrent_item, "state")
    if classify_torrent_state(state) != "stalled":
        return None
    try:
        status = get_field_as_string(
            client.transfer_info(), "connection_status"
        )
    except Exception:
        return None
    return status or None


def _explain_listed_torrent(
    client: Any, torrent: Any, torrent_hash: str, *, with_paths: bool = True
) -> ExplanationReport:
    try:
        raw_trackers = list(client.torrents_trackers(torrent_hash))
        safe_tracker_details: list[dict[str, Any]] | None = (
            get_safe_tracker_details(raw_trackers)
        )
    except Exception:
        safe_tracker_details = None

    return build_torrent_explanation(
        torrent,
        safe_tracker_details,
        preferences=read_queue_preferences(client, torrent),
        connection_status=_read_connection_status(client, torrent),
        with_paths=with_paths,
    )


def build_torrent_explanation(
    torrent_item: Any,
    safe_tracker_details: list[dict[str, Any]] | None,
    *,
    generated_at: datetime | None = None,
    preferences: Any | None = None,
    connection_status: str | None = None,
    with_paths: bool = True,
) -> ExplanationReport:
    """Pure, deterministic torrent explanation builder -- zero API calls.

    The single rule catalogue behind `explain_torrent`: takes an
    already-fetched raw `torrents_info()` item and already-computed safe
    tracker details, evaluating the same findings for any caller
    (there is no second, TUI-only catalogue). `None` and `[]` are
    deliberately distinct: `None` means tracker data could not be
    obtained, `[]` means it was obtained and the torrent has no tracker
    endpoints. Only the stalled findings attach a limitation for `None`;
    the other findings do not say that the trackers were unread.
    """
    # A diagnosis hears peers too: a torrent without a tracker keeps the
    # count the snapshot reads as unknown.
    snapshot = replace(
        build_torrent_snapshot(torrent_item),
        swarm_seeds=listed_seed_count(torrent_item),
    )
    resolved = ResolvedTorrent(hash=snapshot.hash, name=snapshot.name)

    finding = _build_torrent_finding(
        snapshot,
        endpoints=(
            safe_tracker_details if safe_tracker_details is not None else []
        ),
        tracker_collection_failed=safe_tracker_details is None,
        preferences=preferences,
        connection_status=connection_status,
        with_paths=with_paths,
    )

    wasted = _wasted_finding(snapshot)

    return ExplanationReport(
        schema_version=SCHEMA_VERSION,
        generated_at=generated_at or datetime.now(UTC),
        target_type="torrent",
        target_identity=resolved.hash,
        summary=finding.explanation,
        findings=(finding,) if wasted is None else (finding, wasted),
        overall_severity=finding.severity,
    )


def _wasted_finding(snapshot: TorrentSnapshot) -> ExplanationFinding | None:
    """A signal, never a verdict, from 64 MiB and 1% of the size on."""
    wasted = snapshot.wasted
    if wasted is None or wasted < _WASTED_FLOOR or wasted * 100 < snapshot.size:
        return None
    return ExplanationFinding(
        code="TORRENT_WASTED_DATA",
        severity=ExplanationSeverity.INFO,
        title="Downloaded data was discarded",
        explanation=(
            f"qBittorrent discarded {format_bytes(wasted)} of this "
            "torrent's downloads, as failed or duplicate data. It may point "
            "to the disk, the memory, a mounted share or peers sending bad "
            "pieces, and proves none of them."
        ),
        evidence=(
            Evidence("wasted", "Wasted", wasted, "torrents_info"),
            Evidence("size", "Size", snapshot.size, "torrents_info"),
        ),
        next_steps=(_about(NextAction.INSPECT_TORRENT, snapshot),),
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
    endpoint = _pick_representative_endpoint(endpoints)
    return None if endpoint is None else _bounded(endpoint["message"])


def _pick_representative_endpoint(
    endpoints: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """The endpoint whose message `_pick_representative_message` gives."""
    by_health: dict[str, dict[str, Any]] = {}
    for endpoint in endpoints:
        if endpoint.get("message"):
            by_health.setdefault(endpoint["health"], endpoint)

    for health in _MESSAGE_PRIORITY:
        if health in by_health:
            return by_health[health]
    return None


def _bounded(text: str) -> str:
    """Cut third-party text that a sentence is going to carry."""
    if len(text) <= _MESSAGE_LIMIT:
        return text
    return text[: _MESSAGE_LIMIT - 3] + "..."


def _build_torrent_finding(
    snapshot: TorrentSnapshot,
    *,
    endpoints: list[dict[str, Any]],
    tracker_collection_failed: bool,
    preferences: Any | None,
    connection_status: str | None,
    with_paths: bool,
) -> ExplanationFinding:
    """Evaluate the torrent rule catalogue; the first proven cause wins.

    In order: files missing; any other error; data being checked or moved;
    waiting in the queue; unregistered by every enabled tracker (unless
    stopped); no metadata yet; stopped (share limit reached, else no cause
    claimed); stalled (every tracker failing, complete from local data, no
    reachable peer with the whole file, firewalled connection, else
    unknown); active; unrecognized state.

    A missing value proves nothing: the rule that needs it does not fire.
    """
    name = snapshot.name or snapshot.hash[:12]
    state = snapshot.state
    common = (
        Evidence("name", "Name", snapshot.name, "torrents_info"),
        Evidence("state", "State", state, "torrents_info"),
        Evidence("progress", "Progress", snapshot.progress, "torrents_info"),
        Evidence(
            "download_rate",
            "Download rate",
            snapshot.download_rate,
            "torrents_info",
        ),
        Evidence(
            "upload_rate",
            "Upload rate",
            snapshot.upload_rate,
            "torrents_info",
        ),
        Evidence(
            "category",
            "Category",
            snapshot.category or "(uncategorized)",
            "torrents_info",
        ),
    )

    if snapshot.state_group == "errored":
        return _errored_finding(
            snapshot, name, common, endpoints, with_paths=with_paths
        )
    if snapshot.state_group == "checking":
        return ExplanationFinding(
            code="TORRENT_CHECKING",
            severity=ExplanationSeverity.INFO,
            title="Torrent data is being checked",
            explanation=(
                f"{name} is not transferring while qBittorrent works on "
                f"its data ('{state}')."
            ),
            evidence=common,
            next_steps=(_about(NextAction.INSPECT_TORRENT, snapshot),),
        )
    if state in _QUEUED_STATES:
        return _queued_finding(snapshot, name, common, preferences)
    announcing = state in _METADATA_STATES or snapshot.state_group in (
        "stalled",
        "seeding",
        "downloading",
    )
    if announcing and are_unregistered(endpoints):
        return _unregistered_finding(snapshot, name, common, endpoints)
    if state in _METADATA_STATES:
        return _metadata_finding(snapshot, name, common, endpoints)
    if snapshot.state_group == "stopped":
        return _stopped_finding(snapshot, name, common)
    if snapshot.state_group == "stalled":
        return _stalled_finding(
            snapshot,
            name,
            common,
            endpoints,
            tracker_collection_failed=tracker_collection_failed,
            connection_status=connection_status,
        )
    if snapshot.state_group == "seeding":
        return ExplanationFinding(
            code="TORRENT_HEALTHY_SEEDING",
            severity=ExplanationSeverity.INFO,
            title="Healthy seeding",
            explanation=f"{name} is seeding with no observed issue.",
            evidence=common,
            next_steps=(_about(NextAction.INSPECT_TORRENT, snapshot),),
        )
    if snapshot.state_group == "downloading":
        return ExplanationFinding(
            code="TORRENT_HEALTHY_DOWNLOADING",
            severity=ExplanationSeverity.INFO,
            title="Healthy downloading",
            explanation=(
                f"{name} is downloading at {_percent(snapshot.progress)} "
                "with no observed issue."
            ),
            evidence=common,
            next_steps=(_about(NextAction.INSPECT_TORRENT, snapshot),),
        )
    return ExplanationFinding(
        code="TORRENT_UNKNOWN_STATE",
        severity=ExplanationSeverity.UNKNOWN,
        title="Unrecognized torrent state",
        explanation=(
            f"{name} is in a state qbit-ops does not recognize ('{state}'), "
            "so the cause is not known."
        ),
        evidence=common,
        next_steps=(NextStep(NextAction.DIAGNOSE),),
    )


def _about(action: NextAction, snapshot: TorrentSnapshot) -> NextStep:
    return NextStep(action, snapshot.hash)


def _percent(progress: float) -> str:
    """Round down, so that an incomplete torrent never reads 100%."""
    if not math.isfinite(progress):
        return "an unknown share"
    return f"{math.floor(progress * 100 + 1e-9)}%"


def _several(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _expected_location(
    snapshot: TorrentSnapshot,
) -> tuple[str, str, str, str] | None:
    """`(code, label, preposition, path)` of where the files were expected.

    `save_path` is the final folder, where an unfinished torrent may never
    have written anything.
    """
    if snapshot.progress >= 1:
        candidates = [("save_path", "Folder", "in", snapshot.save_path)]
    else:
        candidates = [
            ("content_path", "Path", "at", snapshot.content_path),
            ("download_path", "Folder", "in", snapshot.download_path),
        ]
    for code, label, preposition, path in candidates:
        if path:
            return code, label, preposition, path
    return None


def _errored_finding(
    snapshot: TorrentSnapshot,
    name: str,
    common: tuple[Evidence, ...],
    endpoints: list[dict[str, Any]],
    *,
    with_paths: bool,
) -> ExplanationFinding:
    evidence = common
    if snapshot.state == "missingFiles":
        where = "where it expects them"
        location = _expected_location(snapshot) if with_paths else None
        if location:
            code, label, preposition, path = location
            evidence += (Evidence(code, label, path, "torrents_info"),)
            where = f"{preposition} {path}"
        explanation = (
            f"{name} has lost its files: qBittorrent does not find them "
            f"{where}. Put them back, then start it."
        )
        next_step = _about(NextAction.START_TORRENT, snapshot)
    else:
        message = _pick_representative_message(endpoints)
        if message:
            evidence += (
                Evidence(
                    "tracker_message",
                    "Tracker message",
                    message,
                    "torrents_trackers",
                ),
            )
        explanation = (
            f"{name} stopped on an error ('{snapshot.state}'), and the cause "
            "is not known: qBittorrent does not report it."
        )
        next_step = _about(NextAction.INSPECT_TORRENT, snapshot)
    return ExplanationFinding(
        code="TORRENT_ERROR_STATE",
        severity=ExplanationSeverity.CRITICAL,
        title="Torrent is in an error state",
        explanation=explanation,
        evidence=evidence,
        next_steps=(next_step,),
    )


def _preference(preferences: Any, key: str) -> int | None:
    """A queue limit; `None` when unreported or unlimited (`-1`)."""
    value = get_optional_field(preferences, key)
    return value if type(value) is int and value >= 0 else None


def _queued_finding(
    snapshot: TorrentSnapshot,
    name: str,
    common: tuple[Evidence, ...],
    preferences: Any | None,
) -> ExplanationFinding:
    downloading = snapshot.state == "queuedDL"
    evidence = common
    position = ""
    if snapshot.queue_position is not None and snapshot.queue_position > 0:
        position = f" (position {snapshot.queue_position} in the queue)"
        evidence += (
            Evidence(
                "queue_position",
                "Queue position",
                snapshot.queue_position,
                "torrents_info",
            ),
        )

    limits: list[str] = []
    if (
        preferences is not None
        and get_optional_field(preferences, "queueing_enabled") is True
    ):
        for key, noun, label in (
            (
                ("max_active_downloads", "download", "Active downloads")
                if downloading
                else ("max_active_uploads", "upload", "Active uploads")
            ),
            ("max_active_torrents", "torrent", "Active torrents"),
        ):
            limit = _preference(preferences, key)
            if limit is None:
                continue
            limits.append(_several(limit, noun))
            evidence += (
                Evidence(key, f"{label} allowed", limit, "app_preferences"),
            )
    allowed = (
        f": at most {' and '.join(limits)} may be active at once"
        if limits
        else ""
    )
    purpose = "download" if downloading else "seed"
    return ExplanationFinding(
        code="TORRENT_QUEUED",
        severity=ExplanationSeverity.INFO,
        title="Waiting in the queue",
        explanation=(f"{name} waits its turn to {purpose}{position}{allowed}."),
        evidence=evidence,
        next_steps=(NextStep(NextAction.LIST_ACTIVE),),
    )


def _failing_identity(endpoint: dict[str, Any]) -> bool:
    # No scheme as announced marks a pseudo-tracker or unparsable identity,
    # which `trackers status --tracker` can't look up.
    _, scheme = _judged_tracker(endpoint)
    return scheme is not None and endpoint["health"] in (
        TrackerHealth.CRITICAL.value,
        TrackerHealth.UNKNOWN.value,
    )


def _quoted_endpoint(
    endpoints: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """The tracker an explanation quotes, and points its command at.

    A failing tracker comes first, even when it sent no message.
    """
    failing = list(filter(_failing_identity, endpoints))
    return _pick_representative_endpoint(failing or endpoints) or next(
        iter(failing), None
    )


def _tracker_answer(
    endpoints: list[dict[str, Any]],
) -> tuple[tuple[Evidence, ...], str]:
    """The quoted tracker and what it answered, as evidence and as words."""
    endpoint = _quoted_endpoint(endpoints)
    if endpoint is None:
        return (), ""
    identity = _bounded(endpoint["tracker"])
    evidence = (Evidence("tracker", "Tracker", identity, "torrents_trackers"),)
    message = endpoint.get("message")
    if not message:
        return evidence, f"{identity}, no message"
    message = _bounded(message)
    evidence += (
        Evidence(
            "tracker_message", "Tracker message", message, "torrents_trackers"
        ),
    )
    return evidence, f"{identity}: {message}"


def _all_trackers_failing(endpoints: list[dict[str, Any]]) -> str:
    """Say that every enabled tracker fails, with what one of them answered."""
    identities = {
        identity
        for endpoint in endpoints
        for identity, scheme in [_judged_tracker(endpoint)]
        if scheme is not None
        and endpoint["health"] != TrackerHealth.DISABLED.value
    }
    _, answer = _tracker_answer(endpoints)
    if len(identities) == 1:
        subject = "its only tracker is failing"
    elif identities:
        subject = f"all {len(identities)} of its trackers are failing"
    else:
        subject = "every one of its trackers is failing"
    return f"{subject} ({answer})" if answer else subject


def _unregistered_finding(
    snapshot: TorrentSnapshot,
    name: str,
    common: tuple[Evidence, ...],
    endpoints: list[dict[str, Any]],
) -> ExplanationFinding:
    evidence, answer = _tracker_answer(endpoints)
    return ExplanationFinding(
        code="TORRENT_UNREGISTERED",
        severity=ExplanationSeverity.WARNING,
        title="Unregistered by its tracker",
        explanation=(
            f"{name} is unregistered: no tracker it announces to registers "
            f"it any more ({answer})."
        ),
        evidence=common + evidence,
        limitations=(
            "This is the last answer of its trackers; qbit-ops cannot tell "
            "why the torrent is not registered.",
        ),
        next_steps=(_about(NextAction.PREVIEW_REMOVAL, snapshot),),
    )


def _metadata_finding(
    snapshot: TorrentSnapshot,
    name: str,
    common: tuple[Evidence, ...],
    endpoints: list[dict[str, Any]],
) -> ExplanationFinding:
    evidence, _ = _tracker_answer(endpoints)
    health = compute_torrent_tracker_health(endpoints) if endpoints else None
    quoted = _quoted_endpoint(endpoints)
    if (
        health is TrackerHealth.CRITICAL
        and quoted is not None
        and _failing_identity(quoted)
    ):
        next_step = NextStep(NextAction.TRACKER_STATUS, quoted["tracker"])
    elif any(_judged_tracker(entry)[1] is not None for entry in endpoints):
        next_step = _about(NextAction.REANNOUNCE_TORRENT, snapshot)
    else:
        next_step = _about(NextAction.INSPECT_TORRENT, snapshot)
    return ExplanationFinding(
        code="TORRENT_FETCHING_METADATA",
        severity=ExplanationSeverity.INFO,
        title="Fetching metadata",
        explanation=(
            f"{name} has no file list yet: qBittorrent is still looking for "
            "the metadata of its magnet link."
        ),
        evidence=common + evidence + _swarm_evidence(snapshot),
        next_steps=(next_step,),
    )


def _swarm_evidence(snapshot: TorrentSnapshot) -> tuple[Evidence, ...]:
    return tuple(
        Evidence(code, label, value, "torrents_info")
        for code, label, value in (
            ("connected_seeds", "Seeds connected", snapshot.connected_seeds),
            (
                "connected_leechers",
                "Peers connected",
                snapshot.connected_leechers,
            ),
        )
        if value is not None
    )


def _share_limits_reached(
    snapshot: TorrentSnapshot,
) -> tuple[tuple[Evidence, ...], list[str]]:
    """The share limits in force that a completed torrent has reached.

    qBittorrent counts `seeding_time` in seconds and the limit in minutes,
    and compares whole minutes.
    """
    evidence: tuple[Evidence, ...] = ()
    reached: list[str] = []
    if not snapshot.state.endswith("UP") or not snapshot.progress >= 1:
        return evidence, reached

    ratio, max_ratio = snapshot.ratio, snapshot.max_ratio
    # A missing ratio reads 0, which only a positive limit refuses.
    if max_ratio is not None and max_ratio > 0 and ratio >= max_ratio:
        reached.append(f"ratio {ratio:.2f}, limit {max_ratio:.2f}")
        evidence += (
            Evidence("ratio", "Ratio", ratio, "torrents_info"),
            Evidence("max_ratio", "Ratio limit", max_ratio, "torrents_info"),
        )

    limit = snapshot.max_seeding_time_minutes
    seconds = snapshot.seeding_time
    if limit is not None and limit >= 0 and seconds is not None:
        minutes = seconds // 60
        if minutes >= limit:
            reached.append(
                f"seeded {_several(minutes, 'minute')}, limit "
                f"{_several(limit, 'minute')}"
            )
            evidence += (
                Evidence(
                    "seeding_time_minutes",
                    "Seeded (minutes)",
                    minutes,
                    "torrents_info",
                ),
                Evidence(
                    "max_seeding_time_minutes",
                    "Limit (minutes)",
                    limit,
                    "torrents_info",
                ),
            )
    return evidence, reached


def _stopped_finding(
    snapshot: TorrentSnapshot, name: str, common: tuple[Evidence, ...]
) -> ExplanationFinding:
    evidence, reached = _share_limits_reached(snapshot)
    if reached:
        return ExplanationFinding(
            code="TORRENT_STOPPED",
            severity=ExplanationSeverity.INFO,
            title="Share limit reached",
            explanation=(
                f"{name} is finished: it reached its share limit "
                f"({'; '.join(reached)}), so there is nothing to do."
            ),
            evidence=common + evidence,
        )
    return ExplanationFinding(
        code="TORRENT_STOPPED",
        severity=ExplanationSeverity.INFO,
        title="Torrent is stopped",
        explanation=(
            f"{name} is stopped at {_percent(snapshot.progress)}, and the "
            "cause is not known: qBittorrent does not say who or what "
            "stopped it."
        ),
        evidence=common,
        next_steps=(_about(NextAction.START_TORRENT, snapshot),),
    )


def _last_seen_complete(
    snapshot: TorrentSnapshot,
) -> tuple[tuple[Evidence, ...], str]:
    if snapshot.seen_complete_at is not None:
        day = snapshot.seen_complete_at.date().isoformat()
        words = f", and it was last seen complete on {day}"
    elif snapshot.never_seen_complete:
        day = "never"
        words = ", and it has never been seen complete"
    else:
        return (), ""
    return (
        Evidence("seen_complete", "Last seen complete", day, "torrents_info"),
    ), words


def _sees_no_seed(
    snapshot: TorrentSnapshot,
    endpoints: list[dict[str, Any]],
    connection_status: str | None,
) -> bool:
    """Whether a low availability says something about the swarm.

    An absent figure proves nothing: both seed counts must be reported as
    zero, by a client that is not cut off and that has heard a tracker or a
    peer.
    """
    heard = bool(snapshot.connected_leechers) or any(
        endpoint["health"] == TrackerHealth.HEALTHY.value
        for endpoint in endpoints
    )
    return (
        heard
        and snapshot.connected_seeds == 0
        and snapshot.swarm_seeds == 0
        and (connection_status or "").lower() != "disconnected"
    )


def _stalled_finding(
    snapshot: TorrentSnapshot,
    name: str,
    common: tuple[Evidence, ...],
    endpoints: list[dict[str, Any]],
    *,
    tracker_collection_failed: bool,
    connection_status: str | None,
) -> ExplanationFinding:
    uploading = snapshot.state == "stalledUP"
    code = "TORRENT_STALLED_UP" if uploading else "TORRENT_STALLED_DL"
    title = "Stalled upload" if uploading else "Stalled download"
    health, tracker_limitation = _summarize_torrent_tracker_health(
        endpoints, tracker_collection_failed=tracker_collection_failed
    )
    evidence = common
    if health is not None:
        evidence += (
            Evidence(
                "tracker_health", "Trackers", health.value, "torrents_trackers"
            ),
        )

    # A tracker failure matters even to a torrent that never needed a
    # peer to complete.
    if health is not TrackerHealth.CRITICAL and (
        is_stalled_up_without_network_load(
            snapshot.state, snapshot.downloaded, snapshot.progress
        )
    ):
        return ExplanationFinding(
            code=code,
            severity=ExplanationSeverity.INFO,
            title=title,
            explanation=(
                f"{name} is complete and needs no peer: nothing was "
                "downloaded from the network, it was assembled from data "
                "already on disk."
            ),
            evidence=evidence
            + (
                Evidence(
                    "downloaded",
                    "Downloaded",
                    snapshot.downloaded,
                    "torrents_info",
                ),
            ),
            limitations=(
                "A torrent whose transfer counters were reset would show "
                "the same downloaded=0 reading; qbit-ops cannot distinguish "
                "that case from a genuine local completion.",
            )
            + ((tracker_limitation,) if tracker_limitation else ()),
            next_steps=(_about(NextAction.INSPECT_TORRENT, snapshot),),
        )

    lead = (
        f"{name} is complete and uploads nothing"
        if uploading
        else f"{name} is stalled at {_percent(snapshot.progress)}"
    )
    answer_evidence, _ = _tracker_answer(endpoints)
    seen_evidence, seen = _last_seen_complete(snapshot)
    evidence += answer_evidence + _swarm_evidence(snapshot)
    firewalled = (connection_status or "").lower() == "firewalled"
    if connection_status:
        evidence += (
            Evidence(
                "connection_status",
                "Connection",
                connection_status,
                "transfer_info",
            ),
        )
    limitations = (tracker_limitation,) if tracker_limitation else ()
    next_step = _about(NextAction.REANNOUNCE_TORRENT, snapshot)
    quoted = _quoted_endpoint(endpoints)
    availability = snapshot.availability

    if health is TrackerHealth.CRITICAL:
        explanation = f"{lead}: {_all_trackers_failing(endpoints)}."
        if quoted is not None and _failing_identity(quoted):
            next_step = NextStep(NextAction.TRACKER_STATUS, quoted["tracker"])
    elif (
        not uploading
        and availability is not None
        and availability < 1
        and _sees_no_seed(snapshot, endpoints, connection_status)
    ):
        # Rounded down: 0.9996 must not read as one whole copy.
        shown = math.floor(availability * 1000) / 1000
        explanation = (
            f"{lead}: no peer it can reach has the whole file "
            f"(availability {shown:.3f}){seen}."
        )
        evidence += (
            Evidence("availability", "Availability", shown, "torrents_info"),
        ) + seen_evidence
        if firewalled:
            limitations += (
                "qBittorrent reports its connection as firewalled: a closed "
                "port may be why it reaches no peer that has the file.",
            )
    elif firewalled:
        explanation = (
            f"{lead}, and a closed port is a possible cause: qBittorrent "
            "reports its connection as firewalled. Open the port, then ask "
            "the trackers again."
        )
    else:
        hint = (
            " (it may simply be that no peer asks for its data)"
            if uploading
            else ""
        )
        explanation = f"{lead}, and the cause is not known{hint}."

    return ExplanationFinding(
        code=code,
        severity=ExplanationSeverity.WARNING,
        title=title,
        explanation=explanation,
        evidence=evidence,
        limitations=limitations,
        next_steps=(next_step,),
    )


# --- Tracker explanation ------------------------------------------------------

_TRACKER_HEALTH_FINDING: dict[
    TrackerHealth, tuple[str, ExplanationSeverity, str, str]
] = {
    TrackerHealth.CRITICAL: (
        "TRACKER_ALL_ENDPOINTS_FAILING",
        ExplanationSeverity.CRITICAL,
        "All observed endpoints are failing",
        "All enabled observations for this tracker are failing, announces in "
        "flight aside.",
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
    on_unread: Callable[[TrackerStatusReport], None] | None = None,
) -> ExplanationReport | None:
    """Explain one tracker's aggregate health using deterministic evidence.

    Reuses `qbit_core.features.tracker_status.collect_tracker_status`,
    restricted afterward to the requested identity -- never a second
    collection pass, and under the same bound. Returns `None` when no
    observation was read for the requested identity, deliberately distinct
    from `trackers status --tracker`'s empty-selection-is-healthy
    convention.

    `on_unread` is handed the report when torrents were left unread, past
    the bound, or could not be read, lookups never sent included, even when
    nothing is returned: a `None` then does not say that no torrent
    announces to the tracker.
    """
    filters = build_torrent_filter(trackers=(tracker,))
    report = collect_tracker_status(client, filters, on_progress=on_progress)

    partial = report.unread_torrents or report.collection_errors
    if partial and on_unread is not None:
        on_unread(report)

    if not report.trackers:
        return None

    aggregate = report.trackers[0]
    findings = [_build_tracker_finding(aggregate)]
    if aggregate.unregistered_count:
        # The health finding stays: a tracker that refuses everything may
        # be the one at fault, and its reads are how to tell.
        unregistered = _build_unregistered_tracker_finding(
            aggregate, findings[0].severity
        )
        findings.insert(0, unregistered)

    if report.collection_errors > 0:
        findings.append(_build_partial_collection_finding(report, aggregate))

    if report.unread_torrents:
        findings.append(_build_unread_torrents_finding(report, aggregate))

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


def _build_unregistered_tracker_finding(
    aggregate: TrackerAggregate,
    health_severity: ExplanationSeverity,
) -> ExplanationFinding:
    count, total = aggregate.unregistered_count, aggregate.torrent_count
    message = _bounded(aggregate.unregistered_message or "")
    noun = "torrent" if total == 1 else "torrents"
    return ExplanationFinding(
        code="TRACKER_UNREGISTERED_TORRENTS",
        severity=(
            health_severity if count == total else ExplanationSeverity.WARNING
        ),
        title="Unregistered torrents",
        explanation=(
            f"This tracker leaves {count} of the {total} {noun} announcing "
            f"to it unregistered (it answers: {message})."
        ),
        evidence=(
            Evidence(
                "unregistered_torrents",
                "Unregistered torrents",
                count,
                "trackers_status",
            ),
            Evidence("torrent_count", "Torrents", total, "trackers_status"),
            Evidence(
                "tracker_message",
                "Tracker message",
                message,
                "trackers_status",
            ),
        ),
        limitations=(
            "A torrent counted here may still work on another tracker.",
        ),
        # A read, not a removal: a torrent counted here may still work on
        # another tracker, and a removal preview would not show it.
        next_steps=(
            NextStep(NextAction.LIST_UNREGISTERED, aggregate.identity),
        ),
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


def _build_unread_torrents_finding(
    report: TrackerStatusReport,
    aggregate: TrackerAggregate,
) -> ExplanationFinding:
    """Build the finding saying the bound left torrents unread."""
    return ExplanationFinding(
        code="TRACKER_UNREAD_TORRENTS",
        severity=ExplanationSeverity.WARNING,
        title="Some torrents were not read",
        explanation=(
            f"The trackers of {report.unread_torrents} of the torrents were "
            "not read: this server needs one request per torrent, and a "
            f"report makes {report.lookup_limit} at most."
        ),
        evidence=(
            Evidence(
                "unread_torrents",
                "Unread torrents",
                report.unread_torrents,
                "trackers_status",
            ),
            Evidence(
                "lookup_limit",
                "Lookup limit",
                report.lookup_limit,
                "trackers_status",
            ),
        ),
        limitations=(
            "The endpoint counts above cover the torrents read, not every "
            "torrent of this tracker.",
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

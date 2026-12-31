"""Collect and represent a qbit-ops diagnostic report.

Callable without Typer or Rich. Performs a bounded, documented number of
remote calls: the caller's connection attempt plus four read calls
(`app_version`, `app_web_api_version`, `transfer_info`, and the library:
`sync_maindata` from Web API 2.16.0, `torrents_info` before it or when that
one fails) -- never a per-torrent call.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from packaging.version import InvalidVersion, Version

from qbit_core.config import (
    ANY_CREDENTIALS,
    HOST_VARIABLE,
    PASSWORD_VARIABLE,
    USER_VARIABLE,
    QbitConfig,
    certificate_check_off_by,
    credential_names,
)
from qbit_core.errors import InvalidInputError
from qbit_core.features.status import read_engine_load, shown_host
from qbit_core.qbit.client import failure_text, send_once
from qbit_core.qbit.compatibility import (
    CompatibilityEvidence,
    CompatibilityManifestError,
    QbitMatrixEntry,
    load_compatibility_evidence,
)
from qbit_core.qbit.fields import get_field, get_field_as_string
from qbit_core.shared.torrent_states import classify_torrent_state

__all__ = [
    "CheckStatus",
    "ConnectionOutcome",
    "DoctorCheck",
    "DoctorReport",
    "collect_doctor_report",
    "doctor_exit_code",
    "doctor_report_to_csv_rows",
    "doctor_report_to_json_dict",
    "with_ignored_lines",
]

SCHEMA_VERSION = "1"

_VERSION_PATTERN = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")
_URL_USERINFO_PATTERN = re.compile(r"://[^/@\s]+:[^/@\s]+@")

# Web API floors `qbittorrent-api` declares (`version_introduced`) for two
# of the mutations qbit-ops issues: reannounce and tracker edit/removal.
# Not every declared floor is listed (the tag endpoints have one too). The
# pause/resume vs. stop/start threshold at 2.11.0 is left out on purpose:
# `qbittorrent-api` picks the endpoint itself.
_REQUIRED_WEB_API_CAPABILITIES: tuple[tuple[str, str], ...] = (
    ("torrent reannounce (torrents/reannounce)", "2.0.2"),
    (
        "tracker edit/remove (torrents/editTracker, torrents/removeTrackers)",
        "2.2.0",
    ),
)


class CheckStatus(StrEnum):
    """Represent the outcome of one diagnostic check."""

    PASS = "pass"
    WARNING = "warning"
    FAIL = "fail"
    SKIPPED = "skipped"


class ConnectionOutcome(StrEnum):
    """Classify the result of one client-creation/login attempt.

    The caller sorts its own exceptions into this enum before calling
    `collect_doctor_report()`.
    """

    OK = "ok"
    CONNECTION_FAILED = "connection_failed"
    AUTHENTICATION_FAILED = "authentication_failed"
    IP_BANNED = "ip_banned"


@dataclass(frozen=True)
class DoctorCheck:
    """Describe the outcome of one diagnostic check."""

    code: str
    section: str
    status: CheckStatus
    message: str
    detail: str | None = None
    remediation: str | None = None


@dataclass(frozen=True)
class DoctorReport:
    """Represent one complete diagnostic report."""

    schema_version: str
    generated_at: datetime
    checks: tuple[DoctorCheck, ...]
    overall_status: CheckStatus


_EXIT_CODE_BY_OVERALL_STATUS: dict[CheckStatus, int] = {
    CheckStatus.PASS: 0,
    CheckStatus.WARNING: 1,
    CheckStatus.FAIL: 2,
}


def doctor_exit_code(overall_status: CheckStatus) -> int:
    """Map a report's overall status to its documented CLI exit code."""
    return _EXIT_CODE_BY_OVERALL_STATUS[overall_status]


def collect_doctor_report(
    *,
    config: QbitConfig | None,
    config_error: Exception | None,
    connection_outcome: ConnectionOutcome | None,
    connection_error: Exception | None,
    client: Any | None,
    config_source: Path | None = None,
    ignored_credentials: tuple[str, ...] = (),
    password_source: str | None = None,
) -> DoctorReport:
    """Build a full diagnostic report from already-attempted collection.

    The caller loads configuration and creates/authenticates the client
    (both may fail); this only runs the bounded read calls that follow a
    successful login. A failed prerequisite produces `SKIPPED` checks
    downstream rather than raising, so unrelated checks still run.
    `config_source` names the file `config` was read from, if any --
    purely informational, never used to re-derive `config` itself.
    `ignored_credentials` names the login variables that are set next to an
    API key, which wins over them. `password_source` says where the password
    comes from, never what it is.
    """
    checks: list[DoctorCheck] = []

    checks.extend(
        _configuration_checks(
            config,
            config_error,
            config_source,
            connected=connection_outcome == ConnectionOutcome.OK,
        )
    )
    checks.append(
        _authentication_check(config, ignored_credentials, password_source)
    )
    config_ok = config is not None
    if config is not None:
        checks.extend(_certificate_checks(config))

    checks.extend(
        _connectivity_checks(
            config=config,
            config_ok=config_ok,
            connection_outcome=connection_outcome,
            connection_error=connection_error,
        )
    )
    client_ok = (
        client is not None and connection_outcome == ConnectionOutcome.OK
    )

    version_check, qbit_version = _version_check(
        client=client, client_ok=client_ok, config=config
    )
    checks.append(version_check)
    web_api_version_check, web_api_version = _web_api_version_check(
        client=client, client_ok=client_ok, config=config
    )
    checks.append(web_api_version_check)

    parsed_version, compat_parsable_check = _version_parsable_check(
        qbit_version
    )
    checks.append(compat_parsable_check)
    checks.append(
        _compatibility_evidence_check(parsed_version, web_api_version)
    )
    checks.append(_capability_check(web_api_version))

    engine_load_check, synced = _engine_load_check(
        client=client, config=config, web_api_version=web_api_version
    )
    torrents, runtime_listing_check = _torrents_listing_check(
        client=client, client_ok=client_ok, config=config, synced=synced
    )
    checks.append(runtime_listing_check)
    checks.append(
        _transfer_info_check(client=client, client_ok=client_ok, config=config)
    )
    checks.append(_torrent_states_check(torrents))
    if engine_load_check is not None:
        checks.append(engine_load_check)

    return DoctorReport(
        schema_version=SCHEMA_VERSION,
        generated_at=datetime.now(UTC),
        checks=tuple(checks),
        overall_status=_compute_overall_status(checks),
    )


def with_ignored_lines(
    report: DoctorReport, lines: Sequence[str]
) -> DoctorReport:
    """Return `report` with one passing check, after the configuration ones,
    naming the settings lines that are not read; unchanged without any."""
    if not lines:
        return report
    check = DoctorCheck(
        code="CFG005",
        section="configuration",
        status=CheckStatus.PASS,
        message=f"Settings lines ignored: {'; '.join(lines)}.",
    )
    after = sum(each.section == "configuration" for each in report.checks)
    checks = (*report.checks[:after], check, *report.checks[after:])
    return replace(report, checks=checks)


def doctor_report_to_json_dict(report: DoctorReport) -> dict[str, Any]:
    """Convert a doctor report into a JSON-serializable structure."""
    return {
        "schema_version": report.schema_version,
        "generated_at": report.generated_at.isoformat(),
        "overall_status": report.overall_status.value,
        "checks": [_check_to_dict(check) for check in report.checks],
    }


def doctor_report_to_csv_rows(
    report: DoctorReport,
) -> list[tuple[str, str, str, str, str, str]]:
    """Convert a doctor report into stable
    `section,code,status,message,detail,remediation` rows."""
    return [
        (
            check.section,
            check.code,
            check.status.value,
            check.message,
            check.detail or "",
            check.remediation or "",
        )
        for check in report.checks
    ]


def _check_to_dict(check: DoctorCheck) -> dict[str, Any]:
    """Convert one check into a JSON-serializable structure."""
    return {
        "code": check.code,
        "section": check.section,
        "status": check.status.value,
        "message": check.message,
        "detail": check.detail,
        "remediation": check.remediation,
    }


def _compute_overall_status(checks: list[DoctorCheck]) -> CheckStatus:
    """Compute overall status, keeping the most severe condition.

    Skipped checks never influence severity: a skipped check has no
    verdict, whether an earlier prerequisite failed or its input could
    not be read (CFG003 on an unreadable address).
    """
    if any(check.status == CheckStatus.FAIL for check in checks):
        return CheckStatus.FAIL
    if any(check.status == CheckStatus.WARNING for check in checks):
        return CheckStatus.WARNING
    return CheckStatus.PASS


def _authentication_check(
    config: QbitConfig | None,
    ignored: tuple[str, ...],
    password_source: str | None,
) -> DoctorCheck:
    """Say which way the connection authenticates; never a value."""
    if config is None:
        return DoctorCheck(
            code="CFG004",
            section="configuration",
            status=CheckStatus.SKIPPED,
            message="Authentication method not checked: configuration "
            "did not load.",
        )
    way = "an API key" if config.api_key else "a username and password"
    message = f"Authenticating with {way} ({credential_names(config)})."
    if ignored and config.api_key:
        verb = "is" if len(ignored) == 1 else "are"
        message += f" {' and '.join(ignored)} {verb} set and ignored."
    if password_source and not config.api_key:
        message += f" The password comes from {password_source}."
    return DoctorCheck(
        code="CFG004",
        section="configuration",
        status=CheckStatus.PASS,
        message=message,
    )


def _certificate_checks(config: QbitConfig) -> list[DoctorCheck]:
    """One warning when certificates are not checked, else nothing."""
    settings = os.environ if config.network is None else config.network
    try:
        name = certificate_check_off_by(settings)
    except InvalidInputError:
        return []  # CONN001 already says what is wrong
    if name is None:
        return []
    return [
        DoctorCheck(
            code="CFG006",
            section="configuration",
            status=CheckStatus.WARNING,
            message=f"The certificate check is turned off ({name}).",
            remediation=(
                f"Remove {name}, or set it to 0. For a certificate authority "
                "of your own, set REQUESTS_CA_BUNDLE to its file."
            ),
        )
    ]


def _configuration_checks(
    config: QbitConfig | None,
    config_error: Exception | None,
    config_source: Path | None = None,
    connected: bool = False,
) -> list[DoctorCheck]:
    """Build the local configuration checks (no remote calls)."""
    checks: list[DoctorCheck] = []

    if config is None:
        checks.append(
            DoctorCheck(
                code="CFG001",
                section="configuration",
                status=CheckStatus.FAIL,
                message="Configuration failed to load.",
                detail=str(config_error) if config_error else None,
                remediation=(
                    f"Create the configuration file, or set {HOST_VARIABLE} "
                    f"with {ANY_CREDENTIALS} in the environment."
                ),
            )
        )
        checks.append(
            DoctorCheck(
                code="CFG002",
                section="configuration",
                status=CheckStatus.SKIPPED,
                message="Host URL validity not checked: configuration "
                "did not load.",
            )
        )
        checks.append(
            DoctorCheck(
                code="CFG003",
                section="configuration",
                status=CheckStatus.SKIPPED,
                message="Embedded-credential check skipped: configuration "
                "did not load.",
            )
        )
        return checks

    checks.append(
        DoctorCheck(
            code="CFG001",
            section="configuration",
            status=CheckStatus.PASS,
            message=(
                f"Configuration loaded successfully from {config_source}."
                if config_source is not None
                else "Configuration loaded successfully."
            ),
        )
    )

    try:
        parsed_host = urlsplit(config.host)
    except ValueError:
        parsed_host = urlsplit("")
    if parsed_host.scheme in ("http", "https") and parsed_host.netloc:
        checks.append(
            DoctorCheck(
                code="CFG002",
                section="configuration",
                status=CheckStatus.PASS,
                message="QBIT_HOST is a well-formed http/https URL.",
            )
        )
    elif connected and "://" not in config.host:
        checks.append(
            DoctorCheck(
                code="CFG002",
                section="configuration",
                status=CheckStatus.WARNING,
                message="QBIT_HOST names no http or https scheme; the "
                "client found one that answers.",
                remediation=(
                    "Set QBIT_HOST to a full URL, e.g. http://localhost:8080."
                ),
            )
        )
    else:
        checks.append(
            DoctorCheck(
                code="CFG002",
                section="configuration",
                status=CheckStatus.FAIL,
                message="QBIT_HOST is not a valid http/https URL.",
                remediation=(
                    "Set QBIT_HOST to a full URL, e.g. http://localhost:8080."
                ),
            )
        )

    address = shown_host(config.host)
    # In an address that can be shown, an "@" can only end a userinfo. One
    # that cannot may still carry one in the authority `urlsplit` reads.
    embeds_credentials = "@" in (
        parsed_host.netloc if address is None else config.host
    )
    if embeds_credentials:
        # What a request carries: the API key replaces the userinfo, a
        # password login leaves it in place.
        remediation = "Remove the embedded user:pass@ segment from QBIT_HOST"
        if config.api_key:
            effect = "which are not sent: every request authenticates with "
            effect += f"{credential_names(config)}."
            remediation += "."
        else:
            effect = (
                f"and qbit-ops logs in with {credential_names(config)}. An "
                "embedded user and password are also sent with every request, "
                "as HTTP Basic authentication."
            )
            remediation += ", unless a proxy in front of qBittorrent needs it."
        checks.append(
            DoctorCheck(
                code="CFG003",
                section="configuration",
                status=CheckStatus.WARNING,
                message=f"QBIT_HOST embeds userinfo credentials, {effect}",
                remediation=remediation,
            )
        )
    elif address is None:
        checks.append(
            DoctorCheck(
                code="CFG003",
                section="configuration",
                status=CheckStatus.SKIPPED,
                message=(
                    "Embedded-credential check skipped: QBIT_HOST could not "
                    "be read."
                ),
            )
        )
    else:
        checks.append(
            DoctorCheck(
                code="CFG003",
                section="configuration",
                status=CheckStatus.PASS,
                message="No embedded credentials in QBIT_HOST.",
            )
        )

    return checks


def _attempt(config: QbitConfig | None) -> str:
    """What the connection test sent: a key has no login, only a request."""
    return (
        "request" if config is not None and config.api_key else "login attempt"
    )


def _connectivity_checks(
    *,
    config: QbitConfig | None,
    config_ok: bool,
    connection_outcome: ConnectionOutcome | None,
    connection_error: Exception | None,
) -> list[DoctorCheck]:
    """Build the connectivity/authentication checks."""
    if not config_ok:
        return [
            DoctorCheck(
                code="CONN001",
                section="connectivity",
                status=CheckStatus.SKIPPED,
                message="Reachability not checked: configuration invalid.",
            ),
            DoctorCheck(
                code="CONN002",
                section="connectivity",
                status=CheckStatus.SKIPPED,
                message="Authentication not checked: configuration invalid.",
            ),
        ]

    if connection_outcome == ConnectionOutcome.OK:
        return [
            DoctorCheck(
                code="CONN001",
                section="connectivity",
                status=CheckStatus.PASS,
                message="qBittorrent host is reachable.",
            ),
            DoctorCheck(
                code="CONN002",
                section="connectivity",
                status=CheckStatus.PASS,
                message="Authentication succeeded.",
            ),
        ]

    if connection_outcome in (
        ConnectionOutcome.AUTHENTICATION_FAILED,
        ConnectionOutcome.IP_BANNED,
    ):
        banned = connection_outcome == ConnectionOutcome.IP_BANNED
        return [
            DoctorCheck(
                code="CONN001",
                section="connectivity",
                status=CheckStatus.PASS,
                message=(
                    "qBittorrent host is reachable "
                    f"(the {_attempt(config)} received a response)."
                ),
            ),
            DoctorCheck(
                code="CONN002",
                section="connectivity",
                status=CheckStatus.FAIL,
                message=(
                    "Login refused: this IP address is banned."
                    if banned
                    else "Authentication failed."
                ),
                detail=(None if banned else _redact(connection_error, config)),
                remediation=(
                    f"Correct {credential_names(config)}, then wait for the "
                    "ban to lift (one hour by default, set in qBittorrent) "
                    "or restart qBittorrent."
                    if banned
                    else (
                        f"Verify {credential_names(config)}."
                        + (
                            " A key needs qBittorrent 5.2 or newer; an older "
                            f"one takes {USER_VARIABLE} and "
                            f"{PASSWORD_VARIABLE}."
                            if config is not None and config.api_key
                            else ""
                        )
                    )
                ),
            ),
        ]

    # ConnectionOutcome.CONNECTION_FAILED, or no outcome recorded at all.
    return [
        DoctorCheck(
            code="CONN001",
            section="connectivity",
            status=CheckStatus.FAIL,
            message=(
                "Could not establish a connection or complete a "
                f"{_attempt(config)} with qBittorrent."
            ),
            detail=_redact(connection_error, config),
            remediation=(
                "Verify QBIT_HOST is correct and qBittorrent's Web UI is "
                "reachable from this host."
            ),
        ),
        DoctorCheck(
            code="CONN002",
            section="connectivity",
            status=CheckStatus.SKIPPED,
            message="Authentication not checked: connection failed.",
        ),
    ]


def _version_check(
    *,
    client: Any | None,
    client_ok: bool,
    config: QbitConfig | None,
) -> tuple[DoctorCheck, str | None]:
    """Build the qBittorrent application-version check."""
    if not client_ok or client is None:
        return (
            DoctorCheck(
                code="CONN003",
                section="connectivity",
                status=CheckStatus.SKIPPED,
                message="Application version not checked: not connected.",
            ),
            None,
        )

    try:
        version = str(client.app_version())
    except Exception as error:
        return (
            DoctorCheck(
                code="CONN003",
                section="connectivity",
                status=CheckStatus.FAIL,
                message="Failed to read the qBittorrent application version.",
                detail=_redact(error, config),
            ),
            None,
        )

    return (
        DoctorCheck(
            code="CONN003",
            section="connectivity",
            status=CheckStatus.PASS,
            message=f"qBittorrent application version: {version}.",
        ),
        version,
    )


def _web_api_version_check(
    *,
    client: Any | None,
    client_ok: bool,
    config: QbitConfig | None,
) -> tuple[DoctorCheck, str | None]:
    """Build the qBittorrent Web API-version check."""
    if not client_ok or client is None:
        return (
            DoctorCheck(
                code="CONN004",
                section="connectivity",
                status=CheckStatus.SKIPPED,
                message="Web API version not checked: not connected.",
            ),
            None,
        )

    try:
        version = str(client.app_web_api_version())
    except Exception as error:
        return (
            DoctorCheck(
                code="CONN004",
                section="connectivity",
                status=CheckStatus.FAIL,
                message="Failed to read the qBittorrent Web API version.",
                detail=_redact(error, config),
            ),
            None,
        )

    return (
        DoctorCheck(
            code="CONN004",
            section="connectivity",
            status=CheckStatus.PASS,
            message=f"Web API version: {version}.",
        ),
        version,
    )


def _version_parsable_check(
    qbit_version: str | None,
) -> tuple[tuple[int, int, int] | None, DoctorCheck]:
    """Build the version-parsability compatibility check."""
    if qbit_version is None:
        return (
            None,
            DoctorCheck(
                code="COMPAT001",
                section="compatibility",
                status=CheckStatus.SKIPPED,
                message="Version format not checked: version unavailable.",
            ),
        )

    match = _VERSION_PATTERN.match(qbit_version)
    if match is None:
        return (
            None,
            DoctorCheck(
                code="COMPAT001",
                section="compatibility",
                status=CheckStatus.WARNING,
                message=(
                    f"qBittorrent version '{qbit_version}' has an "
                    "unrecognized format."
                ),
            ),
        )

    parsed = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
    return (
        parsed,
        DoctorCheck(
            code="COMPAT001",
            section="compatibility",
            status=CheckStatus.PASS,
            message="qBittorrent version string is parsable.",
        ),
    )


def _compatibility_evidence_check(
    parsed_version: tuple[int, int, int] | None,
    web_api_version: str | None,
) -> DoctorCheck:
    """Classify the observed qBittorrent version against the packaged
    compatibility evidence manifest.

    Never reports "supported"/"unsupported"/"incompatible" -- only what
    the manifest backs (see docs/COMPATIBILITY.md); anything else is an
    absence of evidence, not an absence of compatibility.
    """
    if parsed_version is None:
        return DoctorCheck(
            code="COMPAT002",
            section="compatibility",
            status=CheckStatus.SKIPPED,
            message="Compatibility evidence not checked: version "
            "unparsable or unavailable.",
        )

    version_string = (
        f"{parsed_version[0]}.{parsed_version[1]}.{parsed_version[2]}"
    )

    try:
        evidence = load_compatibility_evidence()
    except CompatibilityManifestError as error:
        return DoctorCheck(
            code="COMPAT002",
            section="compatibility",
            status=CheckStatus.WARNING,
            message="Compatibility evidence manifest unavailable.",
            detail=str(error),
            remediation=(
                "This does not mean qbit-ops is incompatible with this "
                "qBittorrent instance -- the packaged evidence could not "
                "be read, so no classification could be made either way."
            ),
        )

    exact_entry = evidence.entry_for_application_version(version_string)
    if exact_entry is not None:
        return _exact_version_evidence_check(
            exact_entry, version_string, web_api_version
        )

    return _untested_version_evidence_check(evidence, version_string)


def _exact_version_evidence_check(
    exact_entry: QbitMatrixEntry,
    version_string: str,
    web_api_version: str | None,
) -> DoctorCheck:
    """Build COMPAT002 for a version that exactly matches a tested entry."""
    if web_api_version == exact_entry.expected_web_api_version:
        return DoctorCheck(
            code="COMPAT002",
            section="compatibility",
            status=CheckStatus.PASS,
            message=(
                f"Container integration tested against this exact "
                f"qBittorrent {version_string} and Web API "
                f"{web_api_version} version, on "
                f"{exact_entry.expected_architecture}. This says nothing "
                "about other architectures -- see docs/COMPATIBILITY.md."
            ),
        )

    observed_web_api_display = (
        web_api_version if web_api_version is not None else "unavailable"
    )
    return DoctorCheck(
        code="COMPAT002",
        section="compatibility",
        status=CheckStatus.WARNING,
        message=(
            f"qBittorrent {version_string} matches an exact "
            "container-integration-tested release, but the observed "
            f"Web API version ({observed_web_api_display}) differs from "
            f"tested evidence ({exact_entry.expected_web_api_version})."
        ),
        remediation=(
            "This is not a failure verdict -- only the application "
            "version, not this exact Web API version, has been "
            "container-integration tested. See docs/COMPATIBILITY.md."
        ),
    )


def _untested_version_evidence_check(
    evidence: CompatibilityEvidence, version_string: str
) -> DoctorCheck:
    """Build COMPAT002 for a version absent from the exact-tested entries."""
    oldest = evidence.oldest()
    newest = evidence.latest()

    try:
        observed = Version(version_string)
        oldest_version = Version(oldest.expected_version.removeprefix("v"))
        newest_version = Version(newest.expected_version.removeprefix("v"))
    except InvalidVersion:
        # Unreachable in practice: `version_string` is reconstructed from
        # `_VERSION_PATTERN`'s three captured integer groups, which
        # `packaging.version.Version` always accepts. Kept as an
        # explicit fail-closed branch rather than assuming.
        return DoctorCheck(
            code="COMPAT002",
            section="compatibility",
            status=CheckStatus.WARNING,
            message=f"qBittorrent version '{version_string}' could not be "
            "compared against tested evidence.",
        )

    oldest_display = oldest.expected_version.removeprefix("v")
    newest_display = newest.expected_version.removeprefix("v")

    if observed > newest_version:
        return DoctorCheck(
            code="COMPAT002",
            section="compatibility",
            status=CheckStatus.WARNING,
            message=(
                f"qBittorrent {version_string} is newer than the latest "
                f"container-tested evidence ({newest_display})."
            ),
            remediation=(
                "This does not mean qbit-ops is incompatible with this "
                "version -- it has simply not been container-integration "
                "tested yet. See docs/COMPATIBILITY.md."
            ),
        )

    if observed < oldest_version:
        return DoctorCheck(
            code="COMPAT002",
            section="compatibility",
            status=CheckStatus.WARNING,
            message=(
                f"qBittorrent {version_string} is older than the oldest "
                f"container-tested evidence ({oldest_display})."
            ),
            remediation=(
                "This does not mean qbit-ops is incompatible with this "
                "version solely because of its age -- it has simply not "
                "been container-integration tested. See "
                "docs/COMPATIBILITY.md."
            ),
        )

    return DoctorCheck(
        code="COMPAT002",
        section="compatibility",
        status=CheckStatus.PASS,
        message=(
            f"qBittorrent {version_string} is exact version not "
            f"container-integration tested (between tested evidence "
            f"{oldest_display} and {newest_display}); no incompatibility "
            "is known. See docs/COMPATIBILITY.md."
        ),
    )


def _capability_check(web_api_version: str | None) -> DoctorCheck:
    """Report whether the Web API version reaches the floors listed in
    `_REQUIRED_WEB_API_CAPABILITIES`.

    Separate from `COMPAT002`: backed by `qbittorrent-api`'s declared
    floors, not the Docker matrix.
    """
    if web_api_version is None:
        return DoctorCheck(
            code="COMPAT003",
            section="compatibility",
            status=CheckStatus.SKIPPED,
            message="Required Web API capabilities not checked: Web API "
            "version unavailable.",
        )

    try:
        observed = Version(web_api_version)
    except InvalidVersion:
        return DoctorCheck(
            code="COMPAT003",
            section="compatibility",
            status=CheckStatus.WARNING,
            message=(
                f"Web API version '{web_api_version}' has an unrecognized "
                "format; required-capability check could not run."
            ),
        )

    missing = [
        f"{capability} (requires Web API >= {floor})"
        for capability, floor in _REQUIRED_WEB_API_CAPABILITIES
        if observed < Version(floor)
    ]

    if missing:
        return DoctorCheck(
            code="COMPAT003",
            section="compatibility",
            status=CheckStatus.WARNING,
            message=(
                "Required capability missing at this Web API version: "
                + "; ".join(missing)
                + "."
            ),
            remediation=(
                "The corresponding qbit-ops command(s) would fail against "
                "this instance -- see docs/COMPATIBILITY.md."
            ),
        )

    return DoctorCheck(
        code="COMPAT003",
        section="compatibility",
        status=CheckStatus.PASS,
        message="All Web API capabilities qbit-ops relies on are "
        "available at this Web API version.",
    )


def _torrents_listing_check(
    *,
    client: Any | None,
    client_ok: bool,
    config: QbitConfig | None,
    synced: list[Any] | None,
) -> tuple[list[Any] | None, DoctorCheck]:
    """Build the torrent-listing runtime check. `synced` is the library when
    another check already read it: it is not asked for again."""
    if not client_ok or client is None:
        return (
            None,
            DoctorCheck(
                code="RUNTIME001",
                section="runtime",
                status=CheckStatus.SKIPPED,
                message="Torrent listing not checked: not connected.",
            ),
        )

    try:
        torrents = list(client.torrents_info()) if synced is None else synced
    except Exception as error:
        return (
            None,
            DoctorCheck(
                code="RUNTIME001",
                section="runtime",
                status=CheckStatus.FAIL,
                message="Failed to list torrents.",
                detail=_redact(error, config),
            ),
        )

    return (
        torrents,
        DoctorCheck(
            code="RUNTIME001",
            section="runtime",
            status=CheckStatus.PASS,
            message=f"{len(torrents)} torrent(s) listed.",
        ),
    )


def _transfer_info_check(
    *,
    client: Any | None,
    client_ok: bool,
    config: QbitConfig | None,
) -> DoctorCheck:
    """Build the transfer-info runtime check."""
    if not client_ok or client is None:
        return DoctorCheck(
            code="RUNTIME002",
            section="runtime",
            status=CheckStatus.SKIPPED,
            message="Transfer info not checked: not connected.",
        )

    try:
        client.transfer_info()
    except Exception as error:
        return DoctorCheck(
            code="RUNTIME002",
            section="runtime",
            status=CheckStatus.FAIL,
            message="Failed to read global transfer information.",
            detail=_redact(error, config),
        )

    return DoctorCheck(
        code="RUNTIME002",
        section="runtime",
        status=CheckStatus.PASS,
        message="Global transfer information is available.",
    )


def _torrent_states_check(torrents: list[Any] | None) -> DoctorCheck:
    """Build the torrent-state-vocabulary runtime check.

    Reuses `qbit_core.shared.torrent_states.classify_torrent_state` so
    the notion of an "unrecognized" torrent state can never diverge
    from `status`, which classifies its own torrents through the same
    function.
    """
    if torrents is None:
        return DoctorCheck(
            code="RUNTIME003",
            section="runtime",
            status=CheckStatus.SKIPPED,
            message="Torrent state vocabulary not checked: torrent "
            "listing unavailable.",
        )

    unknown_states: set[str] = set()
    for torrent in torrents:
        state = get_field_as_string(torrent, "state")
        if classify_torrent_state(state) == "unknown" and state != "":
            unknown_states.add(state)

    if unknown_states:
        state_list = ", ".join(sorted(unknown_states))
        return DoctorCheck(
            code="RUNTIME003",
            section="runtime",
            status=CheckStatus.WARNING,
            message=(
                f"Torrent state(s) not recognized by qbit-ops: {state_list}."
            ),
        )

    return DoctorCheck(
        code="RUNTIME003",
        section="runtime",
        status=CheckStatus.PASS,
        message="All torrent states are recognized.",
    )


def _engine_load_check(
    *,
    client: Any | None,
    config: QbitConfig | None,
    web_api_version: str | None,
) -> tuple[DoctorCheck | None, list[Any] | None]:
    """Report what `read_engine_load` reads, without judging it: no
    threshold is known. Also returns the torrents the same answer holds,
    `None` when they were not read.

    One `sync_maindata()` call. No check, without a call, before Web API
    2.16.0 or without a readable version: there is nothing to check.
    """
    if client is None:
        return None, None
    try:
        if Version(web_api_version or "") < Version("2.16.0"):
            return None, None
    except InvalidVersion:
        return None, None

    def _check(
        status: CheckStatus, message: str, detail: str | None = None
    ) -> DoctorCheck:
        return DoctorCheck(
            code="RUNTIME004",
            section="runtime",
            status=status,
            message=message,
            detail=detail,
        )

    failed = "Failed to read the engine load."
    try:
        # One attempt: the check reports the failure of the read it made.
        with send_once(client):
            maindata = client.sync_maindata()
        server_state = get_field(maindata, "server_state", None)
    except Exception as error:
        check = _check(CheckStatus.FAIL, failed, _redact(error, config))
        return check, None
    if not isinstance(server_state, Mapping):
        return _check(CheckStatus.FAIL, failed), None
    # Absent for an empty library.
    synced = get_field(maindata, "torrents", {})
    torrents = list(synced.values()) if isinstance(synced, Mapping) else None

    load = read_engine_load(server_state)
    values = []
    if load.queued_tracker_announces is not None:
        values.append(
            f"Tracker announces queued: {load.queued_tracker_announces}."
        )
    if load.request_latency_microseconds is not None:
        latency = load.request_latency_microseconds / 1000
        values.append(f"Disk read latency: {latency:.1f} ms.")
    if not values:
        check = _check(
            CheckStatus.SKIPPED, "qBittorrent reported no engine load."
        )
        return check, torrents
    return _check(CheckStatus.PASS, " ".join(values)), torrents


def _redact(error: Exception | None, config: QbitConfig | None) -> str | None:
    """Strip `user:password@` from URLs, then the configured password and
    API key, from a server error.

    Every check passes a server error through here before a `detail`.
    """
    if error is None:
        return None

    text = _URL_USERINFO_PATTERN.sub("://", failure_text(error))
    if config is not None:
        for secret in (config.password, config.api_key):
            if secret:
                text = text.replace(secret, "***")
    return text

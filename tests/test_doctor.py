"""Test the `doctor` domain model: collection, checks, and serialization."""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import qbit_core.features.doctor as doctor_module
import qbit_core.qbit.compatibility as compat_module
from qbit_core.config import QbitConfig
from qbit_core.features.doctor import (
    CheckStatus,
    ConnectionOutcome,
    DoctorCheck,
    collect_doctor_report,
    doctor_exit_code,
    doctor_report_to_csv_rows,
    doctor_report_to_json_dict,
)
from qbit_core.qbit.compatibility import (
    CompatibilityManifestError,
    load_compatibility_evidence,
)
from qbit_ops.cli.wording import with_cli_remediations
from tests.compatibility._captured_loader import load_captured_fixtures
from tests.support import (
    FakeQbitClient,
    all_imported_modules,
    make_config,
    make_torrent,
)

CLEAN_CONFIG = make_config(host="http://localhost:8080")
EMBEDDED_CREDENTIALS_CONFIG = make_config(
    host="http://admin:secret-password@localhost:8080"
)

EXPECTED_CHECK_ORDER = (
    "CFG001",
    "CFG002",
    "CFG003",
    "CFG004",
    "CONN001",
    "CONN002",
    "CONN003",
    "CONN004",
    "COMPAT001",
    "COMPAT002",
    "COMPAT003",
    "RUNTIME001",
    "RUNTIME002",
    "RUNTIME003",
)


_SWITCH = "QBITTORRENTAPI_DO_NOT_VERIFY_WEBUI_CERTIFICATE"
_BUNDLES = ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE")


def _healthy_client() -> FakeQbitClient:
    """Build a client that should produce an all-`pass` report."""
    return FakeQbitClient(
        torrents=[make_torrent(state="uploading")],
        qbittorrent_version="5.0.1",
        api_version="2.9.3",
    )


def _checks_by_code(report: Any) -> dict[str, Any]:
    return {check.code: check for check in report.checks}


def test_report_check_order_is_deterministic() -> None:
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=_healthy_client(),
    )

    assert tuple(check.code for check in report.checks) == EXPECTED_CHECK_ORDER


def test_all_pass_report_is_healthy() -> None:
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=_healthy_client(),
    )

    assert report.overall_status == CheckStatus.PASS
    # A skipped check here would mean a real check stopped running.
    assert all(check.status is CheckStatus.PASS for check in report.checks)
    assert doctor_exit_code(report.overall_status) == 0


def test_cfg001_names_the_configuration_source_when_known() -> None:
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=_healthy_client(),
        config_source=Path("/home/user/.config/qbit-ops/.env"),
    )

    cfg001 = _checks_by_code(report)["CFG001"]
    assert cfg001.status == CheckStatus.PASS
    assert "/home/user/.config/qbit-ops/.env" in cfg001.message


def test_cfg001_stays_generic_without_a_known_source() -> None:
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=_healthy_client(),
    )

    cfg001 = _checks_by_code(report)["CFG001"]
    assert cfg001.message == "Configuration loaded successfully."


def test_config_load_failure_skips_everything_downstream() -> None:
    report = collect_doctor_report(
        config=None,
        config_error=RuntimeError("Missing required environment variable(s)"),
        connection_outcome=None,
        connection_error=None,
        client=None,
    )

    checks = _checks_by_code(report)
    assert checks["CFG001"].status == CheckStatus.FAIL
    assert "Missing required" in (checks["CFG001"].detail or "")
    for code in EXPECTED_CHECK_ORDER[1:]:
        assert checks[code].status == CheckStatus.SKIPPED
    assert report.overall_status == CheckStatus.FAIL
    assert doctor_exit_code(report.overall_status) == 2


def test_missing_configuration_names_a_command_that_actually_exists() -> None:
    """`doctor` diagnoses, it never executes -- so naming the human
    gesture is its whole job. Asserted against the real command tree so
    a renamed or dropped `init` cannot leave the remediation pointing
    at nothing.
    """
    report = with_cli_remediations(
        collect_doctor_report(
            config=None,
            config_error=RuntimeError(
                "Missing required environment variable(s)"
            ),
            connection_outcome=None,
            connection_error=None,
            client=None,
        )
    )

    remediation = _checks_by_code(report)["CFG001"].remediation or ""
    named = [
        word.strip("'\"`.,")
        for word in remediation.split()
        if word.strip("'\"`.,") in _registered_root_command_names()
    ]
    assert "init" in named, remediation


def _registered_root_command_names() -> set[str]:
    from qbit_ops.cli.app import app

    names = set()
    for command in app.registered_commands:
        assert command.callback is not None
        names.add(command.name or command.callback.__name__.replace("_", "-"))
    return names


def test_malformed_host_fails_cfg002_but_still_checks_cfg003() -> None:
    config = make_config(host="not-a-url")
    report = collect_doctor_report(
        config=config,
        config_error=None,
        connection_outcome=ConnectionOutcome.CONNECTION_FAILED,
        connection_error=RuntimeError("boom"),
        client=None,
    )

    checks = _checks_by_code(report)
    assert checks["CFG001"].status == CheckStatus.PASS
    assert checks["CFG002"].status == CheckStatus.FAIL
    assert checks["CFG003"].status == CheckStatus.PASS


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (ConnectionOutcome.OK, CheckStatus.WARNING),
        (ConnectionOutcome.CONNECTION_FAILED, CheckStatus.FAIL),
    ],
)
def test_a_host_without_a_scheme_fails_cfg002_only_if_it_did_not_connect(
    outcome: ConnectionOutcome, expected: CheckStatus
) -> None:
    connected = outcome is ConnectionOutcome.OK
    report = collect_doctor_report(
        config=make_config(host="localhost:8080"),
        config_error=None,
        connection_outcome=outcome,
        connection_error=None if connected else RuntimeError("boom"),
        client=_healthy_client() if connected else None,
    )

    assert _checks_by_code(report)["CFG002"].status == expected


def test_embedded_credentials_in_host_warn() -> None:
    report = collect_doctor_report(
        config=EMBEDDED_CREDENTIALS_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=_healthy_client(),
    )

    checks = _checks_by_code(report)
    assert checks["CFG003"].status == CheckStatus.WARNING
    assert report.overall_status == CheckStatus.WARNING
    assert doctor_exit_code(report.overall_status) == 1


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("user:UNMISTAKABLE-pw@qbit.example", CheckStatus.WARNING),
        ("//user:UNMISTAKABLE-pw@qbit.example:8080", CheckStatus.WARNING),
        (
            "http://user:UNMISTAKABLE-pw@[fe80::1%eth0]:8080",
            CheckStatus.WARNING,
        ),
        ("https:user:UNMISTAKABLE-pw@qbit.example:1", CheckStatus.SKIPPED),
        ("http://user:UNMISTAKABLE/pw@qbit.example", CheckStatus.SKIPPED),
        ("http://user:UNMISTAKABLE-pw@[", CheckStatus.SKIPPED),
        # Userinfo in the authority warns, whether the address is shown (a
        # user named `http`) or not.
        (
            "http://user:UNMISTAKABLE-pw@qbit.example:8080/a@b",
            CheckStatus.WARNING,
        ),
        ("http://user:UNMISTAKABLE-pw@qbit.example:/", CheckStatus.WARNING),
        ("http://http:UNMISTAKABLE-pw@qbit.example", CheckStatus.WARNING),
        ("http://qbit.example/a@b", CheckStatus.SKIPPED),
        (
            "http://user:1/UNMISTAKABLE\uff20qbit.example",
            CheckStatus.SKIPPED,
        ),
    ],
)
def test_cfg003_never_passes_an_address_with_credentials_or_unread(
    host: str, expected: CheckStatus
) -> None:
    report = collect_doctor_report(
        config=make_config(host=host),
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=_healthy_client(),
    )

    check = _checks_by_code(report)["CFG003"]
    assert check.status == expected
    assert "UNMISTAKABLE" not in check.message


@pytest.mark.parametrize(
    ("overrides", "variable", "basic_is_sent"),
    [
        ({}, "QBIT_PASSWORD", True),
        (
            {"username": "", "password": "", "api_key": "qbt_fake"},
            "QBIT_API_KEY",
            False,
        ),
    ],
)
def test_cfg003_says_what_a_request_does_with_the_embedded_credentials(
    overrides: dict[str, str], variable: str, basic_is_sent: bool
) -> None:
    """With a password login the library sends them as Basic
    authentication; the API key takes their place."""
    report = collect_doctor_report(
        config=make_config(
            host="http://urluser:UNMISTAKABLE-pw@qbit.example", **overrides
        ),
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=_healthy_client(),
    )

    message = _checks_by_code(report)["CFG003"].message
    assert variable in message
    assert ("Basic" in message) == basic_is_sent
    assert "UNMISTAKABLE" not in message


def test_connection_failure_fails_conn001_and_skips_the_rest() -> None:
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.CONNECTION_FAILED,
        connection_error=RuntimeError("Unable to connect to qBittorrent."),
        client=None,
    )

    checks = _checks_by_code(report)
    assert checks["CONN001"].status == CheckStatus.FAIL
    assert checks["CONN002"].status == CheckStatus.SKIPPED
    for code in ("CONN003", "CONN004", "RUNTIME001", "RUNTIME002"):
        assert checks[code].status == CheckStatus.SKIPPED
    assert checks["COMPAT001"].status == CheckStatus.SKIPPED
    assert checks["COMPAT002"].status == CheckStatus.SKIPPED
    assert checks["COMPAT003"].status == CheckStatus.SKIPPED
    assert checks["RUNTIME003"].status == CheckStatus.SKIPPED
    assert report.overall_status == CheckStatus.FAIL


def test_authentication_failure_passes_reachability_but_fails_auth() -> None:
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.AUTHENTICATION_FAILED,
        connection_error=RuntimeError("Authentication to qBittorrent failed."),
        client=None,
    )

    checks = _checks_by_code(report)
    assert checks["CONN001"].status == CheckStatus.PASS
    assert checks["CONN002"].status == CheckStatus.FAIL
    for code in ("CONN003", "CONN004", "RUNTIME001", "RUNTIME002"):
        assert checks[code].status == CheckStatus.SKIPPED


def test_a_banned_address_is_told_apart_from_bad_credentials() -> None:
    def conn002(outcome: ConnectionOutcome) -> DoctorCheck:
        report = collect_doctor_report(
            config=CLEAN_CONFIG,
            config_error=None,
            connection_outcome=outcome,
            connection_error=RuntimeError("refused"),
            client=None,
        )
        return _checks_by_code(report)["CONN002"]

    banned = conn002(ConnectionOutcome.IP_BANNED)
    refused = conn002(ConnectionOutcome.AUTHENTICATION_FAILED)

    assert banned.status == refused.status == CheckStatus.FAIL
    assert banned.message != refused.message
    assert banned.remediation != refused.remediation


@pytest.mark.parametrize(
    ("config", "named", "not_named"),
    [
        (CLEAN_CONFIG, "QBIT_USER and QBIT_PASSWORD", "QBIT_API_KEY"),
        (QbitConfig("http://h:1", api_key="k"), "QBIT_API_KEY", "QBIT_USER"),
    ],
)
def test_the_remediation_names_the_variables_the_configuration_employs(
    config: QbitConfig, named: str, not_named: str
) -> None:
    for outcome in (
        ConnectionOutcome.AUTHENTICATION_FAILED,
        ConnectionOutcome.IP_BANNED,
    ):
        report = collect_doctor_report(
            config=config,
            config_error=None,
            connection_outcome=outcome,
            connection_error=RuntimeError("refused"),
            client=None,
        )

        remediation = _checks_by_code(report)["CONN002"].remediation or ""
        assert named in remediation
        if (
            outcome is ConnectionOutcome.IP_BANNED
            or not_named == "QBIT_API_KEY"
        ):
            assert not_named not in remediation


def test_a_refused_key_advises_the_password_for_an_old_server() -> None:
    config = QbitConfig("http://h:1", api_key="k")
    report = collect_doctor_report(
        config=config,
        config_error=None,
        connection_outcome=ConnectionOutcome.AUTHENTICATION_FAILED,
        connection_error=RuntimeError("refused"),
        client=None,
    )

    checks = _checks_by_code(report)
    remediation = checks["CONN002"].remediation or ""
    for named in ("QBIT_API_KEY", "5.2", "QBIT_USER", "QBIT_PASSWORD"):
        assert named in remediation
    assert "login attempt" not in checks["CONN001"].message
    assert "request" in checks["CONN001"].message


def test_a_password_that_is_refused_still_speaks_of_a_login_attempt() -> None:
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.AUTHENTICATION_FAILED,
        connection_error=RuntimeError("refused"),
        client=None,
    )

    assert "login attempt" in _checks_by_code(report)["CONN001"].message


@pytest.mark.parametrize(
    "qbit_version",
    ["nightly", "unknown", ""],
)
def test_unparsable_version_warns_and_skips_evidence_check(
    qbit_version: str,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(state="uploading")],
        qbittorrent_version=qbit_version,
    )
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=client,
    )

    checks = _checks_by_code(report)
    assert checks["COMPAT001"].status == CheckStatus.WARNING
    assert checks["COMPAT002"].status == CheckStatus.SKIPPED


def test_version_older_than_oldest_evidence_warns_not_fails() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(state="uploading")],
        qbittorrent_version="3.3.16",
    )
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=client,
    )

    checks = _checks_by_code(report)
    assert checks["COMPAT001"].status == CheckStatus.PASS
    assert checks["COMPAT002"].status == CheckStatus.WARNING
    assert "older than the oldest" in checks["COMPAT002"].message.lower()
    assert report.overall_status == CheckStatus.WARNING


_FORBIDDEN_SUPPORT_CLAIMS = (
    "is supported",
    "validated against qbittorrent 4.x and 5.x",
    "compatible with 4.6",
    "compatible with 4.6–5.2",
)


@pytest.mark.parametrize("qbit_version", ["4.6.7", "5.2.3", "5.9.0"])
def test_compat002_never_uses_forbidden_support_wording(
    qbit_version: str,
) -> None:
    """`doctor` must never tell a user their exact major version is
    `supported`, nor generalize the Docker matrix's exact-version
    evidence into a 4.x/5.x major-version claim -- only the matrix
    manifest (docs/COMPATIBILITY.md) may claim exact-version evidence."""
    client = FakeQbitClient(
        torrents=[make_torrent(state="uploading")],
        qbittorrent_version=qbit_version,
    )
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=client,
    )

    check = _checks_by_code(report)["COMPAT002"]
    rendered = " ".join(
        filter(None, [check.message, check.remediation])
    ).lower()
    for forbidden in _FORBIDDEN_SUPPORT_CLAIMS:
        assert forbidden not in rendered, (
            f"COMPAT002 rendered {forbidden!r} for version {qbit_version}: "
            f"{rendered!r}"
        )


def test_compat002_exact_match_cites_container_integration_tested() -> None:
    """Matrix-aware wording: an exact application-version AND exact
    Web API match reports 'container integration tested', on the
    evidenced architecture, without claiming other architectures are
    incompatible."""
    client = FakeQbitClient(
        torrents=[make_torrent(state="uploading")],
        qbittorrent_version="5.2.3",
        api_version="2.15.1",
    )
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=client,
    )

    check = _checks_by_code(report)["COMPAT002"]
    assert check.status == CheckStatus.PASS
    message = check.message.lower()
    assert "container integration tested" in message
    assert "5.2.3" in message
    assert "2.15.1" in message
    assert "amd64" in message
    assert "docs/compatibility.md" in message


def test_unknown_torrent_states_warn() -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(state="uploading"),
            make_torrent(hash="b" * 40, state="totallyNewState"),
        ]
    )
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=client,
    )

    checks = _checks_by_code(report)
    assert checks["RUNTIME003"].status == CheckStatus.WARNING
    assert "totallyNewState" in checks["RUNTIME003"].message


def test_api_call_failures_are_independent() -> None:
    """A failing torrent-listing call must not prevent transfer info from
    succeeding, and vice versa."""

    class _PartiallyBrokenClient(FakeQbitClient):
        def torrents_info(self) -> list[dict[str, Any]]:
            raise RuntimeError("torrents_info exploded")

    client = _PartiallyBrokenClient(qbittorrent_version="5.0.1")
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=client,
    )

    checks = _checks_by_code(report)
    assert checks["RUNTIME001"].status == CheckStatus.FAIL
    assert checks["RUNTIME002"].status == CheckStatus.PASS
    assert checks["CONN003"].status == CheckStatus.PASS
    assert checks["CONN004"].status == CheckStatus.PASS
    assert checks["RUNTIME003"].status == CheckStatus.SKIPPED


def test_client_creation_and_bounded_calls() -> None:
    """At most one call each to app_version, app_web_api_version,
    transfer_info, and torrents_info -- never a per-torrent call."""
    client = FakeQbitClient(
        torrents=[make_torrent(state="uploading") for _ in range(5)],
    )
    collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=client,
    )

    assert client.app_version_calls == 1
    assert client.app_web_api_version_calls == 1
    assert client.transfer_info_calls == 1
    assert client.torrents_info_calls == 1
    assert client.torrents_trackers_calls == 0


def _engine_load_report(client: FakeQbitClient) -> Any:
    return collect_doctor_report(
        config=EMBEDDED_CREDENTIALS_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=client,
    )


@pytest.mark.parametrize(
    ("api_version", "served", "status", "reads"),
    [
        ("2.15.2", {"request_latency": 12500}, None, 0),
        ("unreadable", {"request_latency": 12500}, None, 0),
        ("2.16.0", {"request_latency": 12500}, CheckStatus.PASS, 1),
        ("2.16.2", {"queued_tracker_announces": 0}, CheckStatus.PASS, 1),
        ("2.16.0", {}, CheckStatus.SKIPPED, 1),
    ],
    ids=["before", "no-version", "latency", "queue", "unreported"],
)
def test_the_engine_load_is_read_from_web_api_2_16(
    api_version: str,
    served: dict[str, Any],
    status: CheckStatus | None,
    reads: int,
) -> None:
    client = FakeQbitClient(api_version=api_version)
    client.engine_load = served

    check = _checks_by_code(_engine_load_report(client)).get("RUNTIME004")

    assert (check.status if check else None) == status
    assert client.sync_maindata_calls == reads


def test_the_engine_load_check_shows_both_values() -> None:
    client = FakeQbitClient(api_version="2.16.0")
    client.engine_load = {
        "queued_tracker_announces": 37,
        "request_latency": 12500,
    }

    message = _checks_by_code(_engine_load_report(client))["RUNTIME004"].message

    assert "37" in message and "12.5 ms" in message


@pytest.mark.parametrize(
    "answer",
    [RuntimeError("refused for secret-password"), "<html>proxy</html>", {}],
    ids=["refused", "not-json", "no-server-state"],
)
def test_an_unread_engine_load_fails_the_check(answer: Any) -> None:
    client = FakeQbitClient(api_version="2.16.0")

    def _sync(rid: str | int = 0) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    client.sync_maindata = _sync

    report = _engine_load_report(client)
    check = _checks_by_code(report)["RUNTIME004"]

    assert check.status == CheckStatus.FAIL
    assert "secret-password" not in (check.detail or "")
    assert doctor_exit_code(report.overall_status) == 2
    # The library it would have given is read from the listing.
    assert client.torrents_info_calls == 1


def test_the_torrents_of_the_engine_load_answer_are_checked() -> None:
    client = FakeQbitClient(
        api_version="2.16.0",
        torrents=[make_torrent(state="unheard-of")],
    )

    checks = _checks_by_code(_engine_load_report(client))

    assert client.torrents_info_calls == 0
    assert checks["RUNTIME001"].status == CheckStatus.PASS
    assert "unheard-of" in checks["RUNTIME003"].message


def test_connection_error_detail_redacts_embedded_password() -> None:
    report = collect_doctor_report(
        config=EMBEDDED_CREDENTIALS_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.CONNECTION_FAILED,
        connection_error=RuntimeError(
            "Unable to connect to qBittorrent at "
            "http://admin:secret-password@localhost:8080."
        ),
        client=None,
    )

    checks = _checks_by_code(report)
    detail = checks["CONN001"].detail or ""
    assert "secret-password" not in detail


def test_password_replacement_redacts_bare_password_too() -> None:
    report = collect_doctor_report(
        config=EMBEDDED_CREDENTIALS_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.AUTHENTICATION_FAILED,
        connection_error=RuntimeError(
            "Login rejected for password 'secret-password'."
        ),
        client=None,
    )

    checks = _checks_by_code(report)
    detail = checks["CONN002"].detail or ""
    assert "secret-password" not in detail
    assert "***" in detail


def test_no_secret_anywhere_in_json_or_csv_serialization() -> None:
    report = collect_doctor_report(
        config=EMBEDDED_CREDENTIALS_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.CONNECTION_FAILED,
        connection_error=RuntimeError(
            "Unable to connect to qBittorrent at "
            "http://admin:secret-password@localhost:8080."
        ),
        client=None,
    )

    json_dict = doctor_report_to_json_dict(report)
    assert "secret-password" not in str(json_dict)

    csv_rows = doctor_report_to_csv_rows(report)
    assert "secret-password" not in str(csv_rows)


_DOCTOR_KEY = "qbt_" + "doctor" + "-key-" + "0123456789"


def _key_report(
    error: Exception | None = None, ignored: tuple[str, ...] = ()
) -> Any:
    return collect_doctor_report(
        config=QbitConfig(host="http://localhost:8080", api_key=_DOCTOR_KEY),
        config_error=None,
        connection_outcome=(
            ConnectionOutcome.OK
            if error is None
            else ConnectionOutcome.CONNECTION_FAILED
        ),
        connection_error=error,
        client=_healthy_client() if error is None else None,
        ignored_credentials=ignored,
    )


def test_cfg004_says_which_method_authenticates() -> None:
    by_password = _checks_by_code(
        collect_doctor_report(
            config=CLEAN_CONFIG,
            config_error=None,
            connection_outcome=ConnectionOutcome.OK,
            connection_error=None,
            client=_healthy_client(),
        )
    )["CFG004"]
    by_key = _checks_by_code(_key_report())["CFG004"]

    assert by_password.status == by_key.status == CheckStatus.PASS
    assert "username and password" in by_password.message
    assert "QBIT_USER" in by_password.message
    assert "API key" in by_key.message
    assert "QBIT_API_KEY" in by_key.message


def test_cfg004_says_the_other_method_is_ignored_when_both_are_set() -> None:
    message = _checks_by_code(
        _key_report(ignored=("QBIT_USER", "QBIT_PASSWORD"))
    )["CFG004"].message

    assert "QBIT_USER and QBIT_PASSWORD are set and ignored" in message
    assert "ignored" not in _checks_by_code(_key_report())["CFG004"].message


@pytest.mark.parametrize("from_environment", [False, True])
@pytest.mark.parametrize(
    ("settings", "warns"),
    [
        ({}, False),
        ({_SWITCH: "0"}, False),
        ({_SWITCH: "yes"}, True),
        ({f"PYTHON_{_SWITCH}": "1"}, True),
        # `requests` checks against the bundle all the same.
        ({_SWITCH: "1", "REQUESTS_CA_BUNDLE": "/ca.pem"}, False),
    ],
)
def test_cfg006_warns_when_the_certificate_is_not_checked(
    monkeypatch: pytest.MonkeyPatch,
    settings: dict[str, str],
    warns: bool,
    from_environment: bool,
) -> None:
    for name in (_SWITCH, f"PYTHON_{_SWITCH}", *_BUNDLES):
        monkeypatch.delenv(name, raising=False)
    config = replace(CLEAN_CONFIG, network=settings)
    if from_environment:
        config = CLEAN_CONFIG
        for name, value in settings.items():
            monkeypatch.setenv(name, value)

    report = collect_doctor_report(
        config=config,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=_healthy_client(),
    )

    check = _checks_by_code(report).get("CFG006")
    assert (check is not None) is warns
    if check is not None:
        assert check.status == report.overall_status == CheckStatus.WARNING
        assert f"({next(iter(settings))})" in check.message


def test_the_api_key_appears_in_no_doctor_output_even_inside_an_error() -> None:
    report = _key_report(
        error=RuntimeError(f"Request refused with key {_DOCTOR_KEY}."),
        ignored=("QBIT_USER",),
    )

    rendered = str(report) + str(doctor_report_to_json_dict(report))
    rendered += str(doctor_report_to_csv_rows(report))
    assert _DOCTOR_KEY not in rendered
    assert "***" in (_checks_by_code(report)["CONN001"].detail or "")


def test_overall_status_ignores_skipped_severity() -> None:
    report = collect_doctor_report(
        # A host that cannot be read leaves CFG003 without a verdict.
        config=make_config(host="http://qbit.example/a@b"),
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=_healthy_client(),
    )

    skipped = {c.code for c in report.checks if c.status is CheckStatus.SKIPPED}
    assert skipped == {"CFG003"}
    assert report.overall_status == CheckStatus.PASS


def test_json_dict_shape() -> None:
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=_healthy_client(),
    )

    payload = doctor_report_to_json_dict(report)
    assert payload["schema_version"] == "1"
    assert payload["overall_status"] == "pass"
    assert isinstance(payload["checks"], list)
    assert payload["checks"][0]["code"] == "CFG001"
    assert set(payload["checks"][0]) == {
        "code",
        "section",
        "status",
        "message",
        "detail",
        "remediation",
    }


def test_csv_rows_shape() -> None:
    report = collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=_healthy_client(),
    )

    rows = doctor_report_to_csv_rows(report)
    assert rows[0][:3] == ("configuration", "CFG001", "pass")
    assert all(len(row) == 6 for row in rows)


# --- Matrix-aware compatibility evidence (COMPAT002/COMPAT003) -----------


def _report_for(qbit_version: str, api_version: str = "2.9.3") -> Any:
    client = FakeQbitClient(
        torrents=[make_torrent(state="uploading")],
        qbittorrent_version=qbit_version,
        api_version=api_version,
    )
    return collect_doctor_report(
        config=CLEAN_CONFIG,
        config_error=None,
        connection_outcome=ConnectionOutcome.OK,
        connection_error=None,
        client=client,
    )


_ALL_EXACT_MATRIX_ENTRIES = tuple(load_compatibility_evidence().entries)


@pytest.mark.parametrize(
    "entry",
    _ALL_EXACT_MATRIX_ENTRIES,
    ids=[entry.id for entry in _ALL_EXACT_MATRIX_ENTRIES],
)
def test_every_exact_matrix_entry_matches_pass(entry: Any) -> None:
    """Reads the manifest through the loader, never a duplicated inline
    list of versions."""
    version_string = entry.expected_version.removeprefix("v")
    report = _report_for(
        version_string, api_version=entry.expected_web_api_version
    )

    check = _checks_by_code(report)["COMPAT002"]
    assert check.status == CheckStatus.PASS
    message = check.message.lower()
    assert "container integration tested" in message
    assert version_string in message
    assert entry.expected_web_api_version in message
    assert entry.expected_architecture in message


@pytest.mark.parametrize(
    "entry",
    _ALL_EXACT_MATRIX_ENTRIES,
    ids=[entry.id for entry in _ALL_EXACT_MATRIX_ENTRIES],
)
def test_every_matrix_entry_matches_pass_using_captured_fixture_values(
    entry: Any,
) -> None:
    """Drives `collect_doctor_report` with the *real* values a container
    returned (`tests/compatibility/fixtures/captured-container/`), not
    the manifest's own `expected_*` strings, proving the exact-match
    comparison holds against production-shaped payloads."""
    fixtures_by_name = {
        fixture.name: fixture for fixture in load_captured_fixtures(entry.id)
    }
    observed_app_version = fixtures_by_name["app_version"].payload
    observed_web_api_version = fixtures_by_name["app_web_api_version"].payload

    report = _report_for(
        observed_app_version, api_version=observed_web_api_version
    )

    check = _checks_by_code(report)["COMPAT002"]
    assert check.status == CheckStatus.PASS, check
    assert "container integration tested" in check.message.lower()


def test_exact_application_version_with_mismatched_web_api_warns() -> None:

    report = _report_for("5.2.3", api_version="2.11.4")  # expects 2.15.1

    check = _checks_by_code(report)["COMPAT002"]
    assert check.status == CheckStatus.WARNING
    message = check.message.lower()
    assert "differs from" in message
    assert "unsupported" not in message
    assert "incompatible" not in message


def test_untested_patch_version_between_entries_is_neutral_pass() -> None:
    """A version strictly between two exact tested entries, but itself
    untested, is a neutral PASS -- never inferred support for the
    intervening range."""
    report = _report_for("5.0.5")  # between qbit-5.0.0 and qbit-5.1.4

    check = _checks_by_code(report)["COMPAT002"]
    assert check.status == CheckStatus.PASS
    message = check.message.lower()
    assert "not container-integration tested" in message
    assert "no incompatibility" in message
    assert "4.6.7" in message
    assert "5.3.2" in message


def test_version_newer_than_the_latest_tested_warns() -> None:

    report = _report_for("6.0.0")

    check = _checks_by_code(report)["COMPAT002"]
    assert check.status == CheckStatus.WARNING
    message = check.message.lower()
    assert "newer than the latest" in message
    assert "5.3.2" in message
    assert "incompatible" not in message
    assert "unsupported" not in message


def test_version_older_than_4_6_7_warns() -> None:

    report = _report_for("4.0.0")

    check = _checks_by_code(report)["COMPAT002"]
    assert check.status == CheckStatus.WARNING
    message = check.message.lower()
    assert "older than the oldest" in message
    assert "4.6.7" in message


def test_malformed_application_version_skips_evidence_check() -> None:

    report = _report_for("not-a-real-version")

    checks = _checks_by_code(report)
    assert checks["COMPAT001"].status == CheckStatus.WARNING
    assert checks["COMPAT002"].status == CheckStatus.SKIPPED


def test_malformed_web_api_version_warns_capability_without_crashing() -> None:

    report = _report_for("5.2.3", api_version="not-a-real-version")

    check = _checks_by_code(report)["COMPAT003"]
    assert check.status == CheckStatus.WARNING
    assert "unrecognized format" in check.message.lower()


def test_missing_packaged_evidence_warns_without_crashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    def _raise_missing() -> Any:
        raise CompatibilityManifestError("simulated missing package data")

    monkeypatch.setattr(
        doctor_module, "load_compatibility_evidence", _raise_missing
    )
    report = _report_for("5.2.3")

    check = _checks_by_code(report)["COMPAT002"]
    assert check.status == CheckStatus.WARNING
    assert "manifest unavailable" in check.message.lower()
    assert "incompatible" not in check.message.lower()


def test_empty_packaged_evidence_warns_without_crashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty packaged manifest (the loader's own fail-closed error)
    gets the same WARNING contract as any other manifest error."""

    def _raise_empty() -> Any:
        raise CompatibilityManifestError(
            "compatibility manifest declares zero matrix entries"
        )

    monkeypatch.setattr(
        doctor_module, "load_compatibility_evidence", _raise_empty
    )
    report = _report_for("5.2.3")

    check = _checks_by_code(report)["COMPAT002"]
    assert check.status == CheckStatus.WARNING
    assert "zero matrix entries" in (check.detail or "")


def test_unparseable_packaged_manifest_warns_without_crashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end through the real loader (unlike the two tests above,
    which inject an already-built `CompatibilityManifestError`): a
    manifest entry that isn't a table raises `TypeError`, not
    `KeyError`, deep inside `parse_manifest_text()`. `doctor` must still
    render `WARNING`, not crash on an exception type its `except
    CompatibilityManifestError` doesn't name."""
    monkeypatch.setattr(
        compat_module,
        "_read_packaged_manifest_text",
        lambda: 'entry = ["oops"]',
    )
    report = _report_for("5.2.3")

    check = _checks_by_code(report)["COMPAT002"]
    assert check.status == CheckStatus.WARNING
    assert "manifest unavailable" in check.message.lower()


@pytest.mark.parametrize(
    "qbit_version,api_version",
    [
        ("4.6.7", "2.9.3"),
        ("5.0.0", "2.11.2"),
        ("5.1.4", "2.11.4"),
        ("5.2.3", "2.15.1"),
        ("5.9.0", "2.9.3"),
        ("4.0.0", "2.9.3"),
        ("5.0.5", "2.9.3"),
    ],
)
def test_compat002_never_uses_broad_or_absent_support_wording(
    qbit_version: str, api_version: str
) -> None:
    """Checked for both COMPAT002 and COMPAT003, since either could
    reintroduce blanket "supported" wording."""
    report = _report_for(qbit_version, api_version=api_version)
    checks = _checks_by_code(report)

    for code in ("COMPAT002", "COMPAT003"):
        check = checks[code]
        rendered = " ".join(
            filter(None, [check.message, check.remediation])
        ).lower()
        for forbidden in _FORBIDDEN_SUPPORT_CLAIMS:
            assert forbidden not in rendered, (
                code,
                qbit_version,
                forbidden,
                rendered,
            )
        assert "unsupported" not in rendered, (code, qbit_version, rendered)


def test_json_schema_is_stable_with_new_checks() -> None:

    report = _report_for("5.0.5")
    payload = doctor_report_to_json_dict(report)

    assert payload["schema_version"] == "1"
    assert isinstance(payload["checks"], list)
    codes = [check["code"] for check in payload["checks"]]
    assert "COMPAT002" in codes
    assert "COMPAT003" in codes
    for check in payload["checks"]:
        assert set(check) == {
            "code",
            "section",
            "status",
            "message",
            "detail",
            "remediation",
        }


def test_csv_rows_are_stable_with_new_checks() -> None:

    report = _report_for("5.0.5")
    rows = doctor_report_to_csv_rows(report)

    assert all(len(row) == 6 for row in rows)
    codes = [row[1] for row in rows]
    assert "COMPAT002" in codes
    assert "COMPAT003" in codes


def test_compatibility_checks_perform_no_network_or_docker_access() -> None:
    """`doctor`'s compatibility checks never import networking or Docker
    machinery -- only the packaged evidence loader and
    `packaging.version`. `urllib.parse` is allowed (pure string parsing
    for CFG002's URL-shape check, no I/O); only the network-performing
    `urllib.request` submodule is forbidden. `doctor` must also never
    import from `tests/`."""
    import inspect

    imported_full_names = all_imported_modules(inspect.getsource(doctor_module))

    forbidden_prefixes = (
        "socket",
        "urllib.request",
        "requests",
        "docker",
        "http.client",
        "tests",
    )
    offenders = {
        name
        for name in imported_full_names
        if any(
            name == prefix or name.startswith(prefix + ".")
            for prefix in forbidden_prefixes
        )
    }
    assert not offenders, imported_full_names


def test_doctor_never_hardcodes_a_second_copy_of_the_matrix_versions() -> None:
    """The evidence classification must be computed from
    `load_compatibility_evidence()` at runtime, never a second embedded
    list qbit-ops's own tests can drift from without noticing."""
    import inspect

    source = inspect.getsource(doctor_module)
    evidence = load_compatibility_evidence()
    hardcoded_version_literals = [
        f'"{entry.expected_version.removeprefix("v")}"'
        for entry in evidence.entries
    ]
    offenders = [
        literal for literal in hardcoded_version_literals if literal in source
    ]
    assert not offenders, offenders


def test_untested_version_pass_is_distinct_from_capability_absence() -> None:
    """Evidence absence (COMPAT002, neutral) and real capability absence
    (COMPAT003, a warning) are genuinely separate concerns."""
    report = _report_for("5.0.5", api_version="1.9.0")

    checks = _checks_by_code(report)
    assert checks["COMPAT002"].status == CheckStatus.PASS
    assert checks["COMPAT003"].status == CheckStatus.WARNING
    assert "required capability missing" in checks["COMPAT003"].message.lower()

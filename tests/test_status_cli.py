"""Test the `qbit-ops status` command end to end via the CLI."""

import csv
import io
import json
import logging
import re
import threading
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi
from typer.testing import CliRunner

from qbit_core.errors import (
    QbitAuthenticationError,
    QbitBannedError,
    QbitConnectionError,
)
from qbit_ops.cli.app import app
from qbit_ops.cli.commands import status as status_command
from qbit_ops.cli.commands.status import BAR_REQUEST_TIMEOUT_SECONDS
from qbit_ops.cli.exit_codes import ExitCode, StatusExitCode
from qbit_ops.config import (
    APP_ENV_FILE_VARIABLE,
    ConfigError,
    _forget_project_env_history,
)
from tests.support import FakeQbitClient, make_config, make_torrent

ANSI_ESCAPE_PATTERN = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")


def test_status_exits_healthy_for_a_clean_instance(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash="a", state="uploading", progress=1.0)],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["status"])

    assert result.exit_code == StatusExitCode.HEALTHY


def test_status_table_shows_aggregate_counts(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="a", state="downloading", progress=0.2),
            make_torrent(hash="b", state="uploading", progress=1.0),
            make_torrent(hash="c", state="uploading", progress=1.0),
        ],
        download_speed=1024,
        upload_speed=2048,
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["status"])

    assert result.exit_code == StatusExitCode.HEALTHY
    assert "healthy" in result.stdout
    assert "Total" in result.stdout and "3" in result.stdout
    assert "Downloading" in result.stdout
    assert "Seeding" in result.stdout
    assert "1.0 KiB/s" in result.stdout
    assert "2.0 KiB/s" in result.stdout


def test_status_reports_warning_for_stalled_torrents(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    torrents = [make_torrent(hash="a", state="stalledDL")]
    configure_qbit_backend(client=FakeQbitClient(torrents=torrents))

    result = runner.invoke(app, ["status"])

    assert result.exit_code == StatusExitCode.WARNING
    assert "warning" in result.stdout


def test_status_exits_healthy_when_all_stalled_are_locally_completed(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    """The public rupture this feature introduces: a `stalledUP` torrent
    with `downloaded == 0` and `progress == 1` needs no action, so a
    library made only of such torrents must report `healthy` and exit
    `0` -- `status` used to exit `1` on every stalled torrent."""
    torrents = [
        make_torrent(hash="a", state="stalledUP", progress=1.0, downloaded=0)
    ]
    configure_qbit_backend(client=FakeQbitClient(torrents=torrents))

    result = runner.invoke(app, ["status"])

    assert result.exit_code == StatusExitCode.HEALTHY
    assert "healthy" in result.stdout


def test_status_reports_critical_for_errored_torrents(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(torrents=[make_torrent(hash="a", state="error")])
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["status"])

    assert result.exit_code == StatusExitCode.CRITICAL
    assert "critical" in result.stdout


def test_status_reports_unavailable_on_authentication_failure(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(
        client_error=QbitAuthenticationError(
            "Authentication to qBittorrent failed."
        ),
    )

    result = runner.invoke(app, ["status"])

    assert result.exit_code == StatusExitCode.UNAVAILABLE
    assert "unavailable" in result.stdout
    assert "Authentication to qBittorrent failed." in result.stderr


@pytest.mark.parametrize(
    ("backend", "expected_code"),
    [
        (
            {"client_error": QbitAuthenticationError("Login refused.")},
            StatusExitCode.UNAVAILABLE,
        ),
        # An instance that cannot be reached is not a usage error.
        (
            {"client_error": QbitConnectionError("Login refused.")},
            StatusExitCode.UNAVAILABLE,
        ),
        (
            {"config_error": ConfigError("Login refused.")},
            StatusExitCode.INVALID_USAGE,
        ),
    ],
)
@pytest.mark.parametrize(
    ("output_format", "in_the_report"),
    [("table", 0), ("json", 1), ("csv", 1)],
)
def test_status_names_a_failure_once(
    runner: CliRunner,
    configure_qbit_backend,
    backend: dict[str, Exception],
    expected_code: StatusExitCode,
    output_format: str,
    in_the_report: int,
) -> None:
    configure_qbit_backend(**backend)

    result = runner.invoke(app, ["status", "--format", output_format])

    assert result.exit_code == expected_code
    assert result.stderr.count("Login refused.") == 1
    assert result.stdout.count("Login refused.") == in_the_report


def test_status_without_a_connection_measures_nothing(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client_error=QbitAuthenticationError("Refused."))

    payload = json.loads(
        runner.invoke(app, ["status", "--format", "json"]).stdout
    )
    csv_text = runner.invoke(app, ["status", "--format", "csv"]).stdout
    table = runner.invoke(app, ["status"]).stdout

    assert set(payload["transfers"]) == {
        "total",
        "downloading",
        "seeding",
        "completed",
        "stalled",
        "checking",
        "errored",
        "unknown",
    }
    assert set(payload["rates"]) == {
        "download_bytes_per_second",
        "upload_bytes_per_second",
    }
    assert set(payload["transfers"].values()) == {None}
    assert set(payload["rates"].values()) == {None}
    measures = [
        value
        for section, _key, value in csv.reader(io.StringIO(csv_text))
        if section in ("transfers", "rates")
    ]
    assert measures == [""] * 10
    rows = dict(
        line.split()[:2]
        for line in table.splitlines()
        if len(line.split()) >= 2
    )
    for label in ("Total", "Seeding", "Errors", "Download", "Upload"):
        assert rows[label] == "unavailable"


def test_status_keeps_a_measured_zero(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=[], free_space=0))

    payload = json.loads(
        runner.invoke(app, ["status", "--format", "json"]).stdout
    )
    table = runner.invoke(app, ["status"]).stdout

    assert set(payload["transfers"].values()) == {0}
    assert set(payload["rates"].values()) == {0}
    assert payload["disks"] == [
        {"save_path": "/data", "free_bytes": 0, "over_limit": False}
    ]
    assert "unavailable" not in table


@pytest.mark.parametrize(
    ("served", "figure", "cell"),
    [
        (3072, 3072, "3.0 KiB"),
        (0, 0, "0 B"),
        (-1, None, "unavailable"),
        (None, None, "unavailable"),
    ],
    ids=["listed", "zero", "negative", "absent"],
)
def test_status_reads_the_session_wasted_figure(
    runner: CliRunner,
    configure_qbit_backend,
    served: int | None,
    figure: int | None,
    cell: str,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(session_wasted=served))

    payload = json.loads(
        runner.invoke(app, ["status", "--format", "json"]).stdout
    )
    rows = runner.invoke(app, ["status", "--format", "csv"]).stdout.splitlines()
    table = runner.invoke(app, ["status"]).stdout

    assert payload["session"] == {"total_wasted_session": figure}
    expected = "" if figure is None else str(figure)
    assert f"session,total_wasted_session,{expected}" in rows
    row = next(x for x in table.splitlines() if "Wasted this session" in x)
    assert row.strip(" │").split("session", 1)[1].strip(" │") == cell


@pytest.mark.parametrize(
    ("served", "queued", "latency", "cells"),
    [
        (
            {"queued_tracker_announces": 3, "request_latency": 12500},
            3,
            12500,
            ["3", "12.5 ms"],
        ),
        (
            {"queued_tracker_announces": 0, "request_latency": 0},
            0,
            0,
            ["0", "0.0 ms"],
        ),
        (
            {"queued_tracker_announces": -1, "request_latency": "x"},
            None,
            None,
            [],
        ),
        ({}, None, None, []),
    ],
    ids=["measured", "zero", "unreadable", "older-server"],
)
def test_status_reports_the_engine_load(
    runner: CliRunner,
    configure_qbit_backend,
    served: dict[str, Any],
    queued: int | None,
    latency: int | None,
    cells: list[str],
) -> None:
    client = FakeQbitClient()
    client.engine_load = served
    configure_qbit_backend(client=client)

    payload = json.loads(
        runner.invoke(app, ["status", "--format", "json"]).stdout
    )
    rows = runner.invoke(app, ["status", "--format", "csv"]).stdout.splitlines()
    table = runner.invoke(app, ["status"]).stdout

    assert payload["load"] == {
        "queued_tracker_announces": queued,
        "request_latency_microseconds": latency,
    }
    for name, value in payload["load"].items():
        assert f"load,{name},{'' if value is None else value}" in rows
    shown = [
        found[1].strip(" │")
        for line in table.splitlines()
        if (found := re.search(r"(?:announces queued|read latency)(.*)", line))
    ]
    assert shown == cells


def test_status_quiet_emits_no_stdout_when_healthy(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=[]))

    result = runner.invoke(app, ["status", "--quiet"])

    assert result.exit_code == StatusExitCode.HEALTHY
    assert result.stdout == ""


def test_status_quiet_emits_no_stdout_when_warning(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    torrents = [make_torrent(hash="a", state="stalledDL")]
    configure_qbit_backend(client=FakeQbitClient(torrents=torrents))

    result = runner.invoke(app, ["status", "--quiet"])

    assert result.exit_code == StatusExitCode.WARNING
    assert result.stdout == ""


def test_status_quiet_emits_no_stdout_when_critical(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(torrents=[make_torrent(hash="a", state="error")]),
    )

    result = runner.invoke(app, ["status", "--quiet"])

    assert result.exit_code == StatusExitCode.CRITICAL
    assert result.stdout == ""


def test_status_quiet_creates_client_exactly_once(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    """`_create_qbit_client()` never shows a connection spinner or banner,
    so there is no `quiet` flag left to assert on; this instead pins
    down the call count itself.
    """
    calls = configure_qbit_backend(client=FakeQbitClient(torrents=[]))

    result = runner.invoke(app, ["status", "--quiet"])

    assert result.exit_code == StatusExitCode.HEALTHY
    assert calls == [{"config": make_config()}]


def test_status_errors_stay_visible_on_stderr_even_when_quiet(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    """A connection/configuration error must still emit a concise message
    on stderr even when `--quiet` is set.
    """
    configure_qbit_backend(
        client_error=QbitAuthenticationError("Authentication failed."),
    )

    result = runner.invoke(app, ["status", "--quiet"])

    assert result.exit_code == StatusExitCode.UNAVAILABLE
    assert result.stdout == ""
    assert "Authentication failed." in result.stderr


def test_status_quiet_rejects_an_explicit_non_default_format(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=[]))

    result = runner.invoke(app, ["status", "--quiet", "--format", "json"])

    assert result.exit_code == StatusExitCode.INVALID_USAGE
    assert result.stdout == ""


def test_status_json_is_valid_and_matches_the_schema(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    torrents = [make_torrent(hash="a", state="stalledDL")]
    configure_qbit_backend(client=FakeQbitClient(torrents=torrents))

    result = runner.invoke(app, ["status", "--format", "json"])

    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "1"
    assert payload["health"] == "warning"
    assert "connection" in payload
    assert "transfers" in payload
    assert "rates" in payload
    assert "alerts" in payload


def test_status_json_output_contains_no_ansi_escape_sequences(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=[]))

    result = runner.invoke(app, ["status", "--format", "json"])

    assert ANSI_ESCAPE_PATTERN.search(result.stdout) is None


def test_status_jsonl_emits_exactly_one_json_object(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=[]))

    result = runner.invoke(app, ["status", "--format", "jsonl"])

    lines = result.stdout.splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["schema_version"] == "1"


def test_status_csv_has_a_stable_header_and_numeric_values(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash="a", state="downloading")],
            download_speed=13_002_342,
        ),
    )

    result = runner.invoke(app, ["status", "--format", "csv"])

    reader = csv.reader(io.StringIO(result.stdout))
    rows = list(reader)
    assert rows[0] == ["section", "key", "value"]
    assert ["transfers", "total", "1"] in rows
    assert ["rates", "download_bytes_per_second", "13002342"] in rows


def test_status_counts_unknown_torrent_states_instead_of_dropping_them(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash="a", state="somethingBrandNew")],
        ),
    )

    result = runner.invoke(app, ["status", "--format", "json"])

    payload = json.loads(result.stdout)
    assert payload["transfers"]["unknown"] == 1
    assert payload["health"] == "warning"


def test_status_never_leaks_configured_credentials(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=[]))

    for output_format in ("table", "json", "jsonl", "csv"):
        result = runner.invoke(app, ["status", "--format", output_format])
        assert "secret-password" not in result.stdout
        assert "secret-password" not in result.stderr


# Text a bar could read as its own syntax: none of it may reach the output.
_HOSTILE_NAME = "a | shell=evil\n---\n<b>&</b>"
_BAR_FORMATS = ("bar", "waybar", "xbar")
_XBAR_OPEN = "Open qbit-ops | shell=qbit-ops param1=tui terminal=true\n"
_OFFLINE = {
    "bar": "offline\n",
    "waybar": '{"text": "offline", "tooltip": "offline", "class": "offline"}\n',
    "xbar": f"offline | color=red\n---\n{_XBAR_OPEN}",
}


def _busy_client(*, errored: bool = False, **kwargs: Any) -> FakeQbitClient:
    torrents = [
        make_torrent(hash="a", name=_HOSTILE_NAME, state="downloading"),
        make_torrent(hash="b", state="uploading", upspeed=10),
        make_torrent(hash="c", state="uploading"),
    ]
    torrents[0]["dlspeed"] = 20
    if errored:
        torrents.append(make_torrent(hash="d", state="error"))
    return FakeQbitClient(
        torrents=torrents,
        download_speed=2048,
        upload_speed=4096,
        **kwargs,
    )


@pytest.mark.parametrize(
    ("errored", "health"), [(False, "healthy"), (True, "critical")]
)
def test_status_bar_formats_show_rates_and_counts_from_one_read(
    runner: CliRunner,
    configure_qbit_backend,
    errored: bool,
    health: str,
) -> None:
    client = _busy_client(errored=errored)
    calls = configure_qbit_backend(client=client)

    results = {
        output_format: runner.invoke(app, ["status", "--format", output_format])
        for output_format in _BAR_FORMATS
    }

    line = f"↓ 2.0 KiB/s ↑ 4.0 KiB/s, active 2, errors {int(errored)}"
    details = (
        f"Download: 2.0 KiB/s\nUpload: 4.0 KiB/s\nActive: 2\n"
        f"Errors: {int(errored)}"
    )
    alert = " | color=red" if errored else ""
    assert [r.exit_code for r in results.values()] == [0, 0, 0]
    assert [r.stderr for r in results.values()] == ["", "", ""]
    assert results["bar"].stdout == f"{line}\n"
    assert json.loads(results["waybar"].stdout) == {
        "text": line,
        "tooltip": details,
        "class": health,
    }
    assert results["waybar"].stdout.count("\n") == 1
    assert results["xbar"].stdout == (
        f"{line}{alert}\n---\n{details}\n{_XBAR_OPEN}"
    )
    assert client.calls == [("sync_maindata", (), {"rid": 0})] * 3
    assert {call["request_timeout"] for call in calls} == {
        BAR_REQUEST_TIMEOUT_SECONDS
    }


class _FailingReadClient:
    def __init__(self, answer: object) -> None:
        self._answer = answer

    def sync_maindata(self, rid: int = 0) -> object:
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


_RATES = {"dl_info_speed": 1, "up_info_speed": 1}


@pytest.mark.parametrize(
    "backend",
    [
        {"config_error": ConfigError("no QBIT_HOST")},
        {"client_error": QbitAuthenticationError("Login refused.")},
        {"client_error": QbitBannedError("Banned.")},
        {"client_error": QbitConnectionError("No answer from host:8080.")},
        {"client": _FailingReadClient(OSError("timed out"))},
        {"client": _FailingReadClient(qbittorrentapi.APIError("proxy page"))},
        {"client": _FailingReadClient(qbittorrentapi.Forbidden403Error())},
        {"client": _FailingReadClient({})},
        {"client": _FailingReadClient({"server_state": None})},
        {"client": _FailingReadClient({"server_state": {"dl_info_speed": 1}})},
        {
            "client": _FailingReadClient(
                {"server_state": _RATES, "torrents": [1]}
            )
        },
        {"client": _FailingReadClient("<html></html>")},
        # A rate that cannot be read is not a rate of zero.
        *(
            {"client": _FailingReadClient({"server_state": _RATES | rate})}
            for rate in (
                {"dl_info_speed": None},
                {"dl_info_speed": "x"},
                {"dl_info_speed": -1},
                {"up_info_speed": None},
                {"up_info_speed": []},
            )
        ),
    ],
)
@pytest.mark.parametrize("output_format", _BAR_FORMATS)
def test_status_bar_formats_print_one_fixed_offline_line(
    runner: CliRunner,
    configure_qbit_backend,
    backend: dict[str, Any],
    output_format: str,
) -> None:
    configure_qbit_backend(**backend)

    result = runner.invoke(app, ["status", "--format", output_format])

    assert result.exit_code == 0
    assert result.stdout == _OFFLINE[output_format]
    assert result.stderr == ""


class _ReadNeedsAnArgumentClient:
    def sync_maindata(self, rid: int) -> object:
        return {}


@pytest.mark.parametrize(
    ("backend", "defect"),
    [
        ({"client": _FailingReadClient(KeyError("x"))}, "KeyError"),
        ({"client": _FailingReadClient(TypeError("x"))}, "TypeError"),
        ({"client_error": TypeError("x")}, "TypeError"),
        ({"client": _ReadNeedsAnArgumentClient()}, "TypeError"),
    ],
)
@pytest.mark.parametrize("output_format", _BAR_FORMATS)
def test_status_bar_does_not_call_a_defect_offline(
    runner: CliRunner,
    configure_qbit_backend,
    backend: dict[str, Any],
    defect: str,
    output_format: str,
) -> None:
    configure_qbit_backend(**backend)

    result = runner.invoke(app, ["status", "--format", output_format])

    assert result.exit_code == ExitCode.INTERNAL
    assert result.stdout == ""
    assert defect in result.stderr


def test_status_bar_does_not_call_a_defect_of_its_own_offline(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _defect(*_: object) -> None:
        raise TypeError("x")

    monkeypatch.setattr("qbit_core.features.status._compute_health", _defect)
    configure_qbit_backend(client=_busy_client())

    result = runner.invoke(app, ["status", "--format", "bar"])

    assert result.exit_code == ExitCode.INTERNAL
    assert result.stdout == ""


_HERE = "QBIT_HOST={host}\nQBIT_USER=user\nQBIT_PASSWORD=password\n"
_ELSEWHERE = _HERE.format(host="http://other.invalid:1")
# What the shell exports, the user's file and the one of the working
# directory, then whether the instance is still read.
_UNUSED_CONFIGURATION = {
    "project file left unread": (_HERE, None, _ELSEWHERE, True),
    "file of another instance": ("QBIT_HOST={host}\n", _ELSEWHERE, None, False),
    "unreadable line, user file": (_HERE, 'QBIT_USER="open\n', None, True),
    "unreadable line, project file": (_HERE, None, "not a line\n", True),
}
_SHELL_HOST = "http://qbit-ops-real-loading.invalid:1"


@pytest.fixture
def load_real_configuration(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Any:
    """The real loading of the configuration, from temporary files."""
    for name in ("QBIT_HOST", "QBIT_USER", "QBIT_PASSWORD", "QBIT_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv(APP_ENV_FILE_VARIABLE, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    user_file = tmp_path / "config" / "qbit-ops" / ".env"
    user_file.parent.mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setattr(
        "qbit_ops.app_services._create_qbit_client",
        lambda config, **_: _busy_client(),
    )

    def _load(case: str) -> bool:
        shell, user_text, project_text, read = _UNUSED_CONFIGURATION[case]
        for line in shell.format(host=_SHELL_HOST).splitlines():
            monkeypatch.setenv(*line.split("=", 1))
        if user_text is not None:
            user_file.write_text(user_text)
        if project_text is not None:
            (project / ".env").write_text(project_text)
        return read

    _forget_project_env_history()
    yield _load
    _forget_project_env_history()


@pytest.mark.parametrize("case", _UNUSED_CONFIGURATION)
@pytest.mark.parametrize("output_format", _BAR_FORMATS)
def test_status_bar_formats_write_nothing_on_stderr(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    load_real_configuration,
    case: str,
    output_format: str,
) -> None:
    read = load_real_configuration(case)

    with monkeypatch.context() as patch:
        # Without the handlers of pytest, a library's warning goes to
        # stderr, as it does for a user.
        patch.setattr(logging.getLogger(), "handlers", [])
        result = runner.invoke(app, ["status", "--format", output_format])

    assert result.exit_code == 0
    assert result.stderr == ""
    assert (result.stdout != _OFFLINE[output_format]) is read


@pytest.mark.parametrize("output_format", ["table", "json", "jsonl", "csv"])
def test_status_other_formats_still_warn_about_unused_configuration(
    runner: CliRunner,
    load_real_configuration,
    output_format: str,
) -> None:
    load_real_configuration("project file left unread")

    result = runner.invoke(app, ["status", "--format", output_format])

    assert "QBIT_HOST" in result.stderr


def test_status_bar_reports_a_client_factory_it_cannot_call(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    load_real_configuration,
) -> None:
    load_real_configuration("project file left unread")
    monkeypatch.setattr(
        "qbit_ops.app_services._create_qbit_client",
        lambda config: _busy_client(),
    )

    result = runner.invoke(app, ["status", "--format", "bar"])

    assert result.exit_code == ExitCode.INTERNAL
    assert "TypeError" in result.stderr
    assert "QBIT_HOST" not in result.stderr


def test_status_bar_gives_up_on_a_read_past_its_deadline(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    released = threading.Event()
    client = _busy_client()
    answer = client.sync_maindata

    def _slow(rid: int = 0) -> dict[str, Any]:
        released.wait(5)
        return answer(rid)

    monkeypatch.setattr(client, "sync_maindata", _slow)
    monkeypatch.setattr(status_command, "BAR_DEADLINE_SECONDS", 0.05)
    configure_qbit_backend(client=client)

    try:
        result = runner.invoke(app, ["status", "--format", "bar"])
    finally:
        released.set()

    assert result.exit_code == 0
    assert result.stdout == _OFFLINE["bar"]


def test_status_bar_bounds_every_request_of_the_real_client(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[float | None] = []

    def _factory(
        config: object, *, request_timeout: float | None = None
    ) -> FakeQbitClient:
        seen.append(request_timeout)
        return _busy_client()

    monkeypatch.setattr(
        "qbit_ops.cli.error_boundary.load_qbit_config", make_config
    )
    monkeypatch.setattr("qbit_ops.app_services._create_qbit_client", _factory)

    result = runner.invoke(app, ["status", "--format", "bar"])

    assert result.exit_code == 0
    assert seen == [BAR_REQUEST_TIMEOUT_SECONDS]


def test_status_bar_writes_no_file(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    for variable in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        monkeypatch.setenv(variable, str(tmp_path))
    monkeypatch.chdir(tmp_path)
    configure_qbit_backend(client=_busy_client())

    runner.invoke(app, ["status", "--format", "bar"])

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("output_format", _BAR_FORMATS)
@pytest.mark.parametrize(
    "options",
    [["--watch"], ["--quiet"], ["--interval", "5"]],
)
def test_status_bar_formats_reject_options_without_a_meaning(
    runner: CliRunner,
    configure_qbit_backend,
    output_format: str,
    options: list[str],
) -> None:
    client = _busy_client()
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["status", "--format", output_format, *options])

    assert result.exit_code == StatusExitCode.INVALID_USAGE
    assert result.stdout == ""
    assert client.calls == []

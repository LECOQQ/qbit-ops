"""Test `trackers status` at the CLI level.

Covers filters (reusing the shared torrent-filter vocabulary), output
formats, exit codes, the `trackers health` removal/migration, generated
help, and secret-freedom. `tests/test_tracker_status.py` covers the same
semantics at the domain level; this file exercises them through the real
CLI wiring.
"""

import csv
import io
import json
from typing import Any

import pytest
import typer
from qbittorrentapi.exceptions import (
    APIConnectionError,
    InternalServerError500Error,
)
from rich.console import Console
from typer.core import TyperGroup
from typer.testing import CliRunner, Result

from qbit_core.features.torrents import build_torrent_filter
from qbit_core.features.tracker_status import collect_tracker_status
from qbit_ops.cli import rendering
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import (
    ExitCode,
    ExplainExitCode,
    TrackerStatusExitCode,
)
from qbit_ops.cli.rendering import OutputFormat
from tests.support import FakeQbitClient, make_torrent

TORRENT_A = "a" * 40
TORRENT_B = "b" * 40
PASSKEY_TRACKER_URL = "https://tracker.example/announce/SUPER-SECRET-PASSKEY"


@pytest.mark.parametrize("output_format", ["table", "json", "csv"])
def test_status_of_a_partial_read_is_a_warning_that_says_so(
    runner: CliRunner, configure_qbit_backend, output_format: str
) -> None:
    hashes = [f"{index:040x}" for index in range(501)]
    client = FakeQbitClient(
        torrents=[make_torrent(hash=value) for value in hashes],
        trackers_by_hash={
            value: [{"url": "https://tracker.example/announce", "status": 2}]
            for value in hashes
        },
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["trackers", "status", "--format", output_format]
    )

    assert client.torrents_trackers_calls == 500
    assert result.exit_code == TrackerStatusExitCode.WARNING
    assert "500" in result.stderr
    if output_format == "json":
        payload = json.loads(result.stdout)
        assert payload["unread_torrents"] == 1
        assert payload["overall_health"] == "warning"


def _old_server(torrents: int, last_url: str = "") -> FakeQbitClient:
    """A server that embeds no tracker list, one healthy tracker on each
    torrent, another one on the last if `last_url` is given."""
    hashes = [f"{index:040x}" for index in range(torrents)]
    client = FakeQbitClient(
        torrents=[make_torrent(hash=value) for value in hashes],
        trackers_by_hash={
            value: [{"url": "https://tracker.example/announce", "status": 2}]
            for value in hashes
        },
    )
    if last_url:
        client.trackers_by_hash[hashes[-1]] = [{"url": last_url, "status": 2}]
    return client


@pytest.mark.parametrize("output_format", ["table", "json", "jsonl", "csv"])
def test_list_of_a_partial_read_says_so(
    runner: CliRunner, configure_qbit_backend, output_format: str
) -> None:
    client = _old_server(501)
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["trackers", "list", "--format", output_format])

    assert client.torrents_trackers_calls == 500
    assert result.exit_code == 0
    assert "the trackers of 1 torrent were not read" in _said(result)
    assert "500" in result.stderr
    if output_format in ("json", "jsonl"):
        summary = json.loads(result.stdout)["summary"]
        assert (summary["unread_torrents"], summary["lookup_limit"]) == (1, 500)


def test_list_of_a_complete_read_says_nothing_more(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = _old_server(500)
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["trackers", "list", "--format", "json"])

    assert client.torrents_trackers_calls == 500
    assert result.stderr == ""
    summary = json.loads(result.stdout)["summary"]
    assert (summary["unread_torrents"], summary["lookup_limit"]) == (0, 500)


def _explain(runner: CliRunner, tracker: str) -> Result:
    return runner.invoke(
        app,
        ["explain", "tracker", "--tracker", tracker, "--format", "json"],
    )


def test_explain_tracker_of_a_partial_read_never_reads_healthy(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = _old_server(501)
    configure_qbit_backend(client=client)

    result = _explain(runner, "tracker.example")

    assert client.torrents_trackers_calls == 500
    assert result.exit_code == 1
    assert "500" in result.stderr
    codes = [
        finding["code"] for finding in json.loads(result.stdout)["findings"]
    ]
    assert "TRACKER_UNREAD_TORRENTS" in codes


def test_explain_tracker_warns_when_an_unseen_tracker_may_be_unread(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = _old_server(501, "https://late.example/announce")
    configure_qbit_backend(client=client)

    result = _explain(runner, "late.example")

    assert client.torrents_trackers_calls == 500
    assert result.exit_code == ExplainExitCode.TARGET_UNAVAILABLE
    assert "500" in result.stderr


_ADDRESS = "198.51.100.7:8080"


def _interrupted(
    monkeypatch: pytest.MonkeyPatch, error: Exception, at: int = 2
) -> FakeQbitClient:
    """Four torrents, the last alone on another tracker, and lookup `at`
    failing with `error`, that once."""
    client = _old_server(4, "https://late.example/announce")
    read = client.torrents_trackers
    asked: list[str] = []

    def fail(torrent_hash: str) -> Any:
        asked.append(torrent_hash)
        if len(asked) == at:
            raise error
        return read(torrent_hash)

    monkeypatch.setattr(client, "torrents_trackers", fail)
    return client


def _lost() -> Exception:
    return APIConnectionError(f"no answer from {_ADDRESS}")


def _said(result: Result) -> str:
    return " ".join(result.stderr.split())


@pytest.mark.parametrize(
    "argv",
    [
        *(
            ["trackers", command, "--format", output_format]
            for command in ("list", "status")
            for output_format in ("table", "json", "jsonl", "csv")
        ),
        *(
            ["explain", "tracker", "--tracker", tracker, "--format", form]
            for tracker in ("tracker.example", "late.example")
            for form in ("table", "json", "jsonl")
        ),
    ],
    ids=" ".join,
)
def test_a_reading_cut_short_is_said_in_every_format(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
) -> None:
    configure_qbit_backend(client=_interrupted(monkeypatch, _lost()))

    result = runner.invoke(app, argv)

    assert "3 torrents" in _said(result)
    # Not the warning of the bound, and no address from the error.
    assert "500" not in result.stderr
    assert _ADDRESS not in result.output


@pytest.mark.parametrize("command", ["list", "status"])
def test_a_reading_cut_short_is_not_worded_as_one_failed_lookup(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    said = []
    for error, at in (
        (InternalServerError500Error("one torrent"), 2),
        # The last lookup: one torrent is missed here too.
        (_lost(), 4),
    ):
        configure_qbit_backend(client=_interrupted(monkeypatch, error, at))
        said.append(_said(runner.invoke(app, ["trackers", command])))

    failed, stopped = said
    assert all("of 1 torrent could not be read" in each for each in said)
    assert failed != stopped


@pytest.mark.parametrize(
    ("cut_short", "unread", "errors"), [(True, 0, 3), (False, 1, 0)]
)
def test_an_unseen_tracker_of_a_partial_read_is_not_called_absent(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    cut_short: bool,
    unread: int,
    errors: int,
) -> None:
    def serve() -> None:
        configure_qbit_backend(
            client=(
                _interrupted(monkeypatch, _lost())
                if cut_short
                else _old_server(501, "https://late.example/announce")
            )
        )

    serve()
    table = runner.invoke(
        app, ["explain", "tracker", "--tracker", "late.example"]
    )
    serve()
    payload = _explain(runner, "late.example")

    assert table.exit_code == payload.exit_code == 3
    assert json.loads(payload.stdout) == {
        "explanation": None,
        "tracker": "late.example",
        "unread_torrents": unread,
        "collection_errors": errors,
    }
    # The sentence of the whole library, with what it did not cover.
    missed = "3 torrents were" if cut_short else "1 torrent was"
    assert f"; {missed} not read." in " ".join(table.stdout.split())


def test_an_unseen_tracker_of_a_whole_read_keeps_its_answer(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_old_server(2))

    result = _explain(runner, "late.example")

    assert result.exit_code == ExplainExitCode.TARGET_UNAVAILABLE
    assert result.stderr == ""
    assert json.loads(result.stdout) == {
        "explanation": None,
        "tracker": "late.example",
    }


def test_status_table_shows_the_unregistered_and_unread_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hashes = [f"{index:040x}" for index in range(4)]
    refused = {"status": 4, "msg": "Unregistered torrent"}
    client = FakeQbitClient(
        torrents=[make_torrent(hash=value) for value in hashes],
        trackers_by_hash={
            value: [
                {"url": "https://tracker.example/announce"}
                | (refused if index < 2 else {"status": 2})
            ]
            for index, value in enumerate(hashes)
        },
    )
    report = collect_tracker_status(
        client, build_torrent_filter(), max_lookups=3
    )
    buffer = io.StringIO()
    monkeypatch.setattr(rendering, "console", Console(file=buffer, width=200))

    rendering.render_tracker_status(report, OutputFormat.table, verbose=False)

    lines = buffer.getvalue().splitlines()
    header = next(line for line in lines if "Health" in line)
    row = next(line for line in lines if "tracker.example" in line)
    assert header.split()[-2] == "Unreg"
    assert row.split()[-2] == "2"
    assert ["unread", "torrents", "1"] in [line.split() for line in lines]


def _client_with_mixed_health() -> FakeQbitClient:
    return FakeQbitClient(
        torrents=[
            make_torrent(
                hash=TORRENT_A, name="A", category="movies", state="uploading"
            ),
            make_torrent(
                hash=TORRENT_B, name="B", category="series", state="stalledUP"
            ),
        ],
        trackers_by_hash={
            TORRENT_A: [
                {"url": "https://tracker.example/announce", "status": 2}
            ],
            TORRENT_B: [{"url": "https://other.example/announce", "status": 4}],
        },
    )


# --- Filters -----------------------------------------------------------------


def test_status_unfiltered_reports_every_tracker(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_mixed_health())

    result = runner.invoke(app, ["trackers", "status", "--format", "json"])

    payload = json.loads(result.stdout)
    identities = {t["identity"] for t in payload["trackers"]}
    assert identities == {"tracker.example", "other.example"}


def test_status_category_filter_narrows_the_scan(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = _client_with_mixed_health()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["trackers", "status", "--category", "movies", "--format", "json"]
    )

    payload = json.loads(result.stdout)
    assert [t["identity"] for t in payload["trackers"]] == ["tracker.example"]
    assert client.torrents_trackers_calls == 1


def test_status_state_filter(runner: CliRunner, configure_qbit_backend) -> None:
    configure_qbit_backend(client=_client_with_mixed_health())

    result = runner.invoke(
        app, ["trackers", "status", "--state", "stalled", "--format", "json"]
    )

    payload = json.loads(result.stdout)
    assert [t["identity"] for t in payload["trackers"]] == ["other.example"]


def test_status_combined_filters_use_and(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_mixed_health())

    result = runner.invoke(
        app,
        [
            "trackers",
            "status",
            "--category",
            "movies",
            "--state",
            "stalled",
            "--format",
            "json",
        ],
    )

    payload = json.loads(result.stdout)
    assert payload["matched_torrents"] == 0
    assert payload["trackers"] == []


def test_status_tracker_filter_normalizes_a_full_url(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_mixed_health())

    result = runner.invoke(
        app,
        [
            "trackers",
            "status",
            "--tracker",
            "https://tracker.example/announce/PASSKEY",
            "--format",
            "json",
        ],
    )

    payload = json.loads(result.stdout)
    assert [t["identity"] for t in payload["trackers"]] == ["tracker.example"]


def test_status_rejects_completed_and_incomplete_together(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = _client_with_mixed_health()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["trackers", "status", "--completed", "--incomplete"]
    )

    assert result.exit_code == TrackerStatusExitCode.INVALID_USAGE
    assert client.torrents_info_calls == 0


# --- Output formats -----------------------------------------------------------


def test_status_table_output(runner: CliRunner, configure_qbit_backend) -> None:
    """Nine columns wrap the `Tracker` identity across lines at CliRunner's
    narrow default width, interleaving other cells' text between the wrapped
    fragments -- a plain substring check on the raw table would be
    unreliable, so this checks for the (unambiguous, non-wrapping) per-
    tracker health words instead; `test_status_json_...` already pins down
    the exact identity strings.
    """
    configure_qbit_backend(client=_client_with_mixed_health())

    result = runner.invoke(app, ["trackers", "status"])

    assert "Health" in result.stdout
    assert "healthy" in result.stdout
    assert "critical" in result.stdout


def test_status_json_is_valid_and_matches_documented_schema(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_mixed_health())

    result = runner.invoke(app, ["trackers", "status", "--format", "json"])

    payload = json.loads(result.stdout)
    assert set(payload) == {
        "schema_version",
        "generated_at",
        "filters",
        "scanned_torrents",
        "matched_torrents",
        "collection_errors",
        "unread_torrents",
        "lookup_limit",
        "overall_health",
        "trackers",
    }
    for tracker in payload["trackers"]:
        assert set(tracker) == {
            "identity",
            "health",
            "torrent_count",
            "endpoint_count",
            "healthy_count",
            "warning_count",
            "critical_count",
            "disabled_count",
            "unknown_count",
            "representative_message",
            "unregistered_count",
            "unregistered_size_bytes",
            "state_counts",
            "download_rate_bytes",
            "upload_rate_bytes",
            "answering",
            "not_answering_since",
        }


def test_status_jsonl_is_one_line_with_the_same_schema_as_json(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_mixed_health())

    json_result = runner.invoke(app, ["trackers", "status", "--format", "json"])
    jsonl_result = runner.invoke(
        app, ["trackers", "status", "--format", "jsonl"]
    )

    lines = jsonl_result.stdout.splitlines()
    assert len(lines) == 1

    json_payload = json.loads(json_result.stdout)
    jsonl_payload = json.loads(lines[0])
    # Each invocation collects its own report, so `generated_at` legitimately
    # differs between the two separate runs -- compare everything else.
    del json_payload["generated_at"]
    del jsonl_payload["generated_at"]
    assert json_payload == jsonl_payload


def test_status_csv_has_the_documented_columns(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_mixed_health())

    result = runner.invoke(app, ["trackers", "status", "--format", "csv"])

    rows = list(csv.reader(io.StringIO(result.stdout)))
    assert rows[0] == [
        "tracker",
        "health",
        "torrent_count",
        "endpoint_count",
        "healthy_count",
        "warning_count",
        "critical_count",
        "disabled_count",
        "unknown_count",
    ]
    assert len(rows) == 3  # header + two trackers


def test_status_machine_readable_success_is_silent_on_stderr(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_mixed_health())

    for fmt in ("json", "jsonl", "csv"):
        result = runner.invoke(app, ["trackers", "status", "--format", fmt])
        assert result.stderr == ""


# --- Exit codes ---------------------------------------------------------------


def test_status_exit_code_healthy(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A, name="A")],
        trackers_by_hash={
            TORRENT_A: [
                {"url": "https://tracker.example/announce", "status": 2}
            ]
        },
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["trackers", "status"])

    assert result.exit_code == TrackerStatusExitCode.HEALTHY


def test_status_exit_code_warning(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A, name="A"),
            make_torrent(hash=TORRENT_B, name="B"),
        ],
        trackers_by_hash={
            TORRENT_A: [
                {"url": "https://tracker.example/announce", "status": 2}
            ],
            TORRENT_B: [
                {"url": "https://tracker.example/announce", "status": 4}
            ],
        },
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["trackers", "status"])

    assert result.exit_code == TrackerStatusExitCode.WARNING


def test_status_exit_code_critical(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A, name="A")],
        trackers_by_hash={
            TORRENT_A: [
                {"url": "https://tracker.example/announce", "status": 4}
            ]
        },
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["trackers", "status"])

    assert result.exit_code == TrackerStatusExitCode.CRITICAL


def test_status_exit_code_unavailable(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A, name="A")],
        tracker_error_hashes={TORRENT_A},
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["trackers", "status"])

    assert result.exit_code == TrackerStatusExitCode.UNAVAILABLE


def test_status_empty_selection_exits_healthy_not_no_match(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=[]))

    result = runner.invoke(
        app, ["trackers", "status", "--category", "nonexistent"]
    )

    assert result.exit_code == TrackerStatusExitCode.HEALTHY


# --- `trackers health` removal / migration ------------------------------------


def test_trackers_health_no_longer_exists(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_mixed_health())

    result = runner.invoke(app, ["trackers", "health"])

    assert result.exit_code != 0
    assert "no such command" in result.output.lower()


def test_trackers_status_appears_in_generated_help(runner: CliRunner) -> None:
    result = runner.invoke(app, ["trackers", "--help"])

    command_names = {
        line.strip().split()[1]
        for line in result.output.splitlines()
        if line.strip().startswith("│") and len(line.strip().split()) > 1
    }
    assert "status" in command_names
    assert "health" not in command_names


# --- Secret-freedom -----------------------------------------------------------


def test_status_never_renders_a_full_tracker_url_or_passkey(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A, name="A")],
        trackers_by_hash={
            TORRENT_A: [
                {
                    "url": PASSKEY_TRACKER_URL,
                    "status": 4,
                    "msg": f"could not reach {PASSKEY_TRACKER_URL}",
                }
            ]
        },
    )

    for fmt in ("table", "json", "jsonl", "csv"):
        configure_qbit_backend(client=client)
        result = runner.invoke(app, ["trackers", "status", "--format", fmt])
        assert "SUPER-SECRET-PASSKEY" not in result.stdout
        assert "SUPER-SECRET-PASSKEY" not in result.stderr


# --- `trackers list`: the inventory -----------------------------------------


def _client_with_volume() -> FakeQbitClient:
    """One shared torrent, one exclusive one, on a passkey-bearing URL."""
    return FakeQbitClient(
        torrents=[
            make_torrent(
                hash=TORRENT_A,
                name="Shared",
                category="movies",
                size=1_000,
                downloaded=100,
                uploaded=200,
                seeding_time=3_600,
            ),
            make_torrent(
                hash=TORRENT_B,
                name="Sole",
                category="series",
                size=500,
                downloaded=900,
                uploaded=0,
                seeding_time=60,
            ),
        ],
        trackers_by_hash={
            TORRENT_A: [
                {"url": PASSKEY_TRACKER_URL, "status": 2},
                {"url": "https://other.example/announce", "status": 2},
            ],
            TORRENT_B: [{"url": PASSKEY_TRACKER_URL, "status": 2}],
        },
    )


def test_list_table_renders_the_six_column_default(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_volume())

    result = runner.invoke(app, ["trackers", "list"])

    assert result.exit_code == 0
    header = " ".join(result.stdout.split())
    for column in (
        "Tracker",
        "Torrents",
        "Size",
        "Uploaded",
        "Buffer",
        "Ratio",
    ):
        assert column in header
    for column in ("Excl", "Endpoints", "Downloaded", "Seed Time"):
        assert column not in header


def test_list_verbose_renders_the_ten_documented_columns(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_volume())

    result = runner.invoke(app, ["trackers", "list", "--verbose"])

    assert result.exit_code == 0
    header = " ".join(result.stdout.split())
    for column in (
        "Tracker",
        "Torrents",
        "Excl",
        "Endpoints",
        "Size",
        "Downloaded",
        "Uploaded",
        "Buffer",
        "Ratio",
        "Seed Time",
    ):
        assert column in header


def test_list_table_default_does_not_depend_on_terminal_width(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The default table is a fixed column set: it must render the same
    content whether the terminal is narrow or wide, unlike a table that
    adapts its columns to the detected width.

    Renders directly against a fixed-width `Console` rather than through
    the CLI: `rendering.console` is a module-level singleton that bakes
    in `COLUMNS` the first time it is constructed (see
    `tests/conftest.py`'s process-wide pin), so a per-invocation `env=`
    override on `CliRunner` cannot change its width afterwards.
    """
    report = collect_tracker_status(
        _client_with_volume(), build_torrent_filter()
    )

    narrow_buffer = io.StringIO()
    monkeypatch.setattr(
        rendering,
        "console",
        Console(file=narrow_buffer, force_terminal=True, width=80),
    )
    rendering.render_tracker_inventory(report, OutputFormat.table)

    wide_buffer = io.StringIO()
    monkeypatch.setattr(
        rendering,
        "console",
        Console(file=wide_buffer, force_terminal=True, width=200),
    )
    rendering.render_tracker_inventory(report, OutputFormat.table)

    assert " ".join(narrow_buffer.getvalue().split()) == " ".join(
        wide_buffer.getvalue().split()
    )


def test_list_json_and_csv_carry_the_same_measures(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """One tracker, two readings: the machine formats must not disagree."""
    configure_qbit_backend(client=_client_with_volume())
    payload = json.loads(
        runner.invoke(app, ["trackers", "list", "--format", "json"]).stdout
    )

    configure_qbit_backend(client=_client_with_volume())
    rows = list(
        csv.reader(
            io.StringIO(
                runner.invoke(
                    app, ["trackers", "list", "--format", "csv"]
                ).stdout
            )
        )
    )

    assert rows[0] == [
        "tracker",
        "torrents",
        "exclusive_torrents",
        "endpoints",
        "size_bytes",
        "downloaded_bytes",
        "uploaded_bytes",
        "ratio",
        "seeding_time_seconds",
        "buffer_bytes",
    ]
    by_identity = {t["identity"]: t for t in payload["trackers"]}
    tracker = by_identity["tracker.example"]
    assert tracker["torrent_count"] == 2
    assert tracker["exclusive_torrent_count"] == 1
    assert tracker["total_size_bytes"] == 1_500
    assert tracker["downloaded_bytes"] == 1_000
    assert tracker["uploaded_bytes"] == 200

    row = next(row for row in rows[1:] if row[0] == "tracker.example")
    assert row[1:] == [
        str(tracker["torrent_count"]),
        str(tracker["exclusive_torrent_count"]),
        str(tracker["endpoint_count"]),
        str(tracker["total_size_bytes"]),
        str(tracker["downloaded_bytes"]),
        str(tracker["uploaded_bytes"]),
        str(tracker["aggregate_ratio"]),
        str(tracker["seeding_time_total_seconds"]),
        str(tracker["buffer_bytes"]),
    ]


def _client_with_buffers(unknown_total: str) -> FakeQbitClient:
    """A tracker in credit, one in debt, and one whose second torrent
    lacks `unknown_total`."""
    totals: list[tuple[str, dict[str, int]]] = [
        ("credit.example", {"uploaded": 3_000, "downloaded": 1_000}),
        ("debt.example", {"uploaded": 0, "downloaded": 2_048}),
        ("partial.example", {"uploaded": 9_000, "downloaded": 1}),
        ("partial.example", {"uploaded": 5, "downloaded": 5}),
    ]
    del totals[-1][1][unknown_total]
    torrents = []
    trackers_by_hash = {}
    for index, (host, measures) in enumerate(totals):
        torrent_hash = f"{index:040x}"
        torrents.append(make_torrent(hash=torrent_hash, **measures))
        trackers_by_hash[torrent_hash] = [
            {"url": f"https://{host}/announce", "status": 2}
        ]
    return FakeQbitClient(torrents=torrents, trackers_by_hash=trackers_by_hash)


@pytest.mark.parametrize("unknown_total", ["uploaded", "downloaded"])
def test_list_buffer_is_signed_and_unknown_when_a_total_is_missing(
    runner: CliRunner, configure_qbit_backend, unknown_total: str
) -> None:
    def run(*arguments: str) -> str:
        configure_qbit_backend(client=_client_with_buffers(unknown_total))
        result = runner.invoke(app, ["trackers", "list", *arguments])
        assert result.exit_code == 0
        return result.stdout

    expected = {
        "credit.example": 2_000,
        "debt.example": -2_048,
        "partial.example": None,
    }
    payload = json.loads(run("--format", "json"))
    assert {
        t["identity"]: t["buffer_bytes"] for t in payload["trackers"]
    } == expected

    # A total one torrent lacks is unknown, never the sum of the others.
    other_total = {"uploaded": "downloaded", "downloaded": "uploaded"}
    known = {"uploaded": 9_005, "downloaded": 6}[other_total[unknown_total]]
    partial = next(
        t for t in payload["trackers"] if t["identity"] == "partial.example"
    )
    assert partial[f"{unknown_total}_bytes"] is None
    assert partial[f"{other_total[unknown_total]}_bytes"] == known
    assert partial["aggregate_ratio"] is None
    row = next(
        row
        for row in csv.DictReader(io.StringIO(run("--format", "csv")))
        if row["tracker"] == "partial.example"
    )
    assert row[f"{unknown_total}_bytes"] == row["ratio"] == ""
    shown = next(
        line.split("│")
        for line in run("--verbose").splitlines()
        if "partial.example" in line
    )
    column = {"downloaded": 6, "uploaded": 7}[unknown_total]
    assert shown[column].strip() == rendering.UNKNOWN_METRIC_LABEL
    assert shown[9].strip() == rendering.UNKNOWN_METRIC_LABEL

    rows = csv.DictReader(io.StringIO(run("--format", "csv")))
    assert {row["tracker"]: row["buffer_bytes"] for row in rows} == {
        "credit.example": "2000",
        "debt.example": "-2048",
        "partial.example": "",
    }

    cells = {
        line.split("│")[1].strip(): line.split("│")[5].strip()
        for line in run().splitlines()
        if ".example" in line
    }
    assert cells == {
        "credit.example": rendering.format_bytes(2_000),
        "debt.example": f"-{rendering.format_bytes(2_048)}",
        "partial.example": rendering.UNKNOWN_METRIC_LABEL,
    }


@pytest.mark.parametrize(
    ("direction", "expected"),
    [
        ([], ["debt.example", "credit.example", "partial.example"]),
        (["--desc"], ["credit.example", "debt.example", "partial.example"]),
    ],
)
def test_list_sort_buffer_keeps_an_unknown_one_last(
    runner: CliRunner,
    configure_qbit_backend,
    direction: list[str],
    expected: list[str],
) -> None:
    configure_qbit_backend(client=_client_with_buffers("downloaded"))

    result = runner.invoke(
        app, ["trackers", "list", "--sort", "buffer", *direction]
    )

    assert result.exit_code == 0
    assert [
        line.split("│")[1].strip()
        for line in result.stdout.splitlines()
        if ".example" in line
    ] == expected


def test_list_verbose_at_80_columns_never_cuts_a_byte_value(
    runner: CliRunner, configure_qbit_backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rendering.console, "width", 80)
    uploaded, downloaded = 1_010 * 1024**3, 1_522 * 1024**3
    torrent = make_torrent(
        hash="0" * 40,
        size=uploaded,
        uploaded=uploaded,
        downloaded=downloaded,
    )
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[torrent],
            trackers_by_hash={
                "0" * 40: [{"url": "https://one.example/announce", "status": 2}]
            },
        )
    )

    result = runner.invoke(app, ["trackers", "list", "--verbose"])

    assert result.exit_code == 0
    # Data rows only, under the header rule: on a Windows console the
    # header is drawn with the same "│" as the data.
    lines = result.stdout.splitlines()
    rule = next(
        i for i, line in enumerate(lines) if line.startswith(("┡", "├"))
    )
    cells = [line.split("│") for line in lines[rule + 1 :] if "│" in line]
    # Size, Downloaded, Uploaded and Buffer, each joined across its lines.
    assert [
        "".join(row[column].strip() for row in cells).replace(" ", "")
        for column in (5, 6, 7, 8)
    ] == [
        rendering.format_bytes(uploaded).replace(" ", ""),
        rendering.format_bytes(downloaded).replace(" ", ""),
        rendering.format_bytes(uploaded).replace(" ", ""),
        f"-{rendering.format_bytes(downloaded - uploaded)}".replace(" ", ""),
    ]


def test_list_machine_formats_are_unaffected_by_verbose(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """`--verbose` only changes table rendering. `json`, `jsonl` and
    `csv` stay byte-identical with or without it, so an existing script
    parsing one of them never sees a column appear, disappear, or move.
    """
    for output_format in ("json", "jsonl", "csv"):
        configure_qbit_backend(client=_client_with_volume())
        plain = runner.invoke(
            app, ["trackers", "list", "--format", output_format]
        )

        configure_qbit_backend(client=_client_with_volume())
        verbose = runner.invoke(
            app, ["trackers", "list", "--format", output_format, "--verbose"]
        )

        assert plain.exit_code == 0
        assert verbose.exit_code == 0
        assert plain.stdout == verbose.stdout


def test_list_never_leaks_an_announce_url_in_any_format(
    runner: CliRunner, configure_qbit_backend
) -> None:
    for output_format in ("table", "json", "jsonl", "csv"):
        configure_qbit_backend(client=_client_with_volume())

        result = runner.invoke(
            app, ["trackers", "list", "--format", output_format]
        )

        assert "SUPER-SECRET-PASSKEY" not in result.stdout
        assert "/announce" not in result.stdout


def test_list_exits_zero_even_when_every_tracker_is_failing(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """An inventory is not a diagnostic: "which trackers exist" must not
    break because one of them is down."""
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash=TORRENT_A, name="A")],
            trackers_by_hash={
                TORRENT_A: [
                    {"url": "https://tracker.example/announce", "status": 4}
                ]
            },
        )
    )

    result = runner.invoke(app, ["trackers", "list"])

    assert result.exit_code == 0
    assert result.exit_code != TrackerStatusExitCode.CRITICAL


def test_list_does_not_go_internal_on_a_tracker_with_an_unreadable_port(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """A reported URL with an out-of-range port must be counted like any
    other tracker, not turn an inventory command into `ExitCode.INTERNAL`
    (see `tests/test_tracker_status.py`'s domain-level equivalent)."""
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash=TORRENT_A, name="A")],
            trackers_by_hash={
                TORRENT_A: [
                    {
                        "url": "http://tracker.example:99999/announce",
                        "status": 2,
                    }
                ]
            },
        )
    )

    result = runner.invoke(app, ["trackers", "list"])

    assert result.exit_code != ExitCode.INTERNAL
    assert result.exception is None


def test_status_does_not_go_internal_on_a_tracker_with_an_unreadable_port(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash=TORRENT_A, name="A")],
            trackers_by_hash={
                TORRENT_A: [
                    {
                        "url": "http://tracker.example:99999/announce",
                        "status": 2,
                    }
                ]
            },
        )
    )

    result = runner.invoke(app, ["trackers", "status"])

    assert result.exit_code != ExitCode.INTERNAL
    assert result.exception is None


def test_list_still_exits_non_zero_on_an_invalid_filter(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_volume())

    result = runner.invoke(
        app, ["trackers", "list", "--ratio-min", "5", "--ratio-max", "1"]
    )

    assert result.exit_code != 0


def test_list_empty_selection_is_an_answer_not_an_error(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_volume())

    result = runner.invoke(
        app, ["trackers", "list", "--category", "absent-category"]
    )

    assert result.exit_code == 0


def test_list_accepts_the_tracker_health_filter(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_mixed_health())

    result = runner.invoke(
        app,
        [
            "trackers",
            "list",
            "--tracker-health",
            "critical",
            "--format",
            "json",
        ],
    )

    payload = json.loads(result.stdout)
    assert result.exit_code == 0
    assert [t["identity"] for t in payload["trackers"]] == ["other.example"]


def test_list_tracker_restricts_the_report_not_the_scan(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = _client_with_mixed_health()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["trackers", "list", "--tracker", "other.example", "--format", "json"],
    )

    payload = json.loads(result.stdout)
    assert [t["identity"] for t in payload["trackers"]] == ["other.example"]
    assert client.torrents_trackers_calls == 2


# --- `trackers list --sort` --------------------------------------------------


def test_list_defaults_to_most_torrents_first(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """`tracker.example` carries both torrents, `other.example` only
    one -- the busiest tracker renders first without `--sort`."""
    configure_qbit_backend(client=_client_with_volume())

    result = runner.invoke(app, ["trackers", "list", "--format", "json"])

    payload = json.loads(result.stdout)
    assert [t["identity"] for t in payload["trackers"]] == [
        "tracker.example",
        "other.example",
    ]


def test_list_sort_tracker_orders_by_identity(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_volume())

    result = runner.invoke(
        app, ["trackers", "list", "--sort", "tracker"], env={"COLUMNS": "200"}
    )

    assert result.exit_code == 0
    collapsed = " ".join(result.stdout.split())
    assert collapsed.index("other.example") < collapsed.index("tracker.example")


def test_list_sort_rejects_a_machine_format(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_volume())

    result = runner.invoke(
        app, ["trackers", "list", "--sort", "tracker", "--format", "json"]
    )

    assert result.exit_code == ExitCode.ERROR
    assert "--format json" in result.stderr


def test_list_sort_rejects_an_unknown_field_and_lists_the_six_valid_ones(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_volume())

    result = runner.invoke(app, ["trackers", "list", "--sort", "host"])

    assert result.exit_code == ExitCode.ERROR
    for field in (
        "tracker",
        "torrents",
        "size",
        "uploaded",
        "buffer",
        "ratio",
    ):
        assert field in result.stderr


def test_list_desc_without_sort_is_rejected(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_volume())

    result = runner.invoke(app, ["trackers", "list", "--desc"])

    assert result.exit_code == ExitCode.ERROR


def test_status_keeps_its_own_hostname_order_regardless_of_list(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """`trackers list`'s new default must not leak into
    `collect_tracker_status`'s shared computation -- `trackers status`
    renders the same report and stays hostname-ascending."""
    configure_qbit_backend(client=_client_with_volume())

    result = runner.invoke(app, ["trackers", "status", "--format", "json"])

    payload = json.loads(result.stdout)
    assert [t["identity"] for t in payload["trackers"]] == [
        "other.example",
        "tracker.example",
    ]


# --- Filter parity between the two `trackers` reports -----------------------


def _trackers_command_options(command_name: str) -> set[str]:
    """Every option flag one `trackers` subcommand accepts.

    Read from the registered command tree rather than from `--help`
    text: this compares what the CLI accepts, not how it words it.
    """
    root = typer.main.get_command(app)
    assert isinstance(root, TyperGroup)
    trackers_group = root.commands["trackers"]
    assert isinstance(trackers_group, TyperGroup)

    return {
        flag
        for parameter in trackers_group.commands[command_name].params
        for flag in parameter.opts
    }


def test_list_accepts_every_filter_status_does() -> None:
    """`trackers list` inherits `trackers status`'s filters exactly, so
    an operator learns one vocabulary for the two report commands.

    Asserted against the registered commands: the two option lists are
    written out separately, so only a test can keep them from drifting
    apart when a filter is added to one of them.
    """
    assert (
        _trackers_command_options("status") - _trackers_command_options("list")
        == set()
    )


def test_list_adds_only_the_tracker_health_filter_and_sorting() -> None:
    """Both commands accept `--verbose`, but it means something
    different per command: `status` uses it to print each tracker's
    representative message, `list` uses it to render all ten columns
    instead of the six-column default. `--sort`/`--desc` are `list`'s
    own addition too: `status` reports health, not a rendering order.
    """
    assert _trackers_command_options("list") - _trackers_command_options(
        "status"
    ) == {"--tracker-health", "--sort", "--desc"}


def test_neither_report_command_offers_exclude_tracker() -> None:
    """Both aggregate every tracker of the selected torrents, so a
    tracker exclusion cannot be applied to the selection. Refused
    identically rather than silently dropped by one of them."""
    for command_name in ("list", "status"):
        assert "--exclude-tracker" not in _trackers_command_options(
            command_name
        )


def test_list_distinguishes_an_empty_instance_from_an_unreadable_one(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """Both render zero rows. Without the error count, "no trackers" and
    "nothing could be read" would look identical."""
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(hash=TORRENT_A, name="A"),
                make_torrent(hash=TORRENT_B, name="B"),
            ],
            trackers_by_hash={},
            tracker_error_hashes={TORRENT_A, TORRENT_B},
        )
    )

    result = runner.invoke(app, ["trackers", "list", "--format", "json"])
    payload = json.loads(result.stdout)

    assert result.exit_code == 0
    assert payload["trackers"] == []
    assert payload["summary"]["collection_errors"] == 2


def test_list_reports_no_collection_error_when_every_lookup_succeeded(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_client_with_volume())

    result = runner.invoke(app, ["trackers", "list", "--format", "json"])

    assert json.loads(result.stdout)["summary"]["collection_errors"] == 0

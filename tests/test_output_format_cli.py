"""Test the shared `--format` option across every read-only command.

`FORMAT_SUPPORT` in `qbit_ops/main.py` is the single source of truth for
which formats each command actually supports; these tests parametrize
over that same table so the implementation, its validation, and its
tests cannot drift apart.
"""

import csv
import io
import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.rendering import OutputFormat
from qbit_ops.cli.validation import FORMAT_SUPPORT
from qbit_ops.config import ConfigError, QbitConfig
from tests.support import FakeQbitClient, make_config, make_torrent

COMMANDS_DOC = Path(__file__).resolve().parent.parent / "docs" / "COMMANDS.md"
ANSI_ESCAPE_PATTERN = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
TORRENT_HASH = "abc123def456000000000000000000000000000a"
TRACKER_URL = "https://tracker.example/announce"

# Full argv (including any required options) for every read-only command
# except `backup diff`/`backup restore` (need on-disk export files)
# and the mutation commands, which are not read-only. Their own
# `--format` coverage lives in `tests/test_torrents_import_cli.py` and
# `tests/test_backup_restore_cli.py`.
COMMAND_ARGV: dict[str, list[str]] = {
    "status": ["status"],
    "connection_check": ["connection", "check"],
    "connection_list": ["connection", "list"],
    "doctor": ["doctor"],
    "version": ["version"],
    "torrents_list": ["torrents", "list"],
    "torrents_stats": ["torrents", "stats"],
    "torrents_categories": ["torrents", "categories"],
    "torrents_inspect": ["torrents", "inspect", "--hash", TORRENT_HASH[:8]],
    "torrents_search": ["torrents", "search", "debian"],
    "trackers_list": ["trackers", "list"],
    "trackers_status": ["trackers", "status"],
    "trackers_inspect": ["trackers", "inspect", "--tracker", TRACKER_URL],
    "trackers_export": ["trackers", "export"],
    "backup_export": ["backup", "export"],
    "explain_torrent": ["explain", "torrent", "--hash", TORRENT_HASH[:8]],
    "explain_tracker": ["explain", "tracker", "--tracker", TRACKER_URL],
    "peers": ["peers"],
}

# Command path only (no options), valid for --help regardless of any
# required option, since --help is resolved eagerly by Click/Typer.
COMMAND_PATH: dict[str, list[str]] = {
    "torrents_pause": ["torrents", "pause"],
    "torrents_resume": ["torrents", "resume"],
    "torrents_start": ["torrents", "start"],
    "torrents_reannounce": ["torrents", "reannounce"],
    "torrents_delete": ["torrents", "delete"],
    "torrents_category_set": ["torrents", "category", "set"],
    "torrents_category_clear": ["torrents", "category", "clear"],
    "torrents_tag_add": ["torrents", "tag", "add"],
    "torrents_tag_remove": ["torrents", "tag", "remove"],
    "torrents_throttle": ["torrents", "throttle"],
    "status": ["status"],
    "connection_check": ["connection", "check"],
    "connection_list": ["connection", "list"],
    "doctor": ["doctor"],
    "version": ["version"],
    "torrents_list": ["torrents", "list"],
    "torrents_stats": ["torrents", "stats"],
    "torrents_categories": ["torrents", "categories"],
    "torrents_inspect": ["torrents", "inspect"],
    "torrents_search": ["torrents", "search"],
    "trackers_list": ["trackers", "list"],
    "trackers_status": ["trackers", "status"],
    "trackers_inspect": ["trackers", "inspect"],
    "trackers_export": ["trackers", "export"],
    "backup_export": ["backup", "export"],
    "backup_diff": ["backup", "diff"],
    "explain_torrent": ["explain", "torrent"],
    "explain_tracker": ["explain", "tracker"],
    "torrents_import": ["torrents", "import"],
    "backup_restore": ["backup", "restore"],
    "report": ["report"],
    "peers": ["peers"],
}

_EXCLUDED_FROM_ARGV = {
    "backup_diff",
    "torrents_import",
    "backup_restore",
    # Needs a history file: its formats are in `tests/test_report_cli.py`.
    "report",
    # Bulk actions are mutations: their `--format json` coverage is
    # in `tests/test_torrents_cli.py`, where a fake backend can
    # prove a preview never applies anything.
    "torrents_pause",
    "torrents_resume",
    "torrents_start",
    "torrents_reannounce",
    "torrents_delete",
    "torrents_category_set",
    "torrents_category_clear",
    "torrents_tag_add",
    "torrents_tag_remove",
    "torrents_throttle",
}
assert set(COMMAND_ARGV) == set(FORMAT_SUPPORT) - _EXCLUDED_FROM_ARGV
assert set(COMMAND_PATH) == set(FORMAT_SUPPORT)

CSV_SUPPORTED = sorted(
    command_id
    for command_id in COMMAND_ARGV
    if OutputFormat.csv in FORMAT_SUPPORT[command_id]
)
CSV_UNSUPPORTED = sorted(
    command_id
    for command_id in COMMAND_ARGV
    if OutputFormat.csv not in FORMAT_SUPPORT[command_id]
)


def _config_for(command_id: str) -> QbitConfig | None:
    """Return the config each command_id should connect with.

    `doctor` alone reacts to the shared default fixture's host
    (`tests.support.make_config`'s `http://admin:secret-password@...`,
    used deliberately elsewhere to exercise secret redaction): an
    embedded-credential host is a genuine `warning`-level doctor finding
    (`CFG003`), which would break this file's "successful run exits 0"
    assumption for every other command. Give `doctor` alone a
    credential-free host so its result here reflects the same
    "everything is fine" scenario the other commands see.
    """
    if command_id == "doctor":
        return make_config(host="http://localhost:8080")
    return None


def _make_client() -> FakeQbitClient:
    """Build a minimal client that every command in the table can use."""
    return FakeQbitClient(
        torrents=[
            make_torrent(
                hash=TORRENT_HASH,
                name="Debian ISO",
                category="linux",
                state="uploading",
            )
        ],
        trackers_by_hash={
            TORRENT_HASH: [{"url": TRACKER_URL, "status": "2"}],
        },
    )


# `backup export` owns a file `--output`, unrelated to the removed
# format-selecting option; `tests/test_backup_restore_cli.py` covers it.
_WRITES_AN_OUTPUT_FILE = {"backup_export"}
# Reads the configuration only: no request, so no client.
_SENDS_NO_REQUEST = {"connection_list"}


@pytest.mark.parametrize(
    "command_id", sorted(set(COMMAND_PATH) - _WRITES_AN_OUTPUT_FILE)
)
def test_command_help_exposes_format_not_output(
    runner: CliRunner,
    command_id: str,
) -> None:
    result = runner.invoke(app, [*COMMAND_PATH[command_id], "--help"])

    assert result.exit_code == ExitCode.SUCCESS
    assert "--format" in result.stdout
    assert "--output" not in result.stdout


@pytest.mark.parametrize("command_id", sorted(COMMAND_PATH))
def test_command_help_lists_only_the_formats_it_accepts(
    runner: CliRunner,
    command_id: str,
) -> None:
    result = runner.invoke(app, [*COMMAND_PATH[command_id], "--help"])

    listed = re.search(r"--format\s+[\[<]([a-z|]+)[\]>]", result.stdout)
    assert listed is not None, result.stdout
    assert set(listed[1].split("|")) == {
        output_format.value for output_format in FORMAT_SUPPORT[command_id]
    }


@pytest.mark.parametrize(
    "command_id", sorted(set(COMMAND_ARGV) - _WRITES_AN_OUTPUT_FILE)
)
def test_command_rejects_removed_output_option(
    runner: CliRunner,
    command_id: str,
) -> None:
    result = runner.invoke(
        app,
        [*COMMAND_ARGV[command_id], "--output", "json"],
    )

    assert result.exit_code != ExitCode.SUCCESS
    combined = (result.stdout + result.stderr).lower()
    assert "no such option" in combined


@pytest.mark.parametrize("command_id", sorted(COMMAND_ARGV))
def test_command_json_is_valid_and_ansi_free(
    runner: CliRunner,
    configure_qbit_backend,
    command_id: str,
) -> None:
    configure_qbit_backend(
        client=_make_client(), config=_config_for(command_id)
    )

    result = runner.invoke(
        app,
        [*COMMAND_ARGV[command_id], "--format", "json"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    json.loads(result.stdout)
    assert ANSI_ESCAPE_PATTERN.search(result.stdout) is None


@pytest.mark.parametrize("command_id", sorted(COMMAND_ARGV))
def test_command_jsonl_is_one_valid_json_document(
    runner: CliRunner,
    configure_qbit_backend,
    command_id: str,
) -> None:
    configure_qbit_backend(
        client=_make_client(), config=_config_for(command_id)
    )

    result = runner.invoke(
        app,
        [*COMMAND_ARGV[command_id], "--format", "jsonl"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    lines = result.stdout.splitlines()
    assert len(lines) == 1
    json.loads(lines[0])
    assert ANSI_ESCAPE_PATTERN.search(result.stdout) is None


@pytest.mark.parametrize("command_id", CSV_SUPPORTED)
def test_command_csv_is_valid_where_supported(
    runner: CliRunner,
    configure_qbit_backend,
    command_id: str,
) -> None:
    configure_qbit_backend(
        client=_make_client(), config=_config_for(command_id)
    )

    result = runner.invoke(
        app,
        [*COMMAND_ARGV[command_id], "--format", "csv"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    rows = list(csv.reader(io.StringIO(result.stdout)))
    assert len(rows) >= 1
    assert ANSI_ESCAPE_PATTERN.search(result.stdout) is None


@pytest.mark.parametrize("command_id", CSV_UNSUPPORTED)
def test_command_csv_is_rejected_before_any_api_call(
    runner: CliRunner,
    command_id: str,
) -> None:
    result = runner.invoke(
        app,
        [*COMMAND_ARGV[command_id], "--format", "csv"],
    )

    assert result.exit_code == ExitCode.ERROR
    assert "csv" in result.stderr.lower()
    assert "not supported" in result.stderr.lower()


@pytest.mark.parametrize("command_id", sorted(COMMAND_ARGV))
@pytest.mark.parametrize("output_format", ["json", "jsonl"])
def test_machine_readable_success_has_no_connection_message(
    runner: CliRunner,
    configure_qbit_backend,
    command_id: str,
    output_format: str,
) -> None:
    configure_qbit_backend(
        client=_make_client(), config=_config_for(command_id)
    )

    result = runner.invoke(
        app,
        [*COMMAND_ARGV[command_id], "--format", output_format],
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert "Connected to qBittorrent" not in result.stdout
    assert "Connected to qBittorrent" not in result.stderr


@pytest.mark.parametrize("command_id", sorted(COMMAND_ARGV))
def test_table_success_also_has_no_connection_message(
    runner: CliRunner,
    configure_qbit_backend,
    command_id: str,
) -> None:
    configure_qbit_backend(
        client=_make_client(), config=_config_for(command_id)
    )

    result = runner.invoke(app, COMMAND_ARGV[command_id])

    assert result.exit_code == ExitCode.SUCCESS
    assert "Connected to qBittorrent" not in result.stdout
    assert "Connected to qBittorrent" not in result.stderr


@pytest.mark.parametrize(
    "command_id", sorted(set(COMMAND_ARGV) - _SENDS_NO_REQUEST)
)
def test_command_creates_client_exactly_once(
    runner: CliRunner,
    configure_qbit_backend,
    command_id: str,
) -> None:
    """`_create_qbit_client()` never shows a connection spinner or banner,
    so there is no `quiet` flag left to assert on; this instead pins
    down the call count itself.
    """
    calls = configure_qbit_backend(
        client=_make_client(), config=_config_for(command_id)
    )

    result = runner.invoke(app, COMMAND_ARGV[command_id])

    assert result.exit_code == ExitCode.SUCCESS
    # A command that uses the host hands over the configuration it read.
    handed_over = (
        {"config": _config_for(command_id) or make_config()}
        if command_id
        in {
            "backup_export",
            "doctor",
            "status",
            "torrents_list",
            "trackers_list",
            "trackers_status",
        }
        else {}
    )
    assert calls == [handed_over]


@pytest.mark.parametrize(
    "command_id",
    sorted(set(COMMAND_ARGV) - {"doctor", "version"} - _SENDS_NO_REQUEST),
)
def test_command_error_remains_visible_on_stderr(
    runner: CliRunner,
    configure_qbit_backend,
    command_id: str,
) -> None:
    """`doctor` is deliberately excluded: unlike every other command, a
    configuration/connection/authentication failure is not an error
    doctor reports on stderr and aborts on -- it is the diagnostic
    payload itself (a `fail` check in the report), so stderr stays
    empty and the non-zero exit code plus the report body carry the
    outcome instead. See `tests/test_doctor_cli.py`.

    `version` is excluded for the same reason, one step further: an
    unreachable instance is expected there, so it reports `null`/
    `unavailable` remote versions on stdout, keeps stderr empty, and
    still exits 0. See `tests/test_version_cli.py`.
    """
    configure_qbit_backend(config_error=ConfigError("boom"))

    result = runner.invoke(
        app,
        [*COMMAND_ARGV[command_id], "--format", "json"],
    )

    assert result.exit_code != ExitCode.SUCCESS
    assert result.stderr.strip() != ""


def test_backup_diff_help_exposes_format(runner: CliRunner) -> None:
    result = runner.invoke(app, ["backup", "diff", "--help"])

    assert result.exit_code == ExitCode.SUCCESS
    assert "--format" in result.stdout
    assert "--output" not in result.stdout


def test_backup_diff_json_is_valid_and_silent(
    runner: CliRunner,
    tmp_path,
) -> None:
    export = {
        "torrents": [
            {
                "hash": TORRENT_HASH,
                "name": "Debian ISO",
                "normalized_trackers": [],
            }
        ],
        "tracker_usage": {},
    }
    baseline = tmp_path / "baseline.json"
    target = tmp_path / "target.json"
    baseline.write_text(json.dumps(export))
    target.write_text(json.dumps(export))

    result = runner.invoke(
        app,
        ["backup", "diff", str(baseline), str(target), "--format", "json"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    json.loads(result.stdout)
    assert "Connected to qBittorrent" not in result.stdout


# The only documented lines that carry `--output`: `backup export` takes
# a file `--output`. Any other line mentioning it is flagged, chained
# commands and comments included.
_PERMITTED_OUTPUT_LINES = frozenset(
    {"qbit-ops backup export --output export.json"}
)


def _leftover_output_examples(lines: list[str]) -> list[str]:
    """Return example lines using the removed format-selecting `--output`."""
    return [
        line
        for line in lines
        if "qbit-ops" in line
        and "--output" in line
        and line not in _PERMITTED_OUTPUT_LINES
    ]


@pytest.mark.parametrize(
    "page",
    [
        COMMANDS_DOC,
        *sorted((COMMANDS_DOC.parent / "reference").glob("*.md")),
        COMMANDS_DOC.parent / "fr" / "commandes.md",
        *sorted((COMMANDS_DOC.parent / "fr" / "reference").glob("*.md")),
    ],
    ids=lambda page: page.name,
)
def test_docs_command_pages_have_no_leftover_output_examples(
    page: Path,
) -> None:
    lines = page.read_text(encoding="utf-8").splitlines()

    assert _leftover_output_examples(lines) == []


def test_every_permitted_output_line_is_still_in_the_docs() -> None:
    lines = set(COMMANDS_DOC.read_text(encoding="utf-8").splitlines())

    assert _PERMITTED_OUTPUT_LINES <= lines


@pytest.mark.parametrize(
    "line",
    [
        "qbit-ops status --output json # see backup export --output FILE",
        "qbit-ops backup export --format json && qbit-ops status --output json",
        "qbit-ops backup export --output export.json # then status --output",
    ],
)
def test_output_example_guard_flags_any_line_outside_the_permitted_set(
    line: str,
) -> None:
    assert _leftover_output_examples([line]) == [line]


def test_output_example_guard_lets_the_permitted_lines_through() -> None:
    assert _leftover_output_examples(sorted(_PERMITTED_OUTPUT_LINES)) == []


@pytest.mark.parametrize(
    ("page", "heading"),
    [
        (COMMANDS_DOC, "## Format Support Matrix"),
        (
            COMMANDS_DOC.parent / "fr" / "commandes.md",
            "## Formats pris en charge",
        ),
    ],
    ids=["en", "fr"],
)
@pytest.mark.parametrize("command_id", sorted(FORMAT_SUPPORT))
def test_docs_format_matrix_lists_every_command(
    command_id: str, page: Path, heading: str
) -> None:
    """Ensure each Commands page's support matrix covers every command in
    `FORMAT_SUPPORT`, so the implementation and the documented matrix
    cannot silently diverge."""
    matrix_text = page.read_text(encoding="utf-8")
    matrix_section = matrix_text.split(heading, 1)[1]
    matrix_section = matrix_section.split("## Machine-Readable", 1)[0]

    # Every underscore separates a command-tree level (`torrents_pause` ->
    # "torrents pause", `torrents_category_set` -> "torrents category
    # set"): replacing them all, not just the first, is what lets a
    # nested command (`category set`, `tag add`) match its documented
    # three-word name.
    command_name = command_id.replace("_", " ")
    assert f"`{command_name}`" in matrix_section

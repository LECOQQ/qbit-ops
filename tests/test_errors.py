"""Test the shared error-category, validation, and exit-code contract.

Covers the cross-cutting guarantees introduced alongside `qbit_core.errors`:
local validation before any qBittorrent API call, the distinction
between invalid input / not found / ambiguous / unavailable /
authentication / internal failures, and that an unexpected programming
defect is never silently relabelled as a remote failure. Command-
specific health/severity exit codes (`status`, `doctor`, `trackers
status`, `explain`) are covered by their own CLI test files; this file
only asserts the shared contract layered on top of them.
"""

import io
import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
import qbittorrentapi
import typer
from rich.cells import cell_len
from typer.testing import CliRunner

from qbit_core.config import QbitConfig
from qbit_core.errors import AppError, ErrorCategory, QbitConnectionError
from qbit_core.qbit.client import (
    classify_recoverable_qbit_failure,
    create_qbit_client,
    ends_the_reading,
    failure_text,
    is_connection_lost,
    is_error_answer,
)
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import EXIT_CODE_TABLE, ExitCode
from tests.support import (
    FakeQbitClient,
    all_imported_modules,
    make_torrent,
)
from tests.test_qbit_client import _FakeQbit
from tests.test_space_session import (
    _KEY,
    _PATIENCE,
    _TIMEOUT,
    Answer,
    _Server,
)

pytestmark = pytest.mark.usefixtures("configure_qbit_backend")


@pytest.fixture
def runner() -> CliRunner:
    """Provide a Typer CLI test runner."""
    return CliRunner()


# --- 1-4: blank/whitespace --hash / --tracker rejected before any API call


@pytest.mark.parametrize("blank_hash", ["", "   "])
def test_explain_torrent_blank_hash_rejected_before_api_call(
    runner: CliRunner,
    configure_qbit_backend,
    blank_hash: str,
) -> None:
    calls = configure_qbit_backend(client=FakeQbitClient())

    result = runner.invoke(app, ["explain", "torrent", "--hash", blank_hash])

    assert result.exit_code == ExitCode.ERROR
    assert calls == []


@pytest.mark.parametrize("blank_tracker", ["", "   "])
def test_explain_tracker_blank_tracker_rejected_before_api_call(
    runner: CliRunner,
    configure_qbit_backend,
    blank_tracker: str,
) -> None:
    calls = configure_qbit_backend(client=FakeQbitClient())

    result = runner.invoke(
        app, ["explain", "tracker", "--tracker", blank_tracker]
    )

    assert result.exit_code == ExitCode.INVALID_USAGE
    assert calls == []


@pytest.mark.parametrize("blank_hash", ["", "   "])
def test_torrents_inspect_blank_hash_rejected_before_api_call(
    runner: CliRunner,
    configure_qbit_backend,
    blank_hash: str,
) -> None:
    calls = configure_qbit_backend(client=FakeQbitClient())

    result = runner.invoke(app, ["torrents", "inspect", "--hash", blank_hash])

    assert result.exit_code == ExitCode.ERROR
    assert calls == []


@pytest.mark.parametrize("blank_tracker", ["", "   "])
def test_trackers_inspect_blank_tracker_rejected_before_api_call(
    runner: CliRunner,
    configure_qbit_backend,
    blank_tracker: str,
) -> None:
    calls = configure_qbit_backend(client=FakeQbitClient())

    result = runner.invoke(
        app, ["trackers", "inspect", "--tracker", blank_tracker]
    )

    assert result.exit_code == ExitCode.INVALID_USAGE
    assert calls == []


def test_bulk_mutation_blank_hash_rejected_before_api_call(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    calls = configure_qbit_backend(client=FakeQbitClient())

    result = runner.invoke(app, ["torrents", "pause", "--hash", "   "])

    assert result.exit_code == ExitCode.ERROR
    assert calls == []


# --- 5: ambiguous hash remains distinct from not found ---------------------


def test_ambiguous_hash_distinct_from_not_found(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="aaaa1111", name="one"),
            make_torrent(hash="aaaa2222", name="two"),
        ]
    )
    configure_qbit_backend(client=client)

    ambiguous = runner.invoke(app, ["explain", "torrent", "--hash", "aaaa"])
    not_found = runner.invoke(app, ["explain", "torrent", "--hash", "zzzz"])

    assert ambiguous.exit_code == ExitCode.ERROR
    assert not_found.exit_code != ambiguous.exit_code
    assert "matches" in ambiguous.output.lower() or "ambiguous" in (
        ambiguous.output.lower()
    )


# --- 6: not found remains distinct from unavailable -------------------------


def test_not_found_distinct_from_unavailable(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    from qbit_core.errors import QbitConnectionError

    not_found_client = FakeQbitClient(torrents=[])
    configure_qbit_backend(client=not_found_client)
    not_found = runner.invoke(app, ["explain", "torrent", "--hash", "dead"])

    configure_qbit_backend(
        client_error=QbitConnectionError("Unable to connect to qBittorrent.")
    )
    unavailable = runner.invoke(app, ["explain", "torrent", "--hash", "dead"])

    assert not_found.exit_code != unavailable.exit_code


# --- 7: authentication remains distinct from network unavailability --------


def test_authentication_distinct_from_unavailable(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    import qbit_ops.cli.error_boundary as error_boundary
    from qbit_core.errors import QbitAuthenticationError, QbitConnectionError

    configure_qbit_backend(
        client_error=QbitAuthenticationError("Authentication failed.")
    )
    runner.invoke(app, ["torrents", "list"])
    assert error_boundary.last_app_error is not None
    assert (
        error_boundary.last_app_error.category == ErrorCategory.AUTHENTICATION
    )

    configure_qbit_backend(
        client_error=QbitConnectionError("Unable to connect.")
    )
    runner.invoke(app, ["torrents", "list"])
    assert error_boundary.last_app_error is not None
    assert error_boundary.last_app_error.category == ErrorCategory.UNAVAILABLE


# --- 8: critical operational reports still serialize normally --------------


def test_critical_tracker_status_still_serializes_normally(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent()],
        trackers_by_hash={
            make_torrent()["hash"]: [
                {
                    "url": "https://tracker.example/announce",
                    "status": 4,
                    "msg": "unregistered torrent",
                }
            ]
        },
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["trackers", "status", "--format", "json"])

    payload = json.loads(result.stdout)
    assert "trackers" in payload
    assert result.exit_code == 2


# --- 9: internal RuntimeError is not converted into unavailable ------------


def test_internal_runtime_error_is_not_converted_to_unavailable(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client_error=RuntimeError("unexpected bug"))

    result = runner.invoke(app, ["torrents", "list"])

    assert result.exit_code == ExitCode.INTERNAL


def test_internal_type_error_is_not_converted_to_unavailable(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client_error=TypeError("unexpected bug"))

    result = runner.invoke(app, ["torrents", "list"])

    assert result.exit_code == ExitCode.INTERNAL


def test_abandoning_a_prompt_is_not_reported_as_an_internal_error(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    """Ctrl-D at a prompt raises `EOFError`. Folding it into the internal
    scheme told a person who simply changed their mind that the tool had
    a defect, and answered with exit 70 -- the code reserved for a
    programming error."""
    configure_qbit_backend(client_error=EOFError())

    result = runner.invoke(app, ["torrents", "list"])

    assert result.exit_code == ExitCode.ERROR
    assert "Internal error" not in result.stderr
    assert "Aborted" in result.stderr


# --- 10: unexpected exceptions do not leak secrets --------------------------


def test_internal_error_does_not_leak_credentials(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(
        client_error=RuntimeError(
            "bug near http://admin:super-secret-password@localhost:8080"
        )
    )

    result = runner.invoke(app, ["torrents", "list"])

    assert result.exit_code == ExitCode.INTERNAL
    assert "super-secret-password" not in result.output


# --- 11: handled human errors contain remediation ---------------------------


def test_ambiguous_hash_error_has_remediation() -> None:
    import qbit_ops.cli.error_boundary as error_boundary
    from qbit_core.shared.selection import (
        AmbiguousTorrentHashError,
        ResolvedTorrent,
    )

    error = AmbiguousTorrentHashError(
        "aaaa",
        (
            ResolvedTorrent(hash="aaaa1111", name="one"),
            ResolvedTorrent(hash="aaaa2222", name="two"),
        ),
    )

    with pytest.raises(typer.Exit):
        error_boundary.fail_ambiguous_hash(error)

    assert error_boundary.last_app_error is not None
    assert error_boundary.last_app_error.remediation is not None


# --- 12: machine-readable fatal errors never produce partial success JSON --


def test_fatal_error_produces_no_stdout_json(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    from qbit_core.errors import QbitConnectionError

    configure_qbit_backend(
        client_error=QbitConnectionError("Unable to connect.")
    )

    result = runner.invoke(app, ["torrents", "list", "--format", "json"])

    assert result.exit_code == ExitCode.ERROR
    assert result.stdout.strip() == ""


# --- 20: CLI validation occurs before client creation -----------------------


def test_invalid_format_rejected_before_client_creation(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    calls = configure_qbit_backend(client=FakeQbitClient())

    result = runner.invoke(
        app, ["torrents", "inspect", "--hash", "abc", "--format", "csv"]
    )

    assert result.exit_code == ExitCode.ERROR
    assert calls == []


# --- AppError / ErrorCategory are load-bearing, not scaffolding ------------


def test_app_error_is_constructed_for_a_handled_failure(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    import qbit_ops.cli.error_boundary as error_boundary

    configure_qbit_backend(client=FakeQbitClient())
    runner.invoke(
        app, ["torrents", "inspect", "--hash", "abc", "--format", "csv"]
    )

    assert isinstance(error_boundary.last_app_error, AppError)
    assert (
        error_boundary.last_app_error.category == ErrorCategory.DOMAIN_FAILURE
    )


# --- Exit-code table completeness -------------------------------------------


def test_exit_code_table_matches_registered_commands() -> None:
    """Mirrors `test_execution.py`'s registered-command walk so the exit-code
    documentation table cannot silently drift from the actual CLI surface.
    """
    registered: set[str] = set()
    for group in app.registered_commands:
        assert group.callback is not None
        name = group.name or group.callback.__name__.replace("_", "-")
        registered.add(name)

    for group in app.registered_groups:
        assert group.name is not None
        assert group.typer_instance is not None
        _collect_command_names(group.typer_instance, group.name, registered)

    assert registered == set(EXIT_CODE_TABLE)


def _collect_command_names(
    typer_instance, prefix: str, registered: set[str]
) -> None:
    """Recurse into every nested sub-typer (e.g. `torrents category set`),
    not just direct subcommands -- a group can itself hold groups."""
    for command in typer_instance.registered_commands:
        assert command.callback is not None
        command_name = command.name or command.callback.__name__.replace(
            "_", "-"
        )
        registered.add(f"{prefix} {command_name}")
    for group in typer_instance.registered_groups:
        assert group.name is not None
        _collect_command_names(
            group.typer_instance, f"{prefix} {group.name}", registered
        )


# --- TUI readiness: qbit_core.errors importable without Typer/Rich/main ----


def test_app_errors_module_source_has_no_typer_or_rich_import() -> None:
    """A static source check, independent of what other test modules have
    already imported into `sys.modules` in this process (see the subprocess-
    based test below for the dynamic guarantee).
    """
    import qbit_core.errors

    source = Path(qbit_core.errors.__file__).read_text(encoding="utf-8")
    imported_modules = all_imported_modules(source)

    forbidden_roots = {"typer", "rich", "click"}
    assert not any(
        module == root or module.startswith(f"{root}.")
        for module in imported_modules
        for root in forbidden_roots
    )
    assert not any(
        module == "qbit_ops.cli" or module.startswith("qbit_ops.cli.")
        for module in imported_modules
    )


def test_app_errors_importable_without_typer_or_rich_in_a_fresh_process() -> (
    None
):
    """Proves the dependency direction a future TUI relies on:
    `qbit_core.errors` (domain/application error model) must never pull
    in the CLI layer (`qbit_ops.cli`, Typer command registration) or a
    rendering library, so a TUI can depend on it directly instead of on
    `qbit_ops.cli`. Runs in a fresh subprocess so already- imported
    modules from the rest of this test session cannot mask a real
    dependency.
    """
    script = (
        "import sys\n"
        "from qbit_core.errors import AppError, ErrorCategory\n"
        "assert not any(\n"
        "    name == 'typer' or name.startswith('typer.')\n"
        "    or name == 'rich' or name.startswith('rich.')\n"
        "    or name == 'click' or name.startswith('click.')\n"
        "    or name == 'qbit_ops.cli' or name.startswith('qbit_ops.cli.')\n"
        "    for name in sys.modules\n"
        "), sorted(sys.modules)\n"
        "print('ok', AppError, ErrorCategory)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parent.parent,
    )

    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout


def test_error_to_a_pipe_is_not_hard_wrapped() -> None:
    """An error read through a pipe stays on one line.

    Runs in a subprocess so stderr really is a pipe, the case where
    Rich falls back to 80 columns and used to break the message in
    the middle of a sentence.
    """
    message = (
        "Configuration error: Missing required environment variable(s): "
        "QBIT_HOST, QBIT_USER, QBIT_PASSWORD. Run 'qbit-ops init' to "
        "create ~/.config/qbit-ops/.env, or set them in the environment."
    )
    script = (
        "from qbit_ops.cli.rendering import print_error\n"
        f"print_error({message!r})\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        cwd=Path(__file__).resolve().parent.parent,
        env={**os.environ, "COLUMNS": "80"},
    )

    assert result.returncode == 0, result.stderr
    lines = [line for line in result.stderr.splitlines() if line.strip()]
    assert len(lines) == 1
    assert message in lines[0]


# --- 11: control characters from third-party text never reach a stream ----

# ESC sequences (cursor move, screen clear, OSC 52 clipboard write ended by
# ST and by BEL), the C1 forms of CSI and OSC, DEL, and a forged line.
_HOSTILE_TEXT = (
    "a\x1b[1A\x1b[2K b\x1b[2J c\x1b]52;c;ZXZpbA==\x1b\\ d"
    "\x1b]52;c;ZXZpbA==\x07 e\x9b2J f\x9d52;c;ZXZpbA==\x9c g\x7f h"
    "\nFORGED_LINE\tCELL"
)
# What the line break and the tab of `_HOSTILE_TEXT` must look like once
# rendered: visible, inside the cell, not a line or a column of their own.
_VISIBLE_LAYOUT = "\\x0aFORGED_LINE\\x09CELL"
_FORBIDDEN_CHARACTERS = (
    {chr(code) for code in range(0x20)} - {"\n", "\t"}
    | {chr(0x7F)}
    | {chr(code) for code in range(0x80, 0xA0)}
)


def _assert_no_control_characters(stream: str) -> None:
    leaked = sorted(set(stream) & _FORBIDDEN_CHARACTERS)
    assert leaked == [], f"control characters leaked: {leaked!r}"


def _assert_layout_is_visible(stream: str) -> None:
    """The break and the tab sit visibly inside the text, forging no line."""
    assert _VISIBLE_LAYOUT in stream
    assert not any(
        line.strip(" │").startswith("FORGED_LINE")
        for line in stream.splitlines()
    )


def test_torrent_name_control_characters_do_not_reach_stdout(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(torrents=[make_torrent(name=_HOSTILE_TEXT)])
    )

    result = runner.invoke(app, ["torrents", "list"])

    assert result.exit_code == 0
    _assert_no_control_characters(result.stdout)
    assert "\\x1b" in result.stdout
    _assert_layout_is_visible(result.stdout)


def test_tracker_message_control_characters_do_not_reach_stdout(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    torrent = make_torrent()
    client = FakeQbitClient(
        torrents=[torrent],
        trackers_by_hash={
            torrent["hash"]: [
                {
                    "url": "https://tracker.example/announce",
                    "status": 4,
                    "msg": _HOSTILE_TEXT,
                }
            ]
        },
    )
    configure_qbit_backend(client=client)

    for argv in (
        ["torrents", "inspect", "--hash", torrent["hash"]],
        [
            "trackers",
            "inspect",
            "--tracker",
            "https://tracker.example/announce",
        ],
    ):
        result = runner.invoke(app, argv)

        _assert_no_control_characters(result.stdout)
        assert "\\x1b" in result.stdout, argv
        _assert_layout_is_visible(result.stdout)


def test_server_error_and_torrent_name_do_not_reach_stderr_raw(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(name=_HOSTILE_TEXT)],
        trackers_by_hash={
            make_torrent()["hash"]: [
                {"url": "https://tracker.example/announce", "status": 2}
            ]
        },
        add_trackers_error=RuntimeError(_HOSTILE_TEXT),
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "trackers",
            "add-if-present",
            "--source",
            "https://tracker.example/announce",
            "--target",
            "https://other.example/announce",
            "--no-dry-run",
            "--yes",
        ],
    )

    assert "Failed to add tracker" in result.stderr
    _assert_no_control_characters(result.stderr)
    assert "\\x9b" in result.stderr
    _assert_layout_is_visible(result.stderr)


def test_ambiguous_hash_error_does_not_write_raw_names_to_stderr(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(hash="ab" + "0" * 38, name=_HOSTILE_TEXT),
                make_torrent(hash="ab" + "1" * 38, name=_HOSTILE_TEXT),
            ]
        )
    )

    result = runner.invoke(app, ["torrents", "inspect", "--hash", "ab"])

    assert "matches multiple torrents" in result.stderr
    _assert_no_control_characters(result.stderr)
    _assert_layout_is_visible(result.stderr)


def test_print_error_is_strict_unless_the_caller_keeps_the_layout(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from qbit_ops.cli import rendering

    message = "first\nsecond\tcolumn \x1b[2J \x9b2J"

    rendering.print_error(message)
    strict = capsys.readouterr().err
    rendering.print_error(message, keep_layout=True)
    laid_out = capsys.readouterr().err

    _assert_no_control_characters(strict)
    assert "first\\x0asecond\\x09column" in strict
    _assert_no_control_characters(laid_out)
    assert "first\nsecond" in laid_out
    assert "\\x1b[2J \\x9b2J" in laid_out


@pytest.mark.parametrize(
    "argv",
    [
        ["connection", "check"],
        ["status"],
        ["torrents", "delete", "--all", "--no-dry-run", "--yes"],
    ],
    ids=["connection-check", "status", "torrents-delete"],
)
def test_server_error_text_cannot_forge_a_line_on_stderr(
    runner: CliRunner,
    configure_qbit_backend,
    argv: list[str],
) -> None:
    error_text = "failure\x9b2J\nFORGED_LINE\tCOLUMN"
    if argv[0] == "torrents":
        configure_qbit_backend(
            client=FakeQbitClient(
                torrents=[make_torrent()],
                torrents_delete_error=OSError(error_text),
            )
        )
    else:
        configure_qbit_backend(client_error=QbitConnectionError(error_text))

    result = runner.invoke(app, argv)

    _assert_no_control_characters(result.stderr)
    assert "failure\\x9b2J\\x0aFORGED_LINE\\x09COLUMN" in result.stderr
    assert not any(
        line.startswith("FORGED_LINE") for line in result.stderr.splitlines()
    )


@pytest.fixture
def styled_consoles(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[io.StringIO, io.StringIO]:
    """Swap both consoles for coloured ones, so hyperlinks can be emitted."""
    from qbit_ops.cli import rendering

    out, err = io.StringIO(), io.StringIO()
    for name, buffer in (("console", out), ("err_console", err)):
        monkeypatch.setattr(
            rendering,
            name,
            rendering._SafeConsole(
                file=buffer,
                force_terminal=True,
                color_system="standard",
                no_color=False,
                width=200,
                soft_wrap=True,
            ),
        )
    return out, err


def _without_style_codes(stream: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", stream)


def test_markup_in_a_server_error_does_not_become_a_hyperlink(
    runner: CliRunner,
    configure_qbit_backend,
    styled_consoles: tuple[io.StringIO, io.StringIO],
) -> None:
    link = "[link=x\x1b\\\x9b2J]X[/link]"
    configure_qbit_backend(client_error=QbitConnectionError(link))

    runner.invoke(app, ["status"])

    # The spinner of a coloured console writes its own cursor codes, so the
    # check is on what the server text could carry.
    plain = "".join(_without_style_codes(s.getvalue()) for s in styled_consoles)
    assert "\x9b" not in plain
    assert "\x1b]8" not in plain
    assert "[link=x\\x1b" in plain


def test_markup_in_a_doctor_message_does_not_become_a_hyperlink(
    runner: CliRunner,
    configure_qbit_backend,
    styled_consoles: tuple[io.StringIO, io.StringIO],
) -> None:
    link = "[link=https://example.invalid/\x1b\\\x9b2J]X[/link]"
    configure_qbit_backend(client=FakeQbitClient(qbittorrent_version=link))

    runner.invoke(app, ["doctor"])

    plain = _without_style_codes(styled_consoles[0].getvalue())
    assert "doctor" in plain
    _assert_no_control_characters(plain)
    assert "\x1b]8" not in plain
    assert "[link=https://example.invalid/" in plain


def test_doctor_table_keeps_its_width_with_control_characters_in_a_message(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qbit_ops.cli import rendering

    monkeypatch.setattr(rendering.console, "width", 80)
    hostile_version = "\x9b" * 12 + "AAAA\nFORGED_LINE"
    configure_qbit_backend(
        client=FakeQbitClient(qbittorrent_version=hostile_version)
    )

    result = runner.invoke(app, ["doctor"])

    _assert_no_control_characters(result.stdout)
    assert "\\x9b" in result.stdout
    assert max(cell_len(line) for line in result.stdout.splitlines()) <= 80


def test_backup_diff_keeps_one_tracker_per_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from qbit_core.features.backup import diff_backup_exports
    from qbit_ops.cli import rendering
    from tests.test_backup import _sample_export

    report = diff_backup_exports(
        _sample_export(normalized_trackers=["https://a.example/announce"]),
        _sample_export(
            normalized_trackers=[
                "https://a.example/announce",
                "https://b.example/announce",
                "https://c.example/announce",
            ]
        ),
    )

    rendering.print_backup_diff(report)
    lines = capsys.readouterr().out.splitlines()

    assert "\\x0a" not in "\n".join(lines)
    b_line = next(line for line in lines if "b.example" in line)
    c_line = next(line for line in lines if "c.example" in line)
    assert b_line != c_line


def test_trackers_inspect_keeps_one_matching_endpoint_per_line(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    torrent = make_torrent()
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[torrent],
            trackers_by_hash={
                torrent["hash"]: [
                    {
                        "url": "https://tracker.example/announce",
                        "status": 4,
                        "msg": "alpha",
                    },
                    {
                        "url": "https://tracker.example/other",
                        "status": 4,
                        "msg": "beta",
                    },
                ]
            },
        )
    )

    result = runner.invoke(
        app,
        ["trackers", "inspect", "--tracker", "https://tracker.example/x"],
    )

    assert "\\x0a" not in result.stdout
    alpha = next(line for line in result.stdout.splitlines() if "alpha" in line)
    beta = next(line for line in result.stdout.splitlines() if "beta" in line)
    assert alpha != beta


_ONE = "https://tracker.example/one"


def test_multi_line_messages_written_by_qbit_ops_keep_their_layout(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(), make_torrent(hash="b" * 40)],
            trackers_by_hash={
                make_torrent()["hash"]: [
                    {"url": "https://tracker.example/one", "status": 2}
                ],
                "b" * 40: [{"url": "https://tracker.example/two", "status": 2}],
            },
        )
    )

    result = runner.invoke(
        app,
        [
            "trackers",
            "add-if-present",
            "--source",
            "tracker.example",
            "--target",
            "https://other.example/announce",
        ],
    )

    lines = result.stderr.splitlines()
    assert "\\x0a" not in result.stderr
    assert "Refusing: 2 distinct identities" in lines[0]
    assert lines[1] == ""
    assert lines[-1].startswith("Choose one with --source-index")


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (
            ["add-if-present", "--source-index", "9"],
            "--source-index 9 is out of range: 2 distinct identities found",
        ),
        (
            ["replace", "--source-index", "9"],
            "--source-index 9 is out of range: 2 distinct identities found",
        ),
        (
            ["replace", "--source-index", "1", "--target", _ONE],
            "Source and target trackers resolve to the same tracker identity.",
        ),
    ],
)
def test_a_tracker_plan_refused_is_a_failure_not_a_usage_error(
    runner: CliRunner, configure_qbit_backend, argv: list[str], said: str
) -> None:
    urls = [{"url": url, "status": 2} for url in (_ONE, f"{_ONE}/two")]
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent()],
            trackers_by_hash={make_torrent()["hash"]: urls},
        )
    )
    typed = ["--source", "tracker.example", "--target", "https://b.example/a"]

    result = runner.invoke(app, ["trackers", argv[0], *typed, *argv[1:]])

    assert result.exit_code == ExitCode.ERROR
    assert said in " ".join(result.stderr.split())


def test_tui_install_help_keeps_its_own_lines(
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
) -> None:
    import builtins

    real_import = builtins.__import__

    def _fake_import(name: str, *args: object, **kwargs: object) -> object:
        if name == "textual":
            raise ModuleNotFoundError("No module named 'textual'")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", _fake_import)

    result = runner.invoke(app, ["tui"])

    lines = result.stderr.splitlines()
    assert "\\x0a" not in result.stderr
    assert lines[1] == ""
    assert lines[-1] == "  poetry install --extras tui"


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_consoles_filter_unescaped_text_and_keep_rich_styling(
    capsys: pytest.CaptureFixture[str],
    stream: str,
) -> None:
    from qbit_ops.cli import rendering

    target = rendering.console if stream == "stdout" else rendering.err_console

    target.print(_HOSTILE_TEXT, markup=False)
    captured = getattr(
        capsys.readouterr(), "out" if stream == "stdout" else "err"
    )
    _assert_no_control_characters(captured)
    assert "\\x9b2J" in captured

    styled = io.StringIO()
    safe_console = type(target)(
        file=styled,
        force_terminal=True,
        color_system="standard",
        no_color=False,
    )
    safe_console.print("[bold red]x\x1b[2Jy[/bold red]", highlight=False)
    assert "\x1b[1;31m" in styled.getvalue()
    assert "x\\x1b[2Jy" in styled.getvalue()
    assert "\x1b[2J" not in styled.getvalue()


@pytest.mark.parametrize("output_format", ["json", "jsonl"])
def test_json_output_keeps_the_exact_name_and_escapes_controls(
    runner: CliRunner,
    configure_qbit_backend,
    output_format: str,
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(torrents=[make_torrent(name=_HOSTILE_TEXT)])
    )

    result = runner.invoke(app, ["torrents", "list", "--format", output_format])

    _assert_no_control_characters(result.stdout)
    payload = json.loads(result.stdout)
    assert [torrent["name"] for torrent in payload["torrents"]] == [
        _HOSTILE_TEXT
    ]


def test_trackers_inspect_does_not_recompose_a_tag_across_endpoints(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    torrent = make_torrent()
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[torrent],
            trackers_by_hash={
                torrent["hash"]: [
                    {
                        "url": "https://tracker.example/announce",
                        "status": 4,
                        "msg": "alpha [/bold",
                    },
                    {
                        "url": "https://tracker.example/other",
                        "status": 4,
                        "msg": "omega ]",
                    },
                ]
            },
        )
    )

    result = runner.invoke(
        app,
        ["trackers", "inspect", "--tracker", "https://tracker.example/x"],
    )

    assert result.exit_code == 0, result.stderr
    assert "msg=alpha [/bold" in result.stdout
    assert "msg=omega ]" in result.stdout


def test_backup_diff_does_not_recompose_a_link_across_trackers(
    runner: CliRunner,
    styled_consoles: tuple[io.StringIO, io.StringIO],
    tmp_path: Path,
) -> None:
    from tests.test_backup import _sample_export

    baseline = tmp_path / "baseline.json"
    target = tmp_path / "target.json"
    baseline.write_text(json.dumps(_sample_export()))
    target.write_text(
        json.dumps(
            _sample_export(
                normalized_trackers=[
                    "https://tracker.example/announce",
                    "[link=https://example.invalid",
                    "]CLICK",
                ]
            )
        )
    )

    runner.invoke(
        app,
        ["backup", "diff", str(baseline), str(target), "--reveal-sensitive"],
    )

    out = styled_consoles[0].getvalue()
    assert "CLICK" in out
    assert "\x1b]8" not in out
    assert "[link=https://example.invalid" in _without_style_codes(out)


def _assert_one_final_backslash(stream: str, marker: str) -> None:
    """The text keeps its own final backslash: not dropped, not doubled."""
    assert marker + "\\" in stream
    assert marker + "\\\\" not in stream


def test_a_final_backslash_is_kept_exactly_once_in_errors_and_status(
    runner: CliRunner,
    configure_qbit_backend,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from qbit_ops.cli import rendering

    configure_qbit_backend(
        client_error=QbitConnectionError("Path ended in C:\\")
    )
    result = runner.invoke(app, ["status"])
    _assert_one_final_backslash(result.stdout + result.stderr, "in C:")

    rendering.print_error("Path ended in D:\\")
    _assert_one_final_backslash(capsys.readouterr().err, "in D:")


def test_a_final_backslash_is_kept_exactly_once_in_tables_and_explain(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from datetime import UTC, datetime

    from qbit_core.features.explain import (
        Evidence,
        ExplanationFinding,
        ExplanationReport,
        ExplanationSeverity,
    )
    from qbit_ops.cli import rendering

    rendering.print_table(
        "Title",
        ["Cell", "List"],
        [["simple E:\\", ["first F:\\", "second G:\\"]]],
    )
    out = capsys.readouterr().out
    for marker in ("simple E:", "first F:", "second G:"):
        _assert_one_final_backslash(out, marker)

    rendering.render_explanation(
        ExplanationReport(
            schema_version="1",
            generated_at=datetime(2026, 1, 1, tzinfo=UTC),
            target_type="tracker",
            target_identity="tracker.example\\",
            summary="summary H:\\",
            findings=(
                ExplanationFinding(
                    code="x",
                    severity=ExplanationSeverity.WARNING,
                    title="title I:\\",
                    explanation="explanation J:\\",
                    evidence=(Evidence("n", "label", "value K:\\", "t"),),
                    limitations=("limit L:\\",),
                    next_commands=("qbit-ops explain tracker M:\\",),
                ),
            ),
            overall_severity=ExplanationSeverity.WARNING,
        )
    )
    out = capsys.readouterr().out
    for marker in (
        "tracker.example",
        "summary H:",
        "title I:",
        "explanation J:",
        "value K:",
        "limit L:",
        "explain tracker M:",
    ):
        _assert_one_final_backslash(out, marker)


@pytest.mark.parametrize("command", ["add-if-present", "replace"])
def test_ambiguous_source_candidates_are_neutralized_on_six_lines(
    runner: CliRunner,
    configure_qbit_backend,
    command: str,
) -> None:
    # Parsing drops the line break and the tab, and keeps the other two.
    source = "ho\nst\x1bfor\tged\x9b2j"
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(), make_torrent(hash="b" * 40)],
            trackers_by_hash={
                make_torrent()["hash"]: [{"url": source + "/one", "status": 2}],
                "b" * 40: [{"url": source + "/two", "status": 2}],
            },
        )
    )

    result = runner.invoke(
        app,
        [
            "trackers",
            command,
            "--source",
            source,
            "--target",
            "https://other.example/announce",
        ],
    )

    _assert_no_control_characters(result.stderr)
    assert "host\\x1bforged\\x9b2j" in result.stderr
    assert len(result.stderr.splitlines()) == 6


def test_chosen_styles_alone_are_kept_on_a_coloured_console(
    styled_consoles: tuple[io.StringIO, io.StringIO],
) -> None:
    from qbit_ops.cli import rendering

    rendering.print_notice("Added 3 trackers to /data/dl")
    rendering.print_error("Failed for 7 torrents")
    rendering.print_summary({"Name": "x"}, title="Torrent: 2024")
    rendering.print_table("Matching 5", ["Name"], [["x"]])
    out, err = (stream.getvalue() for stream in styled_consoles)

    assert "Added 3 trackers to /data/dl\n" in out
    assert "\x1b[1;31m✗ ERROR\x1b[0m Failed for 7 torrents\n" in err
    # Both table titles keep Rich's italic title style.
    assert out.count("\x1b[3m") == 2
    assert "\x1b[1;36mName" in out


# --- 12: a reader that closes the pipe leaves no trace --------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["torrents", "list", "--format", "lines"],
        ["torrents", "list", "--format", "csv"],
        ["torrents", "list", "--format", "json"],
        ["torrents", "list", "--format", "jsonl"],
        ["status", "--watch", "--format", "jsonl"],
    ],
    ids=["lines", "csv", "json", "jsonl", "watch"],
)
@pytest.mark.parametrize("torrents", [1, 2_000], ids=["short", "long"])
def test_a_closed_pipe_ends_the_command_without_a_word(
    tmp_path: Path, argv: list[str], torrents: int
) -> None:
    script = (
        "import sys\n"
        "from qbit_ops.cli import error_boundary\n"
        "from qbit_ops.cli.app import app\n"
        "from tests.support import FakeQbitClient, make_config, make_torrent\n"
        "client = FakeQbitClient(torrents=[\n"
        "    make_torrent(hash=f'{number:040x}')\n"
        f"    for number in range({torrents})\n"
        "])\n"
        "error_boundary.create_qbit_client = lambda **_: client\n"
        "error_boundary.load_qbit_config = make_config\n"
        "app(sys.argv[1:])\n"
    )
    root = Path(__file__).resolve().parent.parent
    reader, writer = os.pipe()
    os.close(reader)
    try:
        result = subprocess.run(
            [sys.executable, "-c", script, *argv],
            stdout=writer,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
            cwd=tmp_path,
            env={
                **os.environ,
                "PYTHONPATH": os.pathsep.join([str(root), str(root / "src")]),
                "HOME": str(tmp_path),
                "XDG_CONFIG_HOME": str(tmp_path),
            },
        )
    finally:
        os.close(writer)

    assert (result.returncode, result.stderr) == (1, "")


_INFO = "/api/v2/torrents/info"


class _FailingReads(_FakeQbit):
    """Answers every torrent listing with `status`, and 403 to a request
    holding neither the session cookie nor a key."""

    status = 500

    def _answer_to(
        self, request: tuple[str, str], body: bytes, cookie: str | None
    ) -> tuple[int, bytes] | None:
        if request[1] != _INFO:
            return super()._answer_to(request, body, cookie)
        known = cookie or "authorization" in self.received[-1][2]
        return (self.status if known else 403, b"")


@pytest.fixture
def failing_reads(monkeypatch: pytest.MonkeyPatch) -> Iterator[_FailingReads]:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    server = _FailingReads()
    try:
        yield server
    finally:
        server.close()


def _session(server: _FakeQbit, credential: str) -> QbitConfig:
    host = f"http://127.0.0.1:{server.port}"
    if credential == "key":
        return QbitConfig(host=host, api_key="qbt_" + "a" * 28)
    return QbitConfig(host=host, username="someone", password="a-password")


@pytest.mark.parametrize("credential", ["password", "key"])
@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_a_server_failure_is_never_read_as_refused_credentials(
    failing_reads: _FailingReads, status: int, credential: str
) -> None:
    failing_reads.status = status
    client = create_qbit_client(_session(failing_reads, credential))

    with pytest.raises(qbittorrentapi.APIError) as raised:
        client.torrents_info()

    assert getattr(raised.value, "http_status_code", None) == status
    assert failing_reads.logins == (1 if credential == "password" else 0)


_REFUSED = "authentication_failed"
_UNAVAILABLE = "qbittorrent_unavailable"

# What a read gets; then its code, whether it got no answer at all, and
# whether it ends a reading on a password session and with a key.
_CLASSIFIED: dict[str, tuple[Answer, str, bool, bool, bool]] = {
    "401": ((401, "no"), _REFUSED, False, False, True),
    "403": ((403, "Forbidden"), _REFUSED, False, False, True),
    "404": ((404, "no"), _UNAVAILABLE, False, False, False),
    "409": ((409, "no"), _UNAVAILABLE, False, False, False),
    "500": ((500, "no"), _UNAVAILABLE, False, False, False),
    "502": ((502, "no"), _UNAVAILABLE, True, True, True),
    "503": ((503, "no"), _UNAVAILABLE, True, True, True),
    "504": ((504, "no"), _UNAVAILABLE, True, True, True),
    "524": ((524, "no"), _UNAVAILABLE, True, True, True),
    "cut": ("cut", _UNAVAILABLE, True, True, True),
    "timeout": ("slow", _UNAVAILABLE, True, True, True),
    "unreadable": (
        (200, "<html>a page</html>"),
        _UNAVAILABLE,
        False,
        False,
        False,
    ),
}


@pytest.fixture
def answering(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Server]:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    server = _Server()
    thread = threading.Thread(
        target=server.serve_forever, args=(0.01,), daemon=True
    )
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("credential", ["password", "key"])
@pytest.mark.parametrize("case", _CLASSIFIED)
def test_a_failed_read_is_classified_one_way(
    answering: _Server, case: str, credential: str
) -> None:
    answer, code, no_answer, ends_password, ends_key = _CLASSIFIED[case]
    address = f"someone:UNMISTAKABLE-userinfo@127.0.0.1:{answering.server_port}"
    config = (
        QbitConfig(host=f"http://{address}", api_key=_KEY)
        if credential == "key"
        else QbitConfig(
            host=f"http://{address}",
            username="someone",
            password="a-password",
        )
    )
    client = create_qbit_client(
        config, request_timeout=_TIMEOUT if answer == "slow" else _PATIENCE
    )
    answering.failing = {"torrents/info": answer}

    with pytest.raises(qbittorrentapi.APIError) as raised:
        client.torrents_info()

    error = raised.value
    failure = classify_recoverable_qbit_failure(error)
    assert failure is not None
    assert failure.code == code
    assert is_connection_lost(error) is no_answer
    answered = case.isdigit() and not no_answer
    assert is_error_answer(error) is answered
    ends = ends_key if credential == "key" else ends_password
    assert ends_the_reading(error) is ends
    said = f"{failure.message} {failure_text(error)}"
    assert "UNMISTAKABLE" not in said
    assert "127.0.0.1" not in said

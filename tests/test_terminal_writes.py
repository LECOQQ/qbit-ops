"""Third-party text reaches the terminal as literal text."""

from __future__ import annotations

import csv
import io
import json
import re

import pytest
from typer.testing import CliRunner

from qbit_ops.cli import rendering
from qbit_ops.cli.app import app
from tests.support import FakeQbitClient, make_torrent

# Not a colour sequence, which the test runner would strip by itself.
CONTROLS = "a\x1b]0;x\x07b\nforged"
VISIBLE = "a\\x1b]0;x\\x07b\\x0aforged"


@pytest.fixture
def runner() -> CliRunner:
    return CliRunner()


@pytest.mark.parametrize(
    ("argv", "value", "visible"),
    [
        (["torrents", "inspect", "--hash"], CONTROLS, VISIBLE),
        (["explain", "torrent", "--hash"], CONTROLS, VISIBLE),
        # A tracker is reduced to its host, which drops line breaks itself.
        (["explain", "tracker", "--tracker"], "a\x07b\x1bc", "a\\x07b\\x1bc"),
        (["torrents", "list", "--category"], CONTROLS, VISIBLE),
    ],
    ids=["inspect", "explain-torrent", "explain-tracker", "filter-line"],
)
def test_a_line_repeating_a_value_shows_its_control_characters(
    runner: CliRunner,
    configure_qbit_backend,
    argv: list[str],
    value: str,
    visible: str,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=[make_torrent()]))

    result = runner.invoke(app, [*argv, value])

    assert visible in result.stdout
    assert "\x1b" not in result.stdout
    assert "\x07" not in result.stdout
    assert not any(
        line.startswith("forged") for line in result.stdout.splitlines()
    )


def test_an_ambiguous_short_hash_cannot_start_a_line(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(hash=f"ab\nFORGED{suffix}", name=suffix)
                for suffix in ("one", "two")
            ]
        )
    )

    result = runner.invoke(app, ["torrents", "pause", "--hash", "ab"])

    assert "ab\\x0aFORGED" in result.stderr
    assert not any(
        line.startswith("FORGED") for line in result.stderr.splitlines()
    )


def test_a_progress_description_keeps_brackets_and_markup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    description = "Testing http://[fd00::1]:8080 [bold]x[/bold]"
    bar = io.StringIO()
    monkeypatch.setattr(
        rendering,
        "err_console",
        rendering._SafeConsole(file=bar, force_terminal=True, width=200),
    )

    with rendering.transient_progress(description, enabled=True) as advance:
        advance(1, 2)

    assert description in re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", bar.getvalue())


@pytest.mark.parametrize("output_format", ["json", "jsonl", "csv"])
def test_a_machine_output_keeps_the_value_unchanged(
    runner: CliRunner, configure_qbit_backend, output_format: str
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(torrents=[make_torrent(name=CONTROLS)])
    )

    result = runner.invoke(
        app,
        ["torrents", "list", "--format", output_format],
        color=True,
    )

    assert result.exit_code == 0, result.output
    if output_format == "csv":
        rows = list(csv.DictReader(io.StringIO(result.stdout)))
    else:
        rows = json.loads(result.stdout)["torrents"]
    assert rows[0]["name"] == CONTROLS


def _listed_csv_name(
    runner: CliRunner, configure_qbit_backend, name: str
) -> str:
    configure_qbit_backend(
        client=FakeQbitClient(torrents=[make_torrent(name=name)])
    )

    result = runner.invoke(app, ["torrents", "list", "--format", "csv"])

    assert result.exit_code == 0, result.output
    return list(csv.DictReader(io.StringIO(result.stdout)))[0]["name"]


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        (CONTROLS, VISIBLE),
        ("a\x1b[2Jb\rc", "a\\x1b[2Jb\\x0dc"),
        ("a\x9b2Jb\u202ec", "a\\x9b2Jb\\u202ec"),
        ("\t=1+1", "'\\x09=1+1"),
    ],
    ids=["osc", "csi", "c1-and-bidi", "formula"],
)
def test_a_csv_on_a_terminal_shows_its_control_characters(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    shown: str,
) -> None:
    monkeypatch.setattr(rendering, "output_is_a_terminal", lambda: True)

    assert _listed_csv_name(runner, configure_qbit_backend, name) == shown


def test_a_csv_in_a_pipe_keeps_a_colour_sequence(
    runner: CliRunner, configure_qbit_backend
) -> None:
    name = "a\x1b[31mb"

    assert _listed_csv_name(runner, configure_qbit_backend, name) == name


@pytest.mark.parametrize("terminal", [True, False], ids=["terminal", "pipe"])
def test_a_csv_spells_out_what_no_output_can_encode(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    terminal: bool,
) -> None:
    monkeypatch.setattr(rendering, "output_is_a_terminal", lambda: terminal)

    name = _listed_csv_name(runner, configure_qbit_backend, "a\udc9bb")

    assert name == "a\\udc9bb"

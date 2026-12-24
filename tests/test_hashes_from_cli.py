"""`torrents list --format lines` and `--hashes-from` at the CLI."""

import pytest
from typer.testing import CliRunner

from qbit_ops.cli.app import app
from tests.support import FakeQbitClient

runner = CliRunner()

FIRST = "a" * 40
SECOND = "b" * 40
HOSTILE_NAME = "Alpha\n" + FIRST + "\x1b]0;title\x07\u2028end\u2029tail\u202e"


def _use_client(monkeypatch: pytest.MonkeyPatch, client: object) -> None:
    monkeypatch.setattr(
        "qbit_ops.cli.error_boundary.create_qbit_client", lambda: client
    )


def test_lines_print_one_line_per_torrent_hash_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeQbitClient(
        torrents=[
            {"hash": SECOND, "name": HOSTILE_NAME, "state": "uploading"},
            {"hash": FIRST, "name": "Beta", "state": "stoppedUP"},
        ],
        trackers_by_hash={},
    )
    _use_client(monkeypatch, client)

    result = runner.invoke(app, ["torrents", "list", "--format", "lines"])

    assert result.exit_code == 0, result.output
    lines = result.stdout.removesuffix("\n").split("\n")
    assert result.stdout.splitlines() == lines
    assert [line.split()[0] for line in lines] == [SECOND, FIRST]
    assert "Alpha" in lines[0] and "tail" in lines[0]
    assert not set("\x1b\x07\u202e") & set(result.stdout)


def test_lines_limit_and_sort(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeQbitClient(
        torrents=[
            {"hash": FIRST, "name": "Beta"},
            {"hash": SECOND, "name": "Alpha"},
        ],
        trackers_by_hash={},
    )
    _use_client(monkeypatch, client)

    limited = runner.invoke(
        app, ["torrents", "list", "--format", "lines", "--limit", "1"]
    )
    sorted_lines = runner.invoke(
        app, ["torrents", "list", "--format", "lines", "--sort", "size"]
    )

    assert [line.split()[0] for line in limited.stdout.splitlines()] == [SECOND]
    assert sorted_lines.exit_code == 1
    assert "--sort is not supported with --format lines" in sorted_lines.output

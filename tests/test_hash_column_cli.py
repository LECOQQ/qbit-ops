"""A full torrent hash stays on one line, so it can be selected and copied."""

import re

import pytest
from typer.testing import CliRunner

from qbit_ops.cli import rendering
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from tests.support import FakeQbitClient, make_torrent

TORRENT_HASH = "abc123def456000000000000000000000000000a"
NAME = "A.Rather.Long.Torrent.Name.2024.1080p.WEB-DL.x265-GROUP"
TRACKER = "https://tracker.example/announce"

_HASH_TABLES = [
    ["torrents", "list"],
    ["torrents", "search", "Rather", "--verbose"],
    ["trackers", "inspect", "--tracker", TRACKER],
    ["torrents", "pause", "--all", "--verbose"],
    ["torrents", "delete", "--all", "--verbose"],
    [
        "trackers",
        "replace",
        "--source",
        TRACKER,
        "--target",
        "https://other.example/announce",
        "--verbose",
    ],
]


def _run(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    width: int,
) -> str:
    monkeypatch.setattr(rendering.console, "width", width)
    torrent = make_torrent(
        hash=TORRENT_HASH,
        name=NAME,
        category="movies-archive",
        state="stalledUP",
        ratio=1.25,
    )
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[torrent],
            trackers_by_hash={
                TORRENT_HASH: [{"url": TRACKER, "status": 2, "msg": ""}]
            },
        )
    )
    result = runner.invoke(app, argv)
    assert result.exit_code == ExitCode.SUCCESS, result.output
    return result.stdout


@pytest.mark.parametrize("width", [80, 100])
@pytest.mark.parametrize("argv", _HASH_TABLES, ids=lambda argv: argv[1])
def test_a_hash_is_never_folded_or_cut(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    width: int,
) -> None:
    out = _run(runner, configure_qbit_backend, monkeypatch, argv, width)

    assert TORRENT_HASH in out, out


@pytest.mark.parametrize(
    ("width", "whole"),
    [
        (80, ["100.0%", "1.25"]),
        (100, ["movies-archive", "stalledUP", "100.0%", "1.25"]),
    ],
)
def test_the_name_gives_way_before_the_short_columns(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    width: int,
    whole: list[str],
) -> None:
    out = _run(
        runner, configure_qbit_backend, monkeypatch, ["torrents", "list"], width
    )

    assert NAME not in out
    for value in (TORRENT_HASH, *whole):
        assert value in out, out


def test_a_terminal_too_narrow_for_a_hash_folds_it_uncut(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = _run(
        runner,
        configure_qbit_backend,
        monkeypatch,
        ["torrents", "delete", "--all", "--verbose"],
        40,
    )

    assert not re.search(r"abc123[0-9a-f]*…", out), out
    # The hash is the last column: each of its lines ends the output line.
    below = out.split("Hash")[-1].replace("│", " ").splitlines()
    pieces = [line.split()[-1] for line in below if line.strip()]
    assert TORRENT_HASH in "".join(pieces), out

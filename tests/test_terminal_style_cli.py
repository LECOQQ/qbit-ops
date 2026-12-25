"""Only the styles qbit-ops chooses colour a terminal."""

import io
import re

import pytest
from typer.testing import CliRunner

from qbit_core.shared.execution import MutationStatus
from qbit_core.shared.selection import ResolvedTorrent
from qbit_ops.cli import rendering
from qbit_ops.cli.app import app
from tests.support import FakeQbitClient, make_torrent

_SGR = re.compile(r"\x1b\[([0-9;]*)m")
_OTHER_CODES = re.compile(r"\x1b\][^\x1b]*\x1b\\|\x1b\[[0-9;?]*[a-ln-zA-Z]")

_HASH = "0123456789abcdef0123456789abcdef01234567"
# Everything Rich would repaint on its own.
_SAMPLE = (
    "tracker-dead.invalid:6969 192.0.2.7:8080 [2001:db8::1]:51413 "
    "/data/dl/a.mkv 42 3.5 torrent(s) 2026-12-25 12:30:00 True None "
    "'quoted' " + _HASH
)


def _styled_runs(output: str) -> set[str]:
    """The texts a style covers, borders and padding left out."""
    runs: set[str] = set()
    styled = False
    for index, piece in enumerate(_SGR.split(_OTHER_CODES.sub("", output))):
        if index % 2:
            styled = piece not in {"", "0"}
        elif styled and piece.strip():
            runs.add(piece.strip())
    return runs


@pytest.fixture
def consoles(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[io.StringIO, io.StringIO]:
    buffers = io.StringIO(), io.StringIO()
    for name, buffer in zip(("console", "err_console"), buffers, strict=True):
        monkeypatch.setattr(
            rendering,
            name,
            rendering._SafeConsole(
                file=buffer,
                force_terminal=True,
                color_system="standard",
                no_color=False,
                width=500,
            ),
        )
    return buffers


def test_the_console_leaves_a_plain_string_alone(
    consoles: tuple[io.StringIO, io.StringIO],
) -> None:
    rendering.console.print(_SAMPLE)

    assert _styled_runs(consoles[0].getvalue()) == set()


def test_a_notice_takes_no_colour(
    consoles: tuple[io.StringIO, io.StringIO],
) -> None:
    rendering.print_notice(f"{_SAMPLE} https://host.invalid/path")

    assert _styled_runs(consoles[0].getvalue()) == set()


def test_a_message_colours_its_marker_only(
    consoles: tuple[io.StringIO, io.StringIO],
) -> None:
    candidates = (ResolvedTorrent(hash=_HASH, name=_SAMPLE),)

    rendering.print_warning(_SAMPLE)
    rendering.print_error(_SAMPLE)
    rendering.print_ambiguous_hash_error("0123", candidates)

    assert _styled_runs(consoles[1].getvalue()) == {"⚠", "✗ ERROR"}


def test_a_table_colours_its_headings_only(
    consoles: tuple[io.StringIO, io.StringIO],
) -> None:
    rendering.print_summary(
        {"save path": _SAMPLE, "status": MutationStatus.APPLIED},
        title="Torrent: 2026",
    )
    rendering.print_table("Matching 5", ["Info"], [[_SAMPLE]])

    assert _styled_runs(consoles[0].getvalue()) == {
        "Torrent: 2026",
        "save path",
        "status",
        "APPLIED",
        "Matching 5",
        "Info",
    }


def test_an_explained_torrent_takes_no_colour(
    runner: CliRunner,
    configure_qbit_backend,
    consoles: tuple[io.StringIO, io.StringIO],
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(
                    name="Debian 12.5 (amd64) /iso",
                    state="stalledDL",
                    progress=0.5,
                )
            ],
            trackers_by_hash={
                _HASH: [
                    {
                        "url": "udp://tracker-dead.invalid:6969/announce",
                        "status": 4,
                        "msg": "host not found 192.0.2.7:8080",
                    }
                ]
            },
        )
    )

    runner.invoke(app, ["explain", "torrent", "--hash", _HASH])

    out = consoles[0].getvalue()
    assert "tracker-dead.invalid:6969" in out
    assert _styled_runs(out) == set()


def test_a_delete_colours_its_headings_and_the_space_it_frees(
    runner: CliRunner,
    configure_qbit_backend,
    consoles: tuple[io.StringIO, io.StringIO],
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(
                    hash=f"{number:040x}",
                    name=f"Debian 12.{number} /iso",
                    save_path="/data/dl",
                    content_path=f"/data/dl/{number}.iso",
                    completed=3 * 1024**3,
                )
                for number in range(12)
            ]
        )
    )

    result = runner.invoke(
        app,
        [
            "torrents",
            "delete",
            "--all",
            "--with-data",
            "--no-dry-run",
            "--yes",
        ],
    )

    assert result.exit_code == 0, result.output
    out = consoles[0].getvalue()
    plain = _SGR.sub("", out)
    assert "Deleted 12 torrent(s):" in plain
    assert "... and 2 more" in plain
    freed = re.search(r"Frees (.+?) of ", plain)
    assert freed is not None
    assert freed.group(1).endswith("GiB")
    assert _styled_runs(out) == {
        # The summary: its title, its keys and the status.
        "Summary",
        "action",
        "selector",
        "value",
        "scanned",
        "matched",
        "modified",
        "skipped",
        "with data",
        "status",
        "APPLIED",
        freed.group(1),
    }

"""A name stays readable and a full torrent hash can be selected and copied,
and no short value is cut to make room for them."""

import ast
import re
from collections.abc import Iterator
from itertools import takewhile
from pathlib import Path

import pytest
from typer.testing import CliRunner

import qbit_ops.cli
from qbit_ops.cli import rendering
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from tests.support import FakeQbitClient, make_torrent

FIRST_HASH = "abc123def456000000000000000000000000000a"
SECOND_HASH = "fed654cba321111111111111111111111111111b"
SHORT_NAMES = ("Show.A", "Show.B")
LONG_NAMES = (
    "A.Rather.Long.Show.Name.2024.1080p.WEB-DL.x265.HDR-GROUPNAME",
    "B.Rather.Long.Show.Name.2024.1080p.WEB-DL.x265.HDR-GROUPNAME",
)
TRACKER = "https://tracker.example/announce"

_COMMANDS = {
    "list": ["torrents", "list"],
    "search": ["torrents", "search", "how", "--verbose"],
    "inspect": ["trackers", "inspect", "--tracker", TRACKER],
    "pause": ["torrents", "pause", "--all", "--verbose"],
    "delete": ["torrents", "delete", "--all", "--verbose"],
    "replace": [
        "trackers",
        "replace",
        "--source",
        TRACKER,
        "--target",
        "https://other.example/announce",
        "--verbose",
    ],
}
# The short values each table shows for the two torrents below.
_SHORT_VALUES = {
    "list": ["10.4%", "100.0%", "1.25", "stalledUP"],
    "search": ["10.4%", "100.0%", "1.25", "stalledUP", "substring"],
    "inspect": ["10.4%", "100.0%", "1.25", "stalledUP"],
    "pause": ["would_pause"],
    "delete": ["would_delete"],
    "replace": ["would_replace"],
}


def _run(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    width: int,
    names: tuple[str, str] = LONG_NAMES,
    state: str = "stalledUP",
    category: str = "movies-archive",
) -> str:
    monkeypatch.setattr(rendering.console, "width", width)
    torrents = [
        make_torrent(
            hash=torrent_hash,
            name=name,
            category=category,
            state=state,
            progress=progress,
            ratio=1.25,
        )
        for torrent_hash, name, progress in zip(
            (FIRST_HASH, SECOND_HASH), names, (0.104, 1.0), strict=True
        )
    ]
    trackers = [{"url": TRACKER, "status": 2, "msg": ""}]
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=torrents,
            trackers_by_hash={FIRST_HASH: trackers, SECOND_HASH: trackers},
        )
    )
    result = runner.invoke(app, _COMMANDS[command])
    assert result.exit_code == ExitCode.SUCCESS, result.output
    return result.stdout


def _hash_column(out: str) -> str:
    """Join what the Hash column holds, line after line, folded or not."""
    lines = out.splitlines()
    header = next(i for i, line in enumerate(lines) if "Hash" in line)
    start = lines[header].index("Hash")
    # What follows some tables is not part of the column.
    after = re.compile("Summary|Nothing was changed")
    rows = takewhile(lambda line: not after.search(line), lines[header:])
    pieces = (re.match(r"[0-9a-f]*", line[start:]) for line in rows)
    return "".join(piece.group() for piece in pieces if piece)


@pytest.mark.parametrize(
    "names", [SHORT_NAMES, LONG_NAMES], ids=["short", "long"]
)
@pytest.mark.parametrize(
    ("command", "width"),
    [
        *(
            (command, width)
            for command in ("list", "pause", "delete", "replace")
            for width in (80, 100)
        ),
        ("inspect", 100),
    ],
)
def test_a_hash_is_whole_from_80_columns_beside_whole_short_values(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    width: int,
    names: tuple[str, str],
) -> None:
    out = _run(
        runner, configure_qbit_backend, monkeypatch, command, width, names
    )

    for value in (FIRST_HASH, SECOND_HASH, *_SHORT_VALUES[command]):
        assert value in out, out
    # Over its hash, a name has as much room as it.
    for name in names:
        assert name[:39] in out, out


@pytest.mark.parametrize(
    "names", [SHORT_NAMES, LONG_NAMES], ids=["short", "long"]
)
def test_a_verbose_search_hash_is_whole_from_100_columns(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    names: tuple[str, str],
) -> None:
    out = _run(
        runner, configure_qbit_backend, monkeypatch, "search", 100, names
    )

    for value in (FIRST_HASH, SECOND_HASH, *_SHORT_VALUES["search"]):
        assert value in out, out


@pytest.mark.parametrize(
    "names", [SHORT_NAMES, LONG_NAMES], ids=["short", "long"]
)
@pytest.mark.parametrize(
    ("command", "width", "state"),
    [
        # Eight columns: the short ones alone do not fit beside a hash.
        ("search", 80, "stalledUP"),
        ("inspect", 80, "stalledUP"),
        ("inspect", 80, "checkingResumeData"),
    ],
)
def test_a_hash_folds_rather_than_cut_a_short_value(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    width: int,
    state: str,
    names: tuple[str, str],
) -> None:
    out = _run(
        runner,
        configure_qbit_backend,
        monkeypatch,
        command,
        width,
        names,
        state,
    )

    values = [v for v in _SHORT_VALUES[command] if v != "stalledUP"]
    for value in (state, *values):
        assert value in out, out
    assert _hash_column(out) == FIRST_HASH + SECOND_HASH, out


@pytest.mark.parametrize(
    ("command", "whole"),
    [
        # What these tables showed whole at 60 columns before the hash was
        # kept on one line.
        ("list", ["10.4%", "100.0%", "1.25"]),
        ("search", ["1.25"]),
        ("inspect", ["10.4%", "1.25"]),
        ("replace", []),
    ],
)
def test_below_80_columns_a_hash_folds_and_short_values_stay(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    whole: list[str],
) -> None:
    out = _run(runner, configure_qbit_backend, monkeypatch, command, 60)

    for value in whole:
        assert value in out, out
    assert not re.search(r"(abc1|fed6)[0-9a-f]*…", out), out
    assert _hash_column(out) == FIRST_HASH + SECOND_HASH, out


@pytest.mark.parametrize("command", ["list", "replace"])
def test_a_long_name_does_not_cost_a_table_its_borders(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    out = _run(runner, configure_qbit_backend, monkeypatch, command, 120)

    # Rich draws thin borders on a legacy Windows console.
    border = "│" if rendering.console.legacy_windows else "┃"
    assert border in out, out
    assert LONG_NAMES[0][:39] in out, out
    for value in (FIRST_HASH, *_SHORT_VALUES[command]):
        assert value in out, out


@pytest.mark.parametrize(("width", "shown"), [(100, 32), (80, 10)])
def test_a_wide_text_gives_way_before_a_hash_folds(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    width: int,
    shown: int,
) -> None:
    names = ("Some.Show.S01A", "Some.Show.S01B")
    category = "movies-archive-of-the-whole-year"
    out = _run(
        runner,
        configure_qbit_backend,
        monkeypatch,
        "list",
        width,
        names,
        category=category,
    )

    for value in (*names, FIRST_HASH, SECOND_HASH, category[: shown - 1]):
        assert value in out, out


# The widest value of each column shown beside a name and a hash.
_WIDEST = {
    "#": "100",
    "Action": "would_remove_source",
    "Baseline": "movies-archive-of-the-whole-year",
    "Category": "movies-archive-of-the-whole-year",
    "Detail": "movies-archive-of-the-whole-year",
    "Field": "category",
    "Info": "1 replaced, 0 removed",
    "Match": "substring",
    "Matching Endpoints": "critical https path=/<secret> query=passkey",
    "Progress": "100.0%",
    "Ratio": "12.35",
    "Size": "100.0 GiB",
    "State": "checkingResumeData",
    "Status": "already present",
    "Tags Added": "one, another, and-a-longer-tag",
    "Tags Removed": "one, another, and-a-longer-tag",
    "Target": "movies-archive-of-the-whole-year",
    "Trackers": "12",
    "Trackers Added": "tracker.example, tracker.other.example",
    "Trackers Removed": "tracker.example, tracker.other.example",
    "Type": "magnet",
    "URLs": "12",
}


def _tables_with_a_hash() -> Iterator[list[str]]:
    """The columns of every table of the CLI that shows a hash."""
    for path in sorted(Path(qbit_ops.cli.__file__).parent.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.List):
                columns = [
                    str(item.value)
                    for item in node.elts
                    if isinstance(item, ast.Constant)
                ]
                if "Hash" in columns:
                    yield columns


@pytest.mark.parametrize("columns", _tables_with_a_hash(), ids=" ".join)
def test_every_table_keeps_a_readable_name_in_80_columns(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    columns: list[str],
) -> None:
    values = _WIDEST | {"Name": LONG_NAMES[0], "Hash": FIRST_HASH}
    monkeypatch.setattr(rendering.console, "width", 80)

    rendering.print_table("Title", columns, [[values[c] for c in columns]])

    out = capsys.readouterr().out
    # The last cell shown of a cut name is its ellipsis.
    assert LONG_NAMES[0][: rendering._READABLE_TEXT_WIDTH - 1] in out, out
    texts = rendering._TEXT_COLUMNS | rendering._PHRASE_COLUMNS
    for column in {*columns} - texts - {"Hash"}:
        assert values[column] in out, out


def test_a_hash_stays_whole_when_the_short_values_do_not_fit(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    values = _WIDEST | {
        "Instance": "seedbox-in-the-attic",
        "Name": LONG_NAMES[0],
        "Hash": FIRST_HASH,
    }
    columns = ["Instance", "Name", "Hash", "State", "Progress", "Size"]
    monkeypatch.setattr(rendering.console, "width", 60)

    rendering.print_table("Title", columns, [[values[c] for c in columns]])

    out = capsys.readouterr().out
    pieces = re.findall(r"^ .*?(?<![^ ])([0-9a-f]+) *$", out, re.MULTILINE)
    assert "".join(pieces) == FIRST_HASH, out


def test_a_terminal_too_narrow_for_a_hash_folds_it_uncut(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = _run(runner, configure_qbit_backend, monkeypatch, "delete", 40)

    assert not re.search(r"(abc1|fed6)[0-9a-f]*…", out), out
    assert _hash_column(out) == FIRST_HASH + SECOND_HASH, out

"""Test hash-centric torrent selection at the CLI level."""

import json
from typing import Any

import pytest
import requests
from qbittorrentapi import Forbidden403Error, HTTP5XXError
from typer.testing import CliRunner

from qbit_core.features.torrents import plan_bulk_torrent_action
from qbit_core.shared.sorting import TorrentSortField
from qbit_ops.cli import rendering
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from tests.support import FakeQbitClient, make_interactive, make_torrent

TORRENT_A_HASH = "abc123def456000000000000000000000000000a"
TORRENT_B_HASH = "abc987fed654000000000000000000000000000b"
UNIQUE_HASH = "zz00112233ff000000000000000000000000000c"


def _collapse_whitespace(text: str) -> str:
    """Undo Rich's terminal-width line wrapping for substring checks."""
    return "".join(text.split())


def test_inspect_shows_a_whole_name_and_values_people_read(
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    name = "Example.Documentary." * 6 + "2026.mkv"
    torrent = make_torrent(
        hash=UNIQUE_HASH, name=name, size=4 * 1024**3, added_on=1_793_561_542
    )
    configure_qbit_backend(client=FakeQbitClient(torrents=[torrent]))
    monkeypatch.setattr(rendering.console, "width", 80)

    result = runner.invoke(app, ["torrents", "inspect", "--hash", UNIQUE_HASH])

    assert result.exit_code == 0, result.output
    assert name in _collapse_whitespace(result.stdout)
    assert UNIQUE_HASH in result.stdout
    assert "4.0 GiB" in result.stdout
    assert "2026-11-01 19:32:22 UTC" in result.stdout


# The column of each field, and what it says of the torrent below.
_SHOWN_WHEN_SORTED = {
    TorrentSortField.NAME: ("Name", "Alpha"),
    TorrentSortField.STATE: ("State", "uploading"),
    TorrentSortField.PROGRESS: ("Progress", "100.0%"),
    TorrentSortField.DOWN: ("Down", "3.0 MiB/s"),
    TorrentSortField.UP: ("Up", "5.0 MiB/s"),
    TorrentSortField.RATIO: ("Ratio", "1.50"),
    TorrentSortField.CATEGORY: ("Category", "linux"),
    TorrentSortField.SEEDS: ("Seeds", "77"),
    TorrentSortField.SIZE: ("Size", "4.0 GiB"),
    TorrentSortField.ADDED_ON: ("Added", "2026-11-01 UTC"),
    TorrentSortField.SEEDING_TIME: ("Seeded", "2d 3h"),
    TorrentSortField.FREED: ("Frees", "unknown"),
    TorrentSortField.WASTED: ("Wasted", "9.0 MiB"),
}


@pytest.mark.parametrize("field", TorrentSortField)
def test_the_list_shows_the_field_it_is_sorted_by(
    field: TorrentSortField,
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    torrent = make_torrent(
        hash=UNIQUE_HASH,
        name="Alpha",
        state="uploading",
        category="linux",
        progress=1,
        ratio=1.5,
        size=4 * 1024**3,
        added_on=1_793_561_542,
        seeding_time=2 * 86400 + 3 * 3600,
        dlspeed=3 * 1024**2,
        upspeed=5 * 1024**2,
        num_complete=77,
        total_wasted=9 * 1024**2,
    )
    configure_qbit_backend(client=FakeQbitClient(torrents=[torrent]))
    monkeypatch.setattr(rendering.console, "width", 80)

    result = runner.invoke(app, ["torrents", "list", "--sort", field])

    assert result.exit_code == 0, result.output
    column, value = _SHOWN_WHEN_SORTED[field]
    assert column in result.stdout and value in result.stdout


def test_inspect_resolves_a_unique_hash_prefix(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash=UNIQUE_HASH, name="Debian ISO")],
        ),
    )

    result = runner.invoke(
        app,
        ["torrents", "inspect", "--hash", "zz0011"],
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert UNIQUE_HASH in _collapse_whitespace(result.stdout)
    assert "Debian ISO" in result.stdout


def test_pause_with_unique_hash_prefix_selects_one_torrent(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A_HASH, name="A", state="uploading"),
            make_torrent(hash=UNIQUE_HASH, name="B", state="uploading"),
        ],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "pause", "--hash", "zz0011", "--no-dry-run"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert client.paused_hashes == [[UNIQUE_HASH]]


def test_pause_with_ambiguous_hash_performs_no_mutation(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A_HASH, name="Debian ISO"),
            make_torrent(hash=TORRENT_B_HASH, name="Debian live image"),
        ],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "pause", "--hash", "abc", "--no-dry-run"],
    )

    assert result.exit_code == ExitCode.ERROR
    assert client.paused_hashes == []
    assert "matches" in result.stderr
    assert "Debian ISO" in result.stderr
    assert "Debian live image" in result.stderr
    assert "longer prefix" in result.stderr


def test_pause_with_ambiguous_hash_keeps_a_bracketed_candidate_name_literal(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    """A candidate name in the ambiguous-hash error list is the same
    third-party text as any other rendered torrent name."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A_HASH, name="A [bold red]FAKE[/] B"),
            make_torrent(hash=TORRENT_B_HASH, name="Debian live image"),
        ],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "pause", "--hash", "abc", "--no-dry-run"],
    )

    assert result.exit_code == ExitCode.ERROR
    # `typer.Exit` surfaces here as `SystemExit`: the controlled exit
    # this command takes on ambiguity. Anything else means a second,
    # unhandled exception replaced it.
    assert isinstance(result.exception, SystemExit)
    assert "A [bold red]FAKE[/] B" in result.stderr


def test_pause_with_unknown_hash_performs_no_mutation(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, name="A")],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "pause", "--hash", "doesnotexist", "--no-dry-run"],
    )

    assert result.exit_code == ExitCode.NO_MATCH
    assert client.paused_hashes == []


def test_pause_help_documents_only_deterministic_name_targeting(
    runner: CliRunner,
) -> None:
    """The fuzzy `--name` selector stays gone from mutations (see
    `test_pause_rejects_the_removed_name_option`, the behavioural
    guarantee). `--name-contains` and `--name-regex` are a different
    thing: exact, deterministic predicates that cannot silently widen a
    selection, so they are legitimate mutation targeting.
    """
    result = runner.invoke(app, ["torrents", "pause", "--help"])

    assert result.exit_code == ExitCode.SUCCESS
    assert "--hash" in result.stdout
    assert "--name-contains" in result.stdout
    assert "--name-regex" in result.stdout


def test_pause_rejects_the_removed_name_option(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=[]))

    result = runner.invoke(
        app,
        ["torrents", "pause", "--name", "debian", "--no-dry-run"],
    )

    assert result.exit_code != ExitCode.SUCCESS
    assert "no such option" in result.stdout.lower() + result.stderr.lower()


def test_pause_hash_is_mutually_exclusive_with_category(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, category="sonarr")],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "torrents",
            "pause",
            "--hash",
            TORRENT_A_HASH,
            "--category",
            "sonarr",
            "--no-dry-run",
        ],
    )

    assert result.exit_code == ExitCode.ERROR
    assert client.paused_hashes == []


def test_pause_hash_dry_run_by_default_performs_no_mutation(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=UNIQUE_HASH, state="uploading")],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "pause", "--hash", "zz0011"],
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert client.paused_hashes == []
    assert UNIQUE_HASH in _collapse_whitespace(result.stdout)


def test_pause_hash_no_dry_run_mutates_only_the_resolved_target(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A_HASH, state="uploading"),
            make_torrent(hash=UNIQUE_HASH, state="uploading"),
        ],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "pause", "--hash", "zz0011", "--no-dry-run"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert client.paused_hashes == [[UNIQUE_HASH]]


def test_pause_by_category_still_works(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=TORRENT_A_HASH,
                category="sonarr",
                state="uploading",
            ),
            make_torrent(
                hash=TORRENT_B_HASH,
                category="radarr",
                state="uploading",
            ),
        ],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "pause", "--category", "sonarr", "--no-dry-run"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert client.paused_hashes == [[TORRENT_A_HASH]]


def test_resume_by_all_still_works(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, state="stoppedUP")],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "resume", "--all", "--no-dry-run"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert client.started_hashes == [[TORRENT_A_HASH]]


def test_start_completed_still_works(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A_HASH, state="stoppedUP", progress=1.0),
        ],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "start", "--completed", "--no-dry-run"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert client.started_hashes == [[TORRENT_A_HASH]]


def test_reannounce_by_tracker_still_works(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, state="uploading")],
        trackers_by_hash={
            TORRENT_A_HASH: [
                {"url": "https://tracker.example/announce", "status": "2"},
            ],
        },
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "torrents",
            "reannounce",
            "--tracker",
            "https://tracker.example/announce",
            "--no-dry-run",
        ],
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert client.reannounced_hashes == [[TORRENT_A_HASH]]


def test_reannounce_help_exposes_hash(runner: CliRunner) -> None:
    result = runner.invoke(app, ["torrents", "reannounce", "--help"])

    assert result.exit_code == ExitCode.SUCCESS
    assert "--hash" in result.stdout


def test_reannounce_with_unique_hash_prefix_selects_one_torrent(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A_HASH, name="A", state="uploading"),
            make_torrent(hash=UNIQUE_HASH, name="B", state="uploading"),
        ],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "reannounce", "--hash", "zz0011", "--no-dry-run"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert client.reannounced_hashes == [[UNIQUE_HASH]]


def test_reannounce_with_ambiguous_hash_performs_no_mutation(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A_HASH, name="Debian ISO"),
            make_torrent(hash=TORRENT_B_HASH, name="Debian live image"),
        ],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "reannounce", "--hash", "abc", "--no-dry-run"],
    )

    assert result.exit_code == ExitCode.ERROR
    assert client.reannounced_hashes == []


def test_reannounce_with_unknown_hash_performs_no_mutation(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, name="A")],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "reannounce", "--hash", "doesnotexist", "--no-dry-run"],
    )

    assert result.exit_code == ExitCode.NO_MATCH
    assert client.reannounced_hashes == []


# --- delete (HIGH risk, destructive) ----------------------------------------


def test_delete_defaults_to_dry_run_and_performs_no_mutation(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, name="A")],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["torrents", "delete", "--all"])

    assert result.exit_code == ExitCode.SUCCESS
    assert "PREVIEW" in result.stdout
    assert client.deleted_hashes == []


def test_delete_refuses_non_interactive_real_run_without_yes(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, name="A")],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["torrents", "delete", "--all", "--no-dry-run"])

    assert result.exit_code == ExitCode.ERROR
    assert "--yes" in result.stderr
    assert client.deleted_hashes == []


def test_delete_with_yes_applies_without_prompting(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, name="A")],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["torrents", "delete", "--all", "--no-dry-run", "--yes"]
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert "APPLIED" in result.stdout
    assert client.deleted_hashes == [([TORRENT_A_HASH], False)]


def test_delete_keeps_data_by_default(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, name="A")],
    )
    configure_qbit_backend(client=client)

    runner.invoke(app, ["torrents", "delete", "--all", "--no-dry-run", "--yes"])

    assert client.deleted_hashes[0][1] is False


def test_delete_with_data_flag_deletes_files(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, name="A")],
    )
    configure_qbit_backend(client=client)

    runner.invoke(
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

    assert client.deleted_hashes == [([TORRENT_A_HASH], True)]


def _cross_seed(*others: str) -> FakeQbitClient:
    """One torrent in category `go`, and others seeding the same file."""
    torrents = [
        make_torrent(
            hash=TORRENT_A_HASH,
            name="A",
            category="go",
            content_path="/data/film.mkv",
            completed=1024,
        )
    ]
    torrents.extend(
        make_torrent(
            hash=f"{index:040x}",
            name=name,
            content_path="/data/film.mkv",
            completed=1024,
        )
        for index, name in enumerate(others, start=1)
    )
    return FakeQbitClient(torrents=torrents)


_WITH_DATA = ["torrents", "delete", "--category", "go", "--with-data"]


def _one_line(text: str) -> str:
    """Undo the console's line wrapping."""
    return " ".join(text.split())


@pytest.mark.parametrize("verbose", [[], ["--verbose"]])
def test_delete_preview_names_who_else_uses_the_files(
    runner: CliRunner,
    configure_qbit_backend,
    verbose: list[str],
) -> None:
    configure_qbit_backend(client=_cross_seed("B", "C"))

    result = runner.invoke(app, [*_WITH_DATA, *verbose])

    said = _one_line(result.stdout)
    assert "Files kept on disk for 1 torrent(s):" in said
    assert "also used by 2 torrent(s) outside the selection: B, C" in said
    assert "--delete-shared-files" in said


def test_delete_yes_never_deletes_shared_files(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = _cross_seed("B")
    configure_qbit_backend(client=client)

    result = runner.invoke(app, [*_WITH_DATA, "--no-dry-run", "--yes"])

    assert result.exit_code == ExitCode.SUCCESS
    assert client.deleted_hashes == [([TORRENT_A_HASH], False)]
    assert "Files kept on disk" in result.stdout


def test_delete_shared_files_is_an_explicit_override(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = _cross_seed("B")
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [*_WITH_DATA, "--delete-shared-files", "--no-dry-run", "--yes"],
    )

    assert client.deleted_hashes == [([TORRENT_A_HASH], True)]
    said = _one_line(result.stdout)
    assert "Shared or unproven files deleted for 1 torrent(s):" in said


def _library(*torrents: tuple[str, str, str]) -> FakeQbitClient:
    """`(name, category, content_path)` torrents saved under `/data`."""
    return FakeQbitClient(
        torrents=[
            make_torrent(
                hash=f"{index:040x}",
                name=name,
                category=category,
                save_path="/data",
                content_path=path,
                completed=1024,
            )
            for index, (name, category, path) in enumerate(torrents, start=1)
        ]
    )


def test_delete_names_a_kept_selected_torrent_as_such(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(
        client=_library(
            ("Season", "go", "/data/R"),
            ("Episode", "go", "/data/R/e2"),
            ("Seeder", "", "/data/R/e1"),
        )
    )

    result = runner.invoke(app, _WITH_DATA, env={"COLUMNS": "200"})

    (line,) = [
        line
        for line in result.stdout.splitlines()
        if line.startswith("  Episode:")
    ]
    assert "Season" in line
    assert "outside the selection" not in line


@pytest.mark.parametrize("override", [[], ["--delete-shared-files"]])
@pytest.mark.parametrize(
    "extra",
    [
        pytest.param({"content_path": ""}, id="no-metadata"),
        pytest.param({"state": "moving"}, id="moving"),
    ],
)
def test_delete_says_which_torrent_has_no_reliable_path(
    runner: CliRunner,
    configure_qbit_backend,
    extra: dict[str, str],
    override: list[str],
) -> None:
    client = _library(("Mine", "go", "/data/film"), ("Other", "", "/data/x"))
    client.torrents[1].update(extra)
    configure_qbit_backend(client=client)

    result = runner.invoke(app, [*_WITH_DATA, *override])

    said = _one_line(result.stdout)
    assert (
        "no reliable path for 1 torrent(s): Other. One being moved" in said
    ) is (not override)


@pytest.mark.parametrize("override", [[], ["--delete-shared-files"]])
def test_delete_says_a_file_list_leaves_its_folder(
    runner: CliRunner,
    configure_qbit_backend,
    override: list[str],
) -> None:
    client = _library(("Loose", "go", "/data"), ("Film", "go", "/data/film"))
    client.files_by_hash[client.torrents[0]["hash"]] = ["a", "../tv/e.mkv"]
    configure_qbit_backend(client=client)

    result = runner.invoke(app, [*_WITH_DATA, *override])

    said = _one_line(result.stdout)
    assert "file list names a path that may leave its folder" in said
    assert "missing or repeated hash" not in said


@pytest.mark.parametrize(
    ("torrents", "listing", "line"),
    [
        pytest.param(
            (("Moving", "", "/data/film"),),
            None,
            "a torrent has no reliable path (being moved, or without a path "
            "or a state)",
            id="path",
        ),
        pytest.param(
            (("Loose", "", "/data"), ("Film", "", "/data/film")),
            ["../tv/e.mkv"],
            "a file list could not be read or relied on (at most 50 are read)",
            id="file-list",
        ),
    ],
)
def test_list_says_what_leaves_a_freed_space_unknown(
    runner: CliRunner,
    configure_qbit_backend,
    torrents: tuple[tuple[str, str, str], ...],
    listing: list[str] | None,
    line: str,
) -> None:
    client = _library(*torrents)
    if listing is None:
        client.torrents[0]["state"] = "moving"
    else:
        client.files_by_hash[client.torrents[0]["hash"]] = listing
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["torrents", "list", "--sort", "freed"], env={"COLUMNS": "200"}
    )

    (said,) = [
        value
        for value in result.stdout.splitlines()
        if value.startswith("Frees unknown:")
    ]
    assert line in said


@pytest.mark.parametrize("verbose", [[], ["--verbose"]])
def test_delete_says_which_kept_torrents_use_a_file(
    runner: CliRunner,
    configure_qbit_backend,
    verbose: list[str],
) -> None:
    client = _library(
        ("First", "go", "/data"),
        ("Second", "go", "/data"),
        ("Episode", "go", "/data/e1"),
        ("Seeder", "", "/data/k"),
    )
    for torrent, names in zip(
        client.torrents[:2], (["e1", "k"], ["e1", "k"]), strict=True
    ):
        client.files_by_hash[torrent["hash"]] = names
    configure_qbit_backend(client=client)

    result = runner.invoke(app, [*_WITH_DATA, *verbose], env={"COLUMNS": "200"})

    (line,) = [
        value
        for value in result.stdout.splitlines()
        if value.startswith("  Episode:")
    ]
    assert "First, Second" in line
    assert "which keep their files" in line


@pytest.mark.parametrize(("verbose", "hidden"), [([], 27), (["--verbose"], 10)])
def test_delete_counts_the_sharers_it_does_not_name(
    runner: CliRunner,
    configure_qbit_backend,
    verbose: list[str],
    hidden: int,
) -> None:
    configure_qbit_backend(client=_cross_seed(*(f"S{n}" for n in range(30))))

    text = runner.invoke(app, [*_WITH_DATA, *verbose])
    machine = runner.invoke(app, [*_WITH_DATA, "--format", "json"])

    said = _one_line(text.stdout)
    assert "30 torrent(s) outside the selection" in said
    assert f"and {hidden} more" in said
    (entry,) = json.loads(machine.stdout)["shared_files"]
    assert entry["used_by_count"] == 30
    assert len(entry["used_by"]) == 20


def test_delete_says_when_the_file_list_limit_applies(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = _library(
        *(
            (f"T{index}", "go" if index == 0 else "", "/data")
            for index in range(60)
        )
    )
    client.files_by_hash.update(
        {torrent["hash"]: [torrent["name"]] for torrent in client.torrents}
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, _WITH_DATA)

    assert "Only 50 file lists are read" in _one_line(result.stdout)


def test_delete_explains_a_listing_without_distinct_hashes(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = _cross_seed("B")
    client.torrents[1]["hash"] = ""
    configure_qbit_backend(client=client)

    result = runner.invoke(app, _WITH_DATA)

    assert "missing or repeated hash" in _one_line(result.stdout)


@pytest.mark.parametrize("verbose", [[], ["--verbose"]])
def test_delete_reports_a_name_that_cannot_be_encoded(
    runner: CliRunner,
    configure_qbit_backend,
    verbose: list[str],
) -> None:
    client = _cross_seed("x\ud800y")
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, [*_WITH_DATA, "--no-dry-run", "--yes", *verbose]
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert client.deleted_hashes == [([TORRENT_A_HASH], False)]
    assert "x\\ud800y" in result.stdout


@pytest.mark.parametrize("verbose", [[], ["--verbose"]])
def test_delete_shared_files_shows_in_a_preview_without_sharers(
    runner: CliRunner,
    configure_qbit_backend,
    verbose: list[str],
) -> None:
    configure_qbit_backend(client=_cross_seed())

    result = runner.invoke(
        app, [*_WITH_DATA, "--delete-shared-files", *verbose]
    )

    assert "--delete-shared-files" in _one_line(result.stdout)


@pytest.mark.parametrize("others", [(), ("B",)])
def test_delete_shared_files_changes_the_question(
    others: tuple[str, ...],
) -> None:
    client = _cross_seed(*others)
    plain, override = (
        plan_bulk_torrent_action(
            client,
            "delete",
            torrent_hash=TORRENT_A_HASH,
            delete_files=True,
            delete_shared_files=shared,
        )
        for shared in (False, True)
    )

    assert rendering.bulk_delete_confirmation_message(
        override
    ) != rendering.bulk_delete_confirmation_message(plain)


def test_delete_shared_files_without_with_data_is_refused(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = _cross_seed("B")
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "delete", "--all", "--delete-shared-files"],
    )

    assert result.exit_code != ExitCode.SUCCESS
    assert "--with-data" in result.stderr
    assert client.calls == []


def test_delete_confirmation_says_which_data_is_kept(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_interactive(monkeypatch)
    configure_qbit_backend(client=_cross_seed("B"))

    result = runner.invoke(app, [*_WITH_DATA, "--no-dry-run"], input="n\n")

    assert "keeping the data of 1" in _one_line(result.stderr)


def _gateway_timeout() -> Exception:
    response = requests.Response()
    response.status_code = 524
    return HTTP5XXError("no", response=response)


@pytest.mark.parametrize("output", ["table", "json"])
@pytest.mark.parametrize(
    ("failure", "said_left", "unconfirmed"),
    [
        (ConnectionError("cut"), "Not confirmed", [TORRENT_B_HASH]),
        (_gateway_timeout(), "Not confirmed", [TORRENT_B_HASH]),
        (Forbidden403Error("no"), "Not removed", []),
    ],
    ids=["no answer", "gateway", "refused"],
)
def test_delete_failing_between_its_calls_says_what_is_left_to_check(
    runner: CliRunner,
    configure_qbit_backend,
    output: str,
    failure: Exception,
    said_left: str,
    unconfirmed: list[str],
) -> None:
    class SecondCallFails(FakeQbitClient):
        def torrents_delete(self, *args: Any, **kwargs: Any) -> None:
            if self.deleted_hashes:
                raise failure
            super().torrents_delete(*args, **kwargs)

    client = SecondCallFails(torrents=_cross_seed("B").torrents)
    client.torrents.append(
        make_torrent(
            hash=TORRENT_B_HASH,
            name="Alone",
            category="go",
            content_path="/data/alone",
            completed=1024,
            size=1024,
            total_size=4096,
        )
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, [*_WITH_DATA, "--format", output, "--no-dry-run", "--yes"]
    )

    assert result.exit_code == ExitCode.ERROR
    said = _one_line(result.stderr)
    assert "Removed with their files kept (1): A." in said
    assert f"{said_left} (1): Alone." in said
    if output == "json":
        payload = json.loads(result.stdout)
        assert payload["status"] == "incomplete"
        assert payload["removed_hashes"] == [TORRENT_A_HASH]
        assert payload["unconfirmed_hashes"] == unconfirmed
        assert payload["hashes"] == [TORRENT_A_HASH, TORRENT_B_HASH]
        assert payload["modified"] == 1
        assert payload["freed_bytes"] is None
        assert payload["freed_bytes_is_minimum"] is False


def test_delete_json_says_what_was_kept(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=_cross_seed("B"))

    result = runner.invoke(
        app, [*_WITH_DATA, "--format", "json", "--no-dry-run", "--yes"]
    )

    payload = json.loads(result.stdout)
    assert payload["with_data"] is True
    assert payload["delete_shared_files"] is False
    (entry,) = payload["shared_files"]
    assert entry["hash"] == TORRENT_A_HASH
    assert entry["reason"] == "shared"
    assert entry["kept"] is True
    assert [other["name"] for other in entry["used_by"]] == ["B"]


@pytest.mark.parametrize(
    ("completed", "others", "said"),
    [
        pytest.param(1024, (), "Frees 1.0 KiB of 976.6 KiB", id="alone"),
        pytest.param(1024, ("B",), "Frees 0 B of 976.6 KiB", id="kept"),
        pytest.param(None, (), "Frees an unknown amount of", id="unknown"),
    ],
)
def test_delete_preview_ends_with_the_space_freed(
    runner: CliRunner,
    configure_qbit_backend,
    completed: int | None,
    others: tuple[str, ...],
    said: str,
) -> None:
    client = _cross_seed(*others)
    client.torrents[0]["completed"] = completed
    configure_qbit_backend(client=client)

    result = runner.invoke(app, _WITH_DATA)

    preview = _one_line(result.stdout)
    assert said in preview
    assert preview.endswith(
        "selected. Hardlinks are not detected: a file linked elsewhere "
        "frees no space. Nothing was changed. Run again with --no-dry-run to "
        "apply."
    )


def test_delete_without_data_says_nothing_of_space(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_cross_seed())

    result = runner.invoke(app, ["torrents", "delete", "--category", "go"])

    assert "Frees" not in result.stdout


@pytest.mark.parametrize(
    ("completed", "freed", "minimum"),
    [
        pytest.param(1024, 1024, False, id="known"),
        pytest.param(None, None, False, id="unknown"),
    ],
)
def test_delete_json_gives_the_space_freed(
    runner: CliRunner,
    configure_qbit_backend,
    completed: int | None,
    freed: int | None,
    minimum: bool,
) -> None:
    client = _cross_seed()
    client.torrents[0]["completed"] = completed
    configure_qbit_backend(client=client)

    result = runner.invoke(app, [*_WITH_DATA, "--format", "json"])

    payload = json.loads(result.stdout)
    assert payload["selected_bytes"] == 1_000_000
    assert payload["freed_bytes"] == freed
    assert payload["freed_bytes_is_minimum"] is minimum


def test_delete_reports_what_the_apply_step_kept(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    """A cross-seed added after the preview shows in the final output."""

    class LateCrossSeed(FakeQbitClient):
        def torrents_info(self, *args: Any, **kwargs: Any) -> Any:
            if self.torrents_info_calls == 1:
                self.torrents.append(
                    make_torrent(
                        hash="f" * 40,
                        name="Late",
                        content_path="/data/film.mkv",
                    )
                )
            return super().torrents_info(*args, **kwargs)

    client = LateCrossSeed(torrents=_cross_seed().torrents)
    configure_qbit_backend(client=client)

    result = runner.invoke(app, [*_WITH_DATA, "--no-dry-run", "--yes"])

    assert client.deleted_hashes == [([TORRENT_A_HASH], False)]
    assert "Late" in result.stdout


def test_delete_sharer_names_cannot_start_a_line(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=_cross_seed("b\x1b[31m\nDeleted 99"))

    result = runner.invoke(app, _WITH_DATA)

    assert "\x1b" not in result.stdout
    assert not any(
        line.startswith("Deleted 99") for line in result.stdout.splitlines()
    )


def test_delete_interactive_confirmation_can_be_declined(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_interactive(monkeypatch)
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, name="A")],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "delete", "--all", "--no-dry-run"],
        input="n\n",
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert "Operation cancelled." in result.stdout
    assert client.deleted_hashes == []


def test_delete_interactive_confirmation_message_mentions_data_kept(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_interactive(monkeypatch)
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, name="A")],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "delete", "--all", "--no-dry-run"],
        input="n\n",
    )

    assert "kept on disk" in result.stderr


def test_delete_interactive_confirmation_message_warns_with_data(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_interactive(monkeypatch)
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, name="A")],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "delete", "--all", "--with-data", "--no-dry-run"],
        input="n\n",
    )

    assert "downloaded data" in result.stderr
    assert "kept on disk" not in result.stderr


def _many_torrents(count: int) -> list[dict[str, object]]:
    return [
        make_torrent(hash=f"{index:040x}", name=f"Sample {index:02d}")
        for index in range(1, count + 1)
    ]


def test_delete_lists_names_before_the_question_and_after_the_removal(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sys

    make_interactive(monkeypatch)
    configure_qbit_backend(client=FakeQbitClient(torrents=_many_torrents(2)))
    on_screen_at_question: list[str] = []

    def _ask(prompt: str) -> bool:
        sys.stdout.flush()
        stream: Any = sys.stdout.buffer
        on_screen_at_question.append(stream.getvalue().decode())
        return True

    monkeypatch.setattr("qbit_ops.cli.rendering.confirm", _ask)

    result = runner.invoke(app, ["torrents", "delete", "--all", "--no-dry-run"])

    assert "Sample 01" in on_screen_at_question[0]
    assert "Sample 02" in on_screen_at_question[0]
    assert "Deleted 2 torrent(s):" not in on_screen_at_question[0]
    assert "Deleted 2 torrent(s):" in result.stdout
    assert "Sample 01" in result.stdout.split("Deleted 2 torrent(s):")[1]


def test_delete_last_table_no_longer_says_preview_once_applied(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_interactive(monkeypatch)
    configure_qbit_backend(client=FakeQbitClient(torrents=_many_torrents(1)))

    result = runner.invoke(
        app, ["torrents", "delete", "--all", "--no-dry-run"], input="y\n"
    )

    assert result.stdout.rindex("APPLIED") > result.stdout.rindex("PREVIEW")


def test_delete_names_are_capped_and_verbose_gives_them_all(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=_many_torrents(13)))

    capped = runner.invoke(app, ["torrents", "delete", "--all"])
    verbose = runner.invoke(app, ["torrents", "delete", "--all", "--verbose"])

    assert "Sample 10" in capped.stdout
    assert "Sample 11" not in capped.stdout
    assert "and 3 more" in capped.stdout
    assert "Sample 13" in verbose.stdout
    assert "and 3 more" not in verbose.stdout


def test_delete_names_cap_counts_a_single_hidden_torrent(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=_many_torrents(10)))
    exactly_ten = runner.invoke(app, ["torrents", "delete", "--all"])
    configure_qbit_backend(client=FakeQbitClient(torrents=_many_torrents(11)))
    eleven = runner.invoke(app, ["torrents", "delete", "--all"])

    assert "Sample 10" in exactly_ten.stdout
    assert "more" not in exactly_ten.stdout
    assert "Sample 10" in eleven.stdout
    assert "Sample 11" not in eleven.stdout
    assert "and 1 more" in eleven.stdout


def test_delete_verbose_names_each_torrent_once(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=_many_torrents(3)))

    result = runner.invoke(app, ["torrents", "delete", "--all", "--verbose"])

    for index in (1, 2, 3):
        assert result.stdout.count(f"Sample {index:02d}") == 1


def test_delete_names_are_shown_with_control_characters_visible(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=TORRENT_A_HASH, name="a\x1b[31mb\nDeleted 99 torrent(s):"
            )
        ]
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["torrents", "delete", "--all", "--no-dry-run", "--yes"]
    )

    assert "\x1b" not in result.stdout
    assert "Deleted 1 torrent(s):" in result.stdout
    assert not any(
        line.startswith("Deleted 99") for line in result.stdout.splitlines()
    )


def test_delete_json_output_carries_no_name_listing(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=_many_torrents(2)))

    result = runner.invoke(
        app, ["torrents", "delete", "--all", "--format", "json"]
    )

    payload = json.loads(result.stdout)
    assert payload["matched"] == 2
    assert len(payload["hashes"]) == 2


def test_delete_with_unique_hash_prefix_selects_one_torrent(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A_HASH, name="A"),
            make_torrent(hash=UNIQUE_HASH, name="B"),
        ],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "delete", "--hash", "zz0011", "--no-dry-run", "--yes"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert client.deleted_hashes == [([UNIQUE_HASH], False)]


def test_delete_with_unknown_hash_performs_no_mutation(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_A_HASH, name="A")],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "torrents",
            "delete",
            "--hash",
            "doesnotexist",
            "--no-dry-run",
            "--yes",
        ],
    )

    assert result.exit_code == ExitCode.NO_MATCH
    assert client.deleted_hashes == []


def test_delete_never_skips_active_torrents() -> None:
    """Sanity check at the CLI boundary: unlike pause, an active torrent
    is never treated as already satisfied by delete."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A_HASH, name="A", state="uploading")
        ],
    )

    plan = plan_bulk_torrent_action(
        client=client, action="delete", select_all=True
    )

    assert len(plan.changes) == 1
    assert plan.skipped == ()


def test_delete_does_not_expose_yes_low_risk_style_help() -> None:
    """`--yes` must be present on `delete` (HIGH risk), unlike pause/
    resume/start/reannounce which never expose it."""
    result = CliRunner().invoke(app, ["torrents", "delete", "--help"])

    assert "--yes" in result.stdout
    assert "--with-data" in result.stdout


def test_inspect_rejects_the_removed_name_option(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    """`--name` is gone (a breaking change): the fuzzy search now lives
    at `torrents search`, a read-only, ranked cul-de-sac, never a
    selector for `inspect`."""
    configure_qbit_backend(client=FakeQbitClient(torrents=[]))

    result = runner.invoke(app, ["torrents", "inspect", "--name", "debian"])

    assert result.exit_code != ExitCode.SUCCESS
    assert "no such option" in result.stdout.lower() + result.stderr.lower()


def test_inspect_rejects_the_removed_limit_option(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=[]))

    result = runner.invoke(
        app, ["torrents", "inspect", "--hash", "abc123", "--limit", "5"]
    )

    assert result.exit_code != ExitCode.SUCCESS
    assert "no such option" in result.stdout.lower() + result.stderr.lower()


def test_inspect_separates_peer_discovery_from_trackers(
    runner: CliRunner,
    configure_qbit_backend,
) -> None:
    """DHT/PeX/LSD are counted nowhere and listed nowhere among the
    trackers -- but an operator still reads their state, on their own
    line."""
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash=UNIQUE_HASH, name="Debian ISO")],
            trackers_by_hash={
                UNIQUE_HASH: [
                    {"url": "** [DHT] **", "status": 2},
                    {"url": "** [PeX] **", "status": 0},
                    {"url": "https://tracker.example/announce", "status": 2},
                ]
            },
        ),
    )

    result = runner.invoke(
        app,
        ["torrents", "inspect", "--hash", "zz0011"],
        env={"COLUMNS": "200"},
    )
    collapsed = _collapse_whitespace(result.stdout)

    trackers_section, _, peer_discovery_line = result.stdout.partition(
        "Peer discovery"
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert "Peerdiscovery:DHThealthy,PeXdisabled" in collapsed
    # The pseudo-trackers appear only on that line: not in the table,
    # and not in the active-tracker count above it.
    assert "DHT" not in trackers_section
    assert "PeX" not in trackers_section
    assert "tracker.example" in trackers_section
    assert "tracker.example" not in peer_discovery_line


def test_list_limit_caps_rows_without_changing_what_matched(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """`--limit` bounds the output, never the selection. `matched` keeps
    answering "how many are there", which is what a caller needs to know
    it is looking at a slice -- the same contract `torrents search` has.
    """
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(hash=f"{index:040x}", name=f"T{index}")
                for index in range(1, 6)
            ]
        )
    )

    result = runner.invoke(
        app, ["torrents", "list", "--limit", "2", "--format", "json"]
    )

    assert result.exit_code == ExitCode.SUCCESS
    payload = json.loads(result.stdout)
    assert payload["summary"] == {
        "scanned": 5,
        "matched": 5,
        "returned": 2,
        "truncated": True,
    }
    assert len(payload["torrents"]) == 2


def test_list_without_limit_returns_everything(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """The default is `0`, so existing callers keep the whole list."""
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(hash=f"{index:040x}", name=f"T{index}")
                for index in range(1, 4)
            ]
        )
    )

    result = runner.invoke(app, ["torrents", "list", "--format", "json"])

    payload = json.loads(result.stdout)
    assert payload["summary"]["truncated"] is False
    assert payload["summary"]["returned"] == 3
    assert len(payload["torrents"]) == 3


def test_list_sort_applies_before_limit(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """The three largest of the whole selection, not three arbitrary
    rows truncated after the fact."""
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(hash=f"{index:040x}", name=f"T{index}", size=index)
                for index in range(1, 6)
            ]
        )
    )

    result = runner.invoke(
        app,
        ["torrents", "list", "--sort", "size", "--desc", "--limit", "3"],
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == ExitCode.SUCCESS
    order = [
        name
        for name in ("T5", "T4", "T3", "T2", "T1")
        if name in _collapse_whitespace(result.stdout)
    ]
    assert order == ["T5", "T4", "T3"]


def test_list_without_sort_keeps_the_pre_existing_order(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """No `--sort` means row order is unchanged from before this
    option existed -- covered at the domain level by
    `qbit_core.shared.selection`'s own tests; this only proves the CLI
    does not impose an order of its own on top."""
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(hash="b" * 40, name="Bravo", size=900),
                make_torrent(hash="a" * 40, name="Alpha", size=100),
            ]
        )
    )

    result = runner.invoke(app, ["torrents", "list", "--format", "json"])

    payload = json.loads(result.stdout)
    assert [t["name"] for t in payload["torrents"]] == ["Alpha", "Bravo"]


def test_list_sort_matched_still_counts_every_selected_torrent(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """`--sort` is table-only (see
    `test_list_sort_rejects_a_machine_format`), so `summary.matched` is
    read from the table footer here, not `json`."""
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(hash=f"{index:040x}", name=f"T{index}", size=index)
                for index in range(1, 6)
            ]
        )
    )

    result = runner.invoke(
        app,
        ["torrents", "list", "--sort", "size", "--limit", "2"],
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == ExitCode.SUCCESS
    collapsed = _collapse_whitespace(result.stdout)
    assert "matched5" in collapsed
    assert "returned2" in collapsed


def test_list_sort_rejects_a_machine_format(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(torrents=[make_torrent(hash=UNIQUE_HASH)])
    )

    result = runner.invoke(
        app, ["torrents", "list", "--sort", "size", "--format", "json"]
    )

    assert result.exit_code == ExitCode.ERROR
    assert "--format json" in result.stderr


def test_list_sort_rejects_an_unknown_field_and_lists_the_valid_ones(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(torrents=[make_torrent(hash=UNIQUE_HASH)])
    )

    result = runner.invoke(app, ["torrents", "list", "--sort", "taille"])

    assert result.exit_code == ExitCode.ERROR
    for field in (
        "name",
        "state",
        "progress",
        "down",
        "up",
        "ratio",
        "category",
        "size",
        "added_on",
        "seeding_time",
        "freed",
    ):
        assert field in result.stderr


def _by_freed_space() -> FakeQbitClient:
    """Name order is the reverse of the freed-space order."""
    return FakeQbitClient(
        torrents=[
            make_torrent(
                hash=hash_value,
                name=name,
                content_path=f"/data/{path}",
                completed=completed,
            )
            for hash_value, name, path, completed in (
                (TORRENT_A_HASH, "A-shared", "one", 4096),
                (TORRENT_B_HASH, "B-shared", "one", 4096),
                (UNIQUE_HASH, "C-small", "two", 1024),
                ("e" * 40, "D-unknown", "three", None),
                ("f" * 40, "E-large", "four", 2048),
            )
        ]
    )


def test_list_sorts_by_the_space_a_delete_would_free(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_by_freed_space())

    result = runner.invoke(
        app,
        ["torrents", "list", "--sort", "freed", "--desc"],
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == ExitCode.SUCCESS
    names = ("E-large", "C-small", "A-shared", "B-shared", "D-unknown")
    rows = [
        next(line for line in result.stdout.splitlines() if name in line)
        for name in names
    ]
    assert sorted(rows, key=result.stdout.index) == rows
    for row, freed in zip(
        rows, ("2.0 KiB", "1.0 KiB", "0 B", "0 B", "unknown"), strict=True
    ):
        assert freed in row
    assert "Frees" in result.stdout


def test_list_reads_and_shows_freed_space_only_when_sorting_by_it(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = _by_freed_space()
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["torrents", "list", "--sort", "name"])

    assert client.torrents_info_calls == 1
    assert "Frees" not in result.stdout


def test_list_says_why_a_freed_space_is_unknown(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_by_freed_space())

    result = runner.invoke(
        app, ["torrents", "list", "--sort", "freed"], env={"COLUMNS": "200"}
    )

    (line,) = [
        line
        for line in result.stdout.splitlines()
        if line.startswith("Frees unknown:")
    ]
    assert "size on disk" in line
    assert "path" not in line


def test_list_says_nothing_more_when_every_freed_space_is_known(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_library(("Mine", "go", "/data/film")))

    result = runner.invoke(
        app, ["torrents", "list", "--sort", "freed"], env={"COLUMNS": "200"}
    )

    assert "Frees" in result.stdout
    assert "Frees unknown" not in result.stdout


def test_list_marks_a_freed_space_that_may_be_higher(
    runner: CliRunner, configure_qbit_backend
) -> None:
    client = _library(("Mine", "go", "/data/film"))
    client.torrents[0]["total_size"] = 5_000_000
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["torrents", "list", "--sort", "freed"], env={"COLUMNS": "200"}
    )

    assert "≥ 1.0 KiB" in result.stdout


def test_list_keeps_the_name_readable_at_80_columns(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rendering.console, "width", 80)
    client = _library(("Example.Show.S01.1080p.WEB", "tv-shows", "/data/film"))
    client.torrents[0]["completed"] = 115 * 1024**3
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["torrents", "list", "--sort", "freed"])

    assert "Example.S" in result.stdout
    assert "115.0 GiB" in result.stdout


def test_delete_says_when_more_than_the_total_may_be_freed(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(
        client=_library(
            ("Pack", "go", "/data/show"),
            ("Episode", "go", "/data/show/e1"),
        )
    )

    preview = runner.invoke(app, _WITH_DATA)
    as_json = runner.invoke(app, [*_WITH_DATA, "--format", "json"])

    assert "Frees at least 1.0 KiB of" in _one_line(preview.stdout)
    assert json.loads(as_json.stdout)["freed_bytes"] == 1024
    assert json.loads(as_json.stdout)["freed_bytes_is_minimum"] is True


def test_list_desc_without_sort_is_rejected(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(torrents=[make_torrent(hash=UNIQUE_HASH)])
    )

    result = runner.invoke(app, ["torrents", "list", "--desc"])

    assert result.exit_code == ExitCode.ERROR


def test_list_repeated_runs_over_an_unchanged_library_sort_identically(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """Acceptance criterion: ties resolve the same way every time.
    `--sort` is table-only (see `test_list_sort_rejects_a_machine_format`),
    so the two renders are compared as table output.
    """
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash="b" * 40, name="Same", size=10),
            make_torrent(hash="a" * 40, name="Same", size=10),
            make_torrent(hash="c" * 40, name="Other", size=10),
        ]
    )
    configure_qbit_backend(client=client)
    first = runner.invoke(
        app, ["torrents", "list", "--sort", "size"], env={"COLUMNS": "200"}
    )

    configure_qbit_backend(client=client)
    second = runner.invoke(
        app, ["torrents", "list", "--sort", "size"], env={"COLUMNS": "200"}
    )

    assert first.exit_code == ExitCode.SUCCESS
    assert first.stdout == second.stdout


def test_list_table_output_keeps_a_bracketed_name_literal(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """A torrent name is third-party text (whoever built the `.torrent`
    controls it), and release names commonly carry `[amd64]`-style
    brackets. Rich reads square brackets as markup by default, so an
    unescaped name is silently swallowed instead of shown."""
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash=UNIQUE_HASH, name="Ubuntu [amd64] iso")]
        )
    )

    result = runner.invoke(app, ["torrents", "list"], env={"COLUMNS": "200"})

    assert result.exit_code == ExitCode.SUCCESS
    assert result.exception is None
    assert "Ubuntu [amd64] iso" in result.stdout


def test_list_table_output_does_not_crash_on_unbalanced_markup(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """A closing tag with no opener (`[/]`) is a `rich.errors.MarkupError`
    when interpreted as markup, not a decoding failure the command can
    otherwise anticipate."""
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash=UNIQUE_HASH, name="Movie [/] x264")]
        )
    )

    result = runner.invoke(app, ["torrents", "list"], env={"COLUMNS": "200"})

    assert result.exit_code == ExitCode.SUCCESS
    assert result.exception is None
    assert "Movie [/] x264" in result.stdout


def test_bulk_pause_emits_a_machine_readable_preview(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """A dry-run preview is the moment an operator decides whether to
    apply. Before this, that decision was only available as a Rich table
    whose width depends on the terminal -- so a script could read how
    many matched, never which ones.
    """
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(hash=TORRENT_A_HASH, name="A", state="uploading"),
                make_torrent(hash=UNIQUE_HASH, name="B", state="uploading"),
            ]
        )
    )

    result = runner.invoke(
        app, ["torrents", "pause", "--all", "--format", "json"]
    )

    payload = json.loads(result.stdout)
    assert payload["action"] == "pause"
    assert payload["dry_run"] is True
    assert payload["applied"] is False
    assert payload["matched"] == 2
    assert sorted(payload["hashes"]) == sorted([TORRENT_A_HASH, UNIQUE_HASH])


def test_bulk_action_rejects_streaming_formats(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """A mutation produces one result, not a stream of rows."""
    configure_qbit_backend(client=FakeQbitClient(torrents=[]))

    result = runner.invoke(
        app, ["torrents", "pause", "--all", "--format", "csv"]
    )

    assert result.exit_code != ExitCode.SUCCESS
    assert "not supported" in result.stderr.lower()


def test_bulk_json_reports_the_status_it_actually_reached(
    runner: CliRunner, configure_qbit_backend
) -> None:
    """`--format json` silences the Rich summary, and silencing it also
    skipped the call that computes the status -- so a mutation that had
    been applied still reported `preview`. A machine payload that
    misstates what happened is worse than no payload.
    """
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(hash=TORRENT_A_HASH, name="A", state="uploading")
            ]
        )
    )
    applied = json.loads(
        runner.invoke(
            app,
            ["torrents", "pause", "--all", "--no-dry-run", "--format", "json"],
        ).stdout
    )
    assert applied["status"] == "applied"
    assert applied["applied"] is True

    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(hash=TORRENT_A_HASH, name="A", state="pausedUP")
            ]
        )
    )
    unchanged = json.loads(
        runner.invoke(
            app,
            ["torrents", "pause", "--all", "--no-dry-run", "--format", "json"],
        ).stdout
    )
    assert unchanged["status"] == "no_changes"
    assert unchanged["applied"] is False


@pytest.mark.parametrize("state", ["error", "missingFiles"])
@pytest.mark.parametrize(
    ("command", "selector"),
    [("start", "--errored"), ("resume", "--all")],
)
def test_start_and_resume_send_the_call_for_an_errored_torrent(
    runner: CliRunner,
    configure_qbit_backend,
    command: str,
    selector: str,
    state: str,
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A_HASH, state=state),
            make_torrent(hash=TORRENT_B_HASH, state="uploading"),
        ],
    )
    configure_qbit_backend(client=client)
    arguments = ["torrents", command, selector, "--format", "json"]

    preview = json.loads(runner.invoke(app, arguments).stdout)

    assert preview["status"] == "preview"
    assert client.started_hashes == []

    applied = json.loads(
        runner.invoke(app, [*arguments, "--no-dry-run"]).stdout
    )

    assert applied["status"] == "applied"
    assert client.started_hashes == [[TORRENT_A_HASH]]


@pytest.mark.parametrize(
    ("selector", "paused"),
    [
        (["--state", "seeding"], [TORRENT_A_HASH]),
        (["--exclude-state", "seeding"], [UNIQUE_HASH]),
    ],
)
def test_state_seeding_never_widens_a_mutation_to_stopped_torrents(
    runner: CliRunner,
    configure_qbit_backend,
    selector: list[str],
    paused: list[str],
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_A_HASH, state="uploading"),
            make_torrent(hash=TORRENT_B_HASH, state="stoppedUP"),
            make_torrent(hash=UNIQUE_HASH, state="downloading"),
        ],
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["torrents", "reannounce", *selector, "--no-dry-run"]
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert client.reannounced_hashes == [paused]

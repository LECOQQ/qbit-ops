"""`--not-hardlinked`: which torrents a command takes, on real files.

The risk is deleting the last copy of a file, so anything not read in
full never matches.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from typer.main import get_command
from typer.testing import CliRunner

from qbit_core.features import link_filter
from qbit_core.features.torrents import plan_bulk_torrent_action
from qbit_core.shared.selection import TorrentFilter, matches_cheap_filters
from qbit_ops.changes_store import read_journal
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.cli.link_filter import not_hardlinked
from tests.support import FakeQbitClient, make_interactive, make_torrent

SIZE = 1000


def _write(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * SIZE)
    return path


def _link(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    os.link(source, target)


def _hash(name: str) -> str:
    return name.encode().hex().ljust(40, "0")


def _torrent(name: str, content: Path, **extra: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "hash": _hash(name),
        "name": name,
        "content_path": str(content),
        "save_path": str(content.parent),
        "size": SIZE,
        "completed": SIZE,
        "progress": 1,
        "state": "uploading",
    }
    values.update(extra)
    return make_torrent(**values)


def _library(root: Path) -> list[dict[str, Any]]:
    """One torrent per case. `paired` and `twin` only link each other."""
    downloads = root / "downloads"
    alone = _write(downloads / "alone.mkv")
    linked = _write(downloads / "linked.mkv")
    _link(linked, root / "library/linked.mkv")
    paired = _write(downloads / "paired.mkv")
    _link(paired, downloads / "cross/paired.mkv")
    partly = downloads / "partly"
    _write(partly / "one.mkv")
    two = _write(partly / "two.mkv")
    _link(two, root / "library/two.mkv")
    return [
        _torrent("alone", alone),
        _torrent("linked", linked),
        _torrent("paired", paired, category="kept"),
        _torrent("twin", downloads / "cross/paired.mkv"),
        _torrent("partly", partly, size=2 * SIZE, completed=2 * SIZE),
        _torrent("gone", downloads / "gone.mkv"),
    ]


def _names(stdout: str, key: str = "torrents") -> list[str]:
    return [torrent["name"] for torrent in json.loads(stdout)[key]]


def test_list_matches_only_what_has_no_link_outside(
    tmp_path: Path, runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=_library(tmp_path)))

    result = runner.invoke(
        app, ["torrents", "list", "--not-hardlinked", "--format", "json"]
    )

    assert result.exit_code == ExitCode.SUCCESS, result.stderr
    assert _names(result.stdout) == ["alone", "paired", "twin"]
    assert "1 of 6 torrents" in result.stderr


def test_links_are_judged_against_the_whole_library(
    tmp_path: Path, runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=_library(tmp_path)))

    result = runner.invoke(
        app,
        ["torrents", "list", "--not-hardlinked", "--category", "kept"]
        + ["--format", "json"],
    )

    assert _names(result.stdout) == ["paired"]
    # The count is over what the other filters keep.
    assert "could not be checked" not in result.stderr


def test_search_narrows_on_it(
    tmp_path: Path, runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=_library(tmp_path)))

    result = runner.invoke(
        app,
        ["torrents", "search", "l", "--not-hardlinked", "--format", "json"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.stderr
    assert "linked" not in _names(result.stdout, "matches")
    assert "alone" in _names(result.stdout, "matches")


def test_no_file_found_is_a_configuration_error_without_paths(
    tmp_path: Path, runner: CliRunner, configure_qbit_backend
) -> None:
    absent = tmp_path / "elsewhere"
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[_torrent("alone", absent / "alone.mkv")]
        )
    )

    result = runner.invoke(app, ["torrents", "list", "--not-hardlinked"])

    assert result.exit_code == ExitCode.INVALID_USAGE
    assert result.stdout == ""
    assert "QBIT_PATH_MAP" in result.stderr
    assert str(tmp_path) not in result.stderr


def test_a_disk_without_any_hardlink_says_what_to_do(
    tmp_path: Path, runner: CliRunner, configure_qbit_backend
) -> None:
    torrents = [
        _torrent(name, _write(tmp_path / f"downloads/{name}.mkv"))
        for name in ("one", "two")
    ]
    configure_qbit_backend(client=FakeQbitClient(torrents=torrents))

    result = runner.invoke(app, ["torrents", "list", "--not-hardlinked"])

    assert "2 of 2 torrents" in result.stderr
    assert "--not-hardlinked" in result.stderr


def test_a_reading_cut_short_matches_nothing_and_is_said(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=_library(tmp_path)))
    real = link_filter.scan_hardlinks
    monkeypatch.setattr(
        link_filter,
        "scan_hardlinks",
        lambda libraries: real(libraries, time_limit=0.0),
    )

    result = runner.invoke(
        app, ["torrents", "list", "--not-hardlinked", "--format", "json"]
    )

    assert _names(result.stdout) == []
    assert "6 of 6 torrents" in result.stderr
    assert "stopped after 30 seconds" in result.stderr


def _change_before_the_send(
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[], object],
    *,
    after_reading: bool = False,
) -> None:
    """Run `change` once, after the preview and before the files are read
    again, or just `after_reading` them."""
    real = link_filter.scan_hardlinks
    reads: list[None] = []

    def _scan(libraries: Any) -> Any:
        reads.append(None)
        if len(reads) == 2:
            if after_reading:
                found = real(libraries)
                change()
                return found
            change()
        return real(libraries)

    monkeypatch.setattr(link_filter, "scan_hardlinks", _scan)


def _delete(runner: CliRunner, *options: str, answers: str = "") -> Any:
    return runner.invoke(
        app,
        ["torrents", "delete", "--not-hardlinked", "--with-data"]
        + ["--no-dry-run", *options],
        input=answers,
    )


def _sent(client: FakeQbitClient) -> list[str]:
    return [
        value
        for name, _args, kwargs in client.calls
        if name == "torrents_delete"
        for value in kwargs["torrent_hashes"]
    ]


def _terminal(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    configure_qbit_backend: Any,
) -> FakeQbitClient:
    make_interactive(monkeypatch)
    client = FakeQbitClient(torrents=_library(root))
    configure_qbit_backend(client=client)
    return client


def _questions(result: Any) -> int:
    return result.stderr.count("Permanently delete")


def test_an_unchanged_delete_is_asked_once(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _terminal(tmp_path, monkeypatch, configure_qbit_backend)

    result = _delete(runner, answers="y\n")

    assert result.exit_code == ExitCode.SUCCESS, result.stderr
    assert _questions(result) == 1
    assert _sent(client) == [_hash(n) for n in ("alone", "paired", "twin")]


def test_a_link_gone_since_the_preview_is_asked_again(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _terminal(tmp_path, monkeypatch, configure_qbit_backend)
    # `twin` stays: its link is all that keeps the file.
    _change_before_the_send(
        monkeypatch, (tmp_path / "downloads/cross/paired.mkv").unlink
    )

    result = _delete(runner, "--category", "kept", answers="y\nn\n")

    assert _questions(result) == 2
    assert _sent(client) == []
    assert result.stdout.index("Frees 0 B") < result.stdout.index(
        "Frees 1000 B"
    )
    assert read_journal() == []


def test_a_refused_send_records_nothing_of_a_torrent_gone_meanwhile(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _terminal(tmp_path, monkeypatch, configure_qbit_backend)

    def _elsewhere() -> None:
        (tmp_path / "downloads/cross/paired.mkv").unlink()
        client.torrents = [t for t in client.torrents if t["name"] != "paired"]

    _change_before_the_send(monkeypatch, _elsewhere)

    result = _delete(runner, "--category", "kept", answers="y\nn\n")

    assert _questions(result) == 2
    assert _sent(client) == []
    assert read_journal() == []


@pytest.mark.parametrize(
    ("answers", "names"),
    [("y\nn\n", []), ("y\ny\n", ["paired", "twin"])],
)
def test_one_torrent_linked_since_the_preview_holds_them_all(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    answers: str,
    names: list[str],
) -> None:
    client = _terminal(tmp_path, monkeypatch, configure_qbit_backend)
    _change_before_the_send(
        monkeypatch,
        partial(
            _link,
            tmp_path / "downloads/alone.mkv",
            tmp_path / "library/alone.mkv",
        ),
    )

    result = _delete(runner, answers=answers)

    assert result.exit_code == ExitCode.SUCCESS, result.stderr
    assert _questions(result) == 2
    assert _sent(client) == [_hash(name) for name in names]
    recorded = [
        torrent.name
        for entry in read_journal()
        if entry.record
        for torrent in entry.record.torrents
    ]
    assert recorded == names


def test_a_file_not_read_again_takes_its_torrent_out(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _terminal(tmp_path, monkeypatch, configure_qbit_backend)
    _change_before_the_send(
        monkeypatch, (tmp_path / "downloads/alone.mkv").unlink
    )

    result = _delete(runner, answers="y\nn\n")

    assert _questions(result) == 2
    assert _sent(client) == []
    # `alone` joins `gone` among what could not be checked.
    assert "2 of 3 torrents" not in result.stderr
    assert "1 of 3 torrents" in result.stderr


def test_a_reread_cut_short_sends_nothing(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _terminal(tmp_path, monkeypatch, configure_qbit_backend)
    real = link_filter.scan_hardlinks
    limits = iter([30.0, 0.0])
    monkeypatch.setattr(
        link_filter,
        "scan_hardlinks",
        lambda libraries: real(libraries, time_limit=next(limits)),
    )

    result = _delete(runner, answers="y\n")

    assert result.exit_code == ExitCode.ERROR
    assert _questions(result) == 1
    assert _sent(client) == []
    assert read_journal() == []


@pytest.mark.parametrize(
    ("options", "answers"),
    [
        (["--yes"], ""),
        # The JSON shows no figure to answer to.
        (["--format", "json"], "y\n"),
        # Nothing is left to ask about.
        (["--name-regex", "^alone$"], "y\n"),
    ],
)
def test_a_change_which_cannot_be_asked_again_stops(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    options: list[str],
    answers: str,
) -> None:
    client = _terminal(tmp_path, monkeypatch, configure_qbit_backend)
    _change_before_the_send(
        monkeypatch,
        partial(
            _link,
            tmp_path / "downloads/alone.mkv",
            tmp_path / "library/alone.mkv",
        ),
    )

    result = _delete(runner, *options, answers=answers)

    assert result.exit_code == ExitCode.ERROR, result.stderr
    assert _questions(result) <= 1
    assert _sent(client) == []
    assert read_journal() == []


def test_a_link_gone_after_the_second_reading_sends_nothing(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _terminal(tmp_path, monkeypatch, configure_qbit_backend)
    _change_before_the_send(
        monkeypatch,
        (tmp_path / "downloads/cross/paired.mkv").unlink,
        after_reading=True,
    )

    result = _delete(runner, "--category", "kept", answers="y\nn\n")

    assert _questions(result) == 2
    assert _sent(client) == []
    assert "Frees 1000 B" in result.stdout


def test_a_file_lost_after_the_second_reading_sends_nothing(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _terminal(tmp_path, monkeypatch, configure_qbit_backend)
    _change_before_the_send(
        monkeypatch,
        (tmp_path / "downloads/alone.mkv").unlink,
        after_reading=True,
    )

    result = _delete(runner, "--name-regex", "^alone$", answers="y\nn\n")

    assert _questions(result) == 2
    assert _sent(client) == []
    assert "Hardlinks are not detected" in result.stdout


def test_a_torrent_added_during_the_second_reading_keeps_its_files(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _terminal(tmp_path, monkeypatch, configure_qbit_backend)

    def _added() -> None:
        content = tmp_path / "downloads/alone.mkv"
        client.torrents = [*client.torrents, _torrent("again", content)]

    _change_before_the_send(monkeypatch, _added, after_reading=True)

    result = _delete(runner, "--name-regex", "^alone$", answers="y\nn\n")

    assert _questions(result) == 2
    assert _sent(client) == []


def test_a_torrent_leaving_is_asked_again_even_when_no_figure_moves(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _terminal(tmp_path, monkeypatch, configure_qbit_backend)
    third = tmp_path / "downloads/third.mkv"
    _link(tmp_path / "downloads/paired.mkv", third)
    client.torrents = [*client.torrents, _torrent("third", third)]

    def _gone() -> None:
        third.unlink()
        client.torrents = [t for t in client.torrents if t["name"] != "third"]

    _change_before_the_send(monkeypatch, _gone)

    result = _delete(
        runner, "--name-regex", "^(paired|twin|third)$", answers="y\nn\n"
    )

    assert _questions(result) == 2
    assert _sent(client) == []


@pytest.mark.parametrize("options", [["--yes"], ["--format", "json"]])
def test_a_stop_records_nothing_of_a_torrent_gone_meanwhile(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    options: list[str],
) -> None:
    client = _terminal(tmp_path, monkeypatch, configure_qbit_backend)

    def _elsewhere() -> None:
        (tmp_path / "downloads/cross/paired.mkv").unlink()
        client.torrents = [t for t in client.torrents if t["name"] != "paired"]

    _change_before_the_send(monkeypatch, _elsewhere)

    result = _delete(runner, "--category", "kept", *options, answers="y\n")

    assert result.exit_code == ExitCode.ERROR, result.stderr
    assert _sent(client) == []
    assert read_journal() == []


def test_no_file_left_to_read_before_the_send_records_nothing(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _terminal(tmp_path, monkeypatch, configure_qbit_backend)

    def _elsewhere() -> None:
        for path in (tmp_path / "downloads").rglob("*.mkv"):
            path.unlink()
        client.torrents = [t for t in client.torrents if t["name"] != "alone"]

    _change_before_the_send(monkeypatch, _elsewhere)

    result = _delete(runner, "--yes")

    assert result.exit_code == ExitCode.INVALID_USAGE, result.stderr
    assert _sent(client) == []
    assert read_journal() == []


def _preview(runner: CliRunner, *selection: str) -> dict[str, Any]:
    result = runner.invoke(
        app,
        ["torrents", "delete", "--not-hardlinked", "--with-data", *selection]
        + ["--format", "json"],
    )
    assert result.exit_code == ExitCode.SUCCESS, result.stderr
    return json.loads(result.stdout)


def test_what_a_torrent_staying_keeps_is_held_by_hardlinks(
    tmp_path: Path, runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=_library(tmp_path)))

    # `twin` stays and keeps the file.
    document = _preview(runner, "--category", "kept")

    assert document["freed_bytes"] == 0
    assert document["hardlinked_bytes"] == SIZE
    assert document["counted_once_bytes"] == 0


def test_what_chosen_torrents_share_is_counted_once(
    tmp_path: Path, runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=_library(tmp_path)))

    # `paired` and `twin` go together: nothing keeps the file.
    document = _preview(runner, "--name-regex", "^(paired|twin)$")

    assert document["freed_bytes"] == SIZE
    assert document["counted_once_bytes"] == SIZE
    assert "hardlinked_bytes" not in document

    table = runner.invoke(
        app,
        ["torrents", "delete", "--not-hardlinked", "--with-data"]
        + ["--name-regex", "^(paired|twin)$"],
    )
    assert "Shared between them: 1000 B, counted once." in table.stdout
    assert "Not freed" not in table.stdout


def test_a_figure_which_may_fall_short_is_not_taken(tmp_path: Path) -> None:
    """A folder holding more than its torrent, part of it kept by a link:
    what the delete frees is then not proven by the links."""
    folder = tmp_path / "downloads/pack"
    one = _write(folder / "one.mkv")
    _write(folder / "two.mkv")
    _write(folder / "added-by-hand.mkv")
    other = tmp_path / "downloads/cross/one.mkv"
    _link(one, other)
    client = FakeQbitClient(
        torrents=[
            _torrent("pack", folder, size=2 * SIZE, completed=2 * SIZE),
            _torrent("other", other),
        ]
    )
    filters = TorrentFilter(
        name_regex="^pack$",
        not_hardlinked=not_hardlinked(),
    )

    plan = plan_bulk_torrent_action(
        client, "delete", filters=filters, delete_files=True
    )

    assert [change.name for change in plan.changes] == ["pack"]
    assert not plan.links_counted
    assert plan.files is not None
    assert plan.files.hardlinked_bytes == 0


def _episodes(root: Path) -> list[dict[str, Any]]:
    """Three torrents of one folder, which qBittorrent lists as sharing it,
    and a linked one: without a hardlink, a disk proves nothing."""
    folder = root / "downloads/show"
    _write(folder / "1.mkv")
    linked = _write(root / "downloads/linked.mkv")
    _link(linked, root / "library/linked.mkv")
    return [
        _torrent(f"episode{number}", folder, save_path=str(folder.parent))
        for number in (1, 2, 3)
    ] + [_torrent("linked", linked)]


def test_with_no_figure_to_prove_the_listed_one_keeps_its_warning(
    tmp_path: Path, runner: CliRunner, configure_qbit_backend
) -> None:
    """Three files for three torrents listed as one: the files may be theirs
    one each, so nothing about links is claimed."""
    configure_qbit_backend(client=FakeQbitClient(torrents=_episodes(tmp_path)))
    for name in ("2.mkv", "3.mkv"):
        _write(tmp_path / "downloads/show" / name)

    document = _preview(runner)
    table = runner.invoke(
        app, ["torrents", "delete", "--not-hardlinked", "--with-data"]
    )

    assert document["freed_bytes"] == SIZE
    assert "hardlinked_bytes" not in document
    assert "Hardlinks are not detected" in table.stdout
    assert f"Frees {SIZE} B" in table.stdout
    assert "Shared between them" not in table.stdout
    assert "held by hardlinks" not in table.stdout
    claimed = table.stdout.replace("Nothing was changed.", "")
    assert "nothing" not in claimed.lower()


@pytest.mark.parametrize(
    ("options", "answers", "questions"),
    [(["--yes"], "", 0), ([], "y\nn\n", 2)],
    ids=["unattended", "asked again"],
)
def test_a_figure_no_longer_provable_sends_nothing(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    options: list[str],
    answers: str,
    questions: int,
) -> None:
    make_interactive(monkeypatch)
    client = FakeQbitClient(torrents=_episodes(tmp_path))
    configure_qbit_backend(client=client)

    def _added() -> None:
        for name in ("2.mkv", "3.mkv"):
            _write(tmp_path / "downloads/show" / name)

    _change_before_the_send(monkeypatch, _added)

    result = _delete(runner, *options, answers=answers)

    # The figure does not move: only what proves it is gone.
    assert _questions(result) == questions
    assert _sent(client) == []
    assert read_journal() == []
    assert "Hardlinks are not detected" in result.stdout
    assert result.exit_code == (ExitCode.ERROR if options else ExitCode.SUCCESS)


def _named_alike(downloads: Path) -> list[dict[str, Any]]:
    """Two folders whose names differ only by case: the listing counts them
    once, and both go."""
    for name in ("Rel", "rel"):
        _write(downloads / name / "film.mkv")
    return [_torrent(name, downloads / name) for name in ("Rel", "rel")]


def _nested(downloads: Path) -> list[dict[str, Any]]:
    """A folder, and one inside it reported through a second path."""
    folder = downloads / "pack"
    _write(folder / "sub/inner.mkv")
    (folder / "own.mkv").write_bytes(b"x" * (SIZE + 200))
    alias = downloads.parent / "alias"
    alias.symlink_to(downloads)
    return [
        _torrent("around", folder, size=SIZE + 200, completed=SIZE + 200),
        _torrent("inside", alias / "pack/sub"),
    ]


def _a_film_each(downloads: Path) -> list[dict[str, Any]]:
    """Two films of one size in one folder, with a note which is both's."""
    folder = downloads / "show"
    for name in ("a.mkv", "b.mkv"):
        _write(folder / name)
    (folder / "both.nfo").write_bytes(b"x")
    return [
        _torrent(
            name,
            folder,
            save_path=str(downloads),
            size=SIZE + 1,
            completed=SIZE + 1,
        )
        for name in ("a", "b")
    ]


def _and_a_linked_one(
    root: Path, torrents: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Without a hardlink, a disk proves nothing."""
    linked = _write(root / "downloads/linked.mkv")
    _link(linked, root / "library/linked.mkv")
    return [*torrents, _torrent("linked", linked)]


@pytest.mark.parametrize(
    ("layout", "listed"),
    [(_named_alike, SIZE), (_nested, 2 * SIZE + 200), (_a_film_each, SIZE + 1)],
    ids=["alike but for case", "one inside another", "a film each"],
)
def test_a_figure_the_files_do_not_bear_out_keeps_its_warning(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    layout: Callable[[Path], list[dict[str, Any]]],
    listed: int,
) -> None:
    torrents = _and_a_linked_one(tmp_path, layout(tmp_path / "downloads"))
    configure_qbit_backend(client=FakeQbitClient(torrents=torrents))

    document = _preview(runner)
    table = runner.invoke(
        app, ["torrents", "delete", "--not-hardlinked", "--with-data"]
    )

    assert document["freed_bytes"] == listed
    assert "Hardlinks are not detected" in table.stdout


def test_a_figure_the_disk_now_exceeds_sends_nothing(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    downloads = tmp_path / "downloads"
    _write(downloads / "Rel/film/film.mkv")
    (downloads / "rel").symlink_to(downloads / "Rel")
    torrents = _and_a_linked_one(
        tmp_path,
        [_torrent(name, downloads / name / "film") for name in ("Rel", "rel")],
    )
    client = FakeQbitClient(torrents=torrents)
    configure_qbit_backend(client=client)

    def _apart() -> None:
        (downloads / "rel").unlink()
        _write(downloads / "rel/film/film.mkv")

    _change_before_the_send(monkeypatch, _apart)

    result = _delete(runner, "--yes")

    # The listed figure does not move: twice as much would now go.
    assert _sent(client) == []
    assert result.exit_code == ExitCode.ERROR, result.output
    assert "Hardlinks are not detected" in result.stdout


# Every command which takes the filters, with what it needs to run.
_TAKING_THE_FILTER: dict[str, list[str]] = {
    "peers": [],
    "torrents list": [],
    "torrents stats": [],
    "torrents inspect": [],
    "torrents search": ["e"],
    "torrents pause": [],
    "torrents resume": [],
    "torrents start": [],
    "torrents reannounce": [],
    "torrents delete": [],
    "torrents throttle": ["--down", "1MiB"],
    "torrents category set": ["new"],
    "torrents category clear": [],
    "torrents tag add": ["fresh"],
    "torrents tag remove": ["gone"],
    "trackers list": [],
    "trackers status": [],
}
_STOPPED = {"torrents resume", "torrents start"}
_CHANGING = {
    command
    for command in _TAKING_THE_FILTER
    if command.startswith("torrents ")
    and command.split()[1] not in ("list", "stats", "inspect", "search")
}
# What a command reads before the disk, or changes nothing with.
_BEFORE_THE_DISK = {"torrents_info", "torrents_trackers"}


def _taking_the_filter(command: Any, path: list[str]) -> set[str]:
    if below := getattr(command, "commands", None):
        return set().union(
            *(_taking_the_filter(c, [*path, n]) for n, c in below.items())
        )
    options = {o for parameter in command.params for o in parameter.opts}
    return {" ".join(path)} if "--not-hardlinked" in options else set()


def test_every_command_with_the_filter_is_tried_here() -> None:
    assert _taking_the_filter(get_command(app), []) == set(_TAKING_THE_FILTER)


@pytest.mark.parametrize("command", sorted(_TAKING_THE_FILTER))
def test_every_command_leaves_a_hardlinked_torrent_alone(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
) -> None:
    held = _write(tmp_path / "downloads/held.mkv")
    _link(held, tmp_path / "library/held.mkv")
    free = _write(tmp_path / "downloads/free.mkv")
    state = "stoppedUP" if command in _STOPPED else "uploading"
    client = FakeQbitClient(
        torrents=[
            _torrent(name, path, state=state, category="old", tags="gone")
            for name, path in (("held", held), ("free", free))
        ],
        categories={"old": {}, "new": {}},
    )
    configure_qbit_backend(client=client)
    real = link_filter.scan_hardlinks
    reads: list[None] = []

    def _scan(libraries: Any) -> Any:
        reads.append(None)
        return real(libraries)

    monkeypatch.setattr(link_filter, "scan_hardlinks", _scan)

    applied = ["--no-dry-run", "--yes"] if command in _CHANGING else []
    result = runner.invoke(
        app,
        [*command.split(), "--not-hardlinked", *_TAKING_THE_FILTER[command]]
        + applied,
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert reads
    named = repr([c for c in client.calls if c[0] not in _BEFORE_THE_DISK])
    assert _hash("held") not in named
    assert "held" not in result.stdout
    if command in _CHANGING:
        assert _hash("free") in named


@pytest.mark.parametrize("criterion", ["--tracker", "--unregistered"])
def test_it_narrows_what_a_tracker_criterion_keeps(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    criterion: str,
) -> None:
    library = _library(tmp_path)
    gone = {
        "url": "https://one.example/announce",
        "status": 4,
        "msg": "Unregistered torrent",
    }
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=library,
            trackers_by_hash={one["hash"]: [gone] for one in library},
        )
    )
    value = ["one.example"] if criterion == "--tracker" else []

    document = _preview(runner, criterion, *value)

    assert document["hashes"] == [_hash(n) for n in ("alone", "paired", "twin")]


def test_one_torrent_alone_cannot_be_judged() -> None:
    """Only a whole library tells what is linked: skipping the criterion
    would widen what a caller selects."""
    filters = TorrentFilter(not_hardlinked=not_hardlinked())

    with pytest.raises(ValueError, match="not_hardlinked"):
        matches_cheap_filters(make_torrent(hash="a" * 40), filters)


def test_without_the_filter_no_file_is_looked_at(
    tmp_path: Path,
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=_library(tmp_path)))

    def _refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the disk was read")

    monkeypatch.setattr(link_filter, "scan_hardlinks", _refuse)

    for argv in (
        ["torrents", "list"],
        ["torrents", "stats"],
        ["torrents", "delete", "--all", "--with-data", "--dry-run"],
    ):
        result = runner.invoke(app, argv)
        assert result.exit_code == ExitCode.SUCCESS, (argv, result.stderr)

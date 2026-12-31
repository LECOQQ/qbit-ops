"""Test the `torrents import` CLI command: options, output, exit codes."""

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.shared.bencode import decode_torrent
from qbit_ops.changes_store import read_journal
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from tests.integration._bencode import bencode
from tests.support import FakeQbitClient, make_interactive


def _build_torrent(name: str) -> bytes:
    payload = (f"synthetic payload for {name}".encode() * 64)[:16384]
    info = {
        "name": name,
        "piece length": 16384,
        "pieces": hashlib.sha1(payload, usedforsecurity=False).digest(),
        "length": len(payload),
    }
    return bencode({"info": info, "creation date": 0})


def _write_torrent(tmp_path: Path, name: str) -> Path:
    path = tmp_path / f"{name}.torrent"
    path.write_bytes(_build_torrent(name))
    return path


def _torrents_add_calls(client: FakeQbitClient) -> list[dict[str, Any]]:
    return [
        kwargs for name, _args, kwargs in client.calls if name == "torrents_add"
    ]


# --- dry-run is the default, and never mutates ---------------------------


@pytest.mark.parametrize("start", [False, True])
def test_import_journals_the_size_and_whether_it_waits(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    start: bool,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = _write_torrent(tmp_path, "sample")
    configure_qbit_backend(client=FakeQbitClient())

    arguments = ["torrents", "import", str(path), "--no-dry-run", "--yes"]
    result = runner.invoke(app, [*arguments, *(["--start"] * start)])

    assert result.exit_code == ExitCode.SUCCESS
    [entry] = read_journal()
    assert entry.record is not None
    info = decode_torrent(path.read_bytes()).root[b"info"]
    assert (entry.record.size_bytes, entry.record.stopped) == (
        info[b"length"],
        not start,
    )


def test_import_defaults_to_dry_run_and_performs_no_mutation(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    path = _write_torrent(tmp_path, "sample")
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["torrents", "import", str(path)])

    assert result.exit_code == ExitCode.SUCCESS
    assert "PREVIEW" in result.stdout
    assert client.added_torrent_files == []


def test_import_refuses_non_interactive_real_run_without_yes(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    path = _write_torrent(tmp_path, "sample")
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["torrents", "import", str(path), "--no-dry-run"]
    )

    assert result.exit_code == ExitCode.ERROR
    assert "--yes" in result.stderr
    assert client.added_torrent_files == []


# --- real import ----------------------------------------------------------


def test_import_yes_applies_without_prompting(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    path = _write_torrent(tmp_path, "sample")
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["torrents", "import", str(path), "--no-dry-run", "--yes"]
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert "APPLIED" in result.stdout
    assert len(client.added_torrent_files) == 1


def test_import_added_paused_by_default(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    path = _write_torrent(tmp_path, "sample")
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    runner.invoke(
        app, ["torrents", "import", str(path), "--no-dry-run", "--yes"]
    )

    calls = _torrents_add_calls(client)
    assert calls[0]["is_stopped"] is True


def test_import_start_flag_adds_unpaused(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    path = _write_torrent(tmp_path, "sample")
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    runner.invoke(
        app,
        ["torrents", "import", str(path), "--no-dry-run", "--yes", "--start"],
    )

    calls = _torrents_add_calls(client)
    assert calls[0]["is_stopped"] is False


def test_import_forwards_save_path_category_and_tags(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    path = _write_torrent(tmp_path, "sample")
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    runner.invoke(
        app,
        [
            "torrents",
            "import",
            str(path),
            "--no-dry-run",
            "--yes",
            "--save-path",
            "/downloads",
            "--category",
            "movies",
            "--tag",
            "imported",
            "--tag",
            "batch-1",
        ],
    )

    calls = _torrents_add_calls(client)
    assert calls[0]["save_path"] == "/downloads"
    assert calls[0]["category"] == "movies"
    assert calls[0]["tags"] == ["imported", "batch-1"]


# --- directory and zip sources ---------------------------------------------


def test_import_directory_recursive(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    _write_torrent(tmp_path, "a")
    nested = tmp_path / "nested"
    nested.mkdir()
    (nested / "b.torrent").write_bytes(_build_torrent("b"))
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "torrents",
            "import",
            str(tmp_path),
            "--no-dry-run",
            "--yes",
            "--recursive",
        ],
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert len(client.added_torrent_files) == 1
    assert len(client.added_torrent_files[0]) == 2


def test_import_zip_archive(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    zip_path = tmp_path / "archive.zip"
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("a.torrent", _build_torrent("a"))
        archive.writestr("b.torrent", _build_torrent("b"))
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["torrents", "import", str(zip_path), "--no-dry-run", "--yes"]
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert len(client.added_torrent_files[0]) == 2


# --- existing / duplicate / invalid classification -------------------------


def test_import_no_match_when_nothing_ready(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["torrents", "import", str(empty_dir)])

    assert result.exit_code == ExitCode.NO_MATCH


def test_import_invalid_file_forces_non_zero_exit_even_in_dry_run(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    _write_torrent(tmp_path, "good")
    (tmp_path / "bad.torrent").write_bytes(b"not bencode")
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["torrents", "import", str(tmp_path)])

    assert result.exit_code == ExitCode.ERROR
    assert "1" in result.stdout  # invalid count is reported


def test_import_skip_existing_silences_the_notice(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    torrent_bytes = _build_torrent("present")
    path = tmp_path / "present.torrent"
    path.write_bytes(torrent_bytes)
    info_hash = decode_torrent(torrent_bytes).info_hash
    client = FakeQbitClient(torrents=[{"hash": info_hash}])
    configure_qbit_backend(client=client)

    loud = runner.invoke(app, ["torrents", "import", str(path)])
    quiet = runner.invoke(
        app, ["torrents", "import", str(path), "--skip-existing"]
    )

    assert "already present" in loud.stderr
    assert "already present" not in quiet.stderr


def test_an_import_preview_ends_on_how_to_apply_it(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    present = _build_torrent("present")
    (tmp_path / "present.torrent").write_bytes(present)
    _write_torrent(tmp_path, "new")
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[{"hash": decode_torrent(present).info_hash}]
        )
    )

    result = runner.invoke(app, ["torrents", "import", str(tmp_path)])

    assert "already present" in result.stderr
    assert "--no-dry-run to apply" in result.output.splitlines()[-1]


# --- API failure ------------------------------------------------------------


def test_import_api_failure_is_reported_and_exits_non_zero(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    path = _write_torrent(tmp_path, "sample")
    client = FakeQbitClient(torrents_add_error=RuntimeError("boom"))
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["torrents", "import", str(path), "--no-dry-run", "--yes"]
    )

    assert result.exit_code == ExitCode.ERROR


def test_import_refused_by_qbittorrent_says_so_and_exits_non_zero(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    _write_torrent(tmp_path, "sample")
    client = FakeQbitClient(torrents_add_answer="Fails.")
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["torrents", "import", str(tmp_path), "--no-dry-run", "--yes"]
    )

    assert result.exit_code == ExitCode.ERROR
    assert "Import incomplete: 0 of 1" in result.stderr
    assert "sample.torrent" in result.stderr
    assert "torrents list" in result.stderr


def test_import_partly_refused_reports_each_status_in_json(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    first = _write_torrent(tmp_path, "a")
    _write_torrent(tmp_path, "b")
    first_hash = decode_torrent(first.read_bytes()).info_hash
    answer = {
        "success_count": 1,
        "failure_count": 1,
        "pending_count": 0,
        "added_torrent_ids": [first_hash],
    }
    configure_qbit_backend(client=FakeQbitClient(torrents_add_answer=answer))

    result = runner.invoke(
        app,
        [
            "torrents",
            "import",
            str(tmp_path),
            "--no-dry-run",
            "--yes",
            "--format",
            "json",
        ],
    )

    payload = json.loads(result.stdout)
    statuses = {r["hash"]: r["status"] for r in payload["results"]}
    assert sorted(statuses.values()) == ["failed", "imported"]
    assert statuses[first_hash] == "imported"
    assert all(
        r["message"] for r in payload["results"] if r["status"] == "failed"
    )
    assert result.exit_code == ExitCode.ERROR


def test_import_pending_torrents_are_reported_and_exit_non_zero(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    _write_torrent(tmp_path, "a")
    answer = {
        "success_count": 0,
        "failure_count": 0,
        "pending_count": 1,
        "added_torrent_ids": [],
    }
    configure_qbit_backend(client=FakeQbitClient(torrents_add_answer=answer))

    result = runner.invoke(
        app,
        [
            "torrents",
            "import",
            str(tmp_path),
            "--no-dry-run",
            "--yes",
            "--format",
            "json",
        ],
    )

    payload = json.loads(result.stdout)
    assert [r["status"] for r in payload["results"]] == ["pending"]
    assert result.exit_code == ExitCode.ERROR


@pytest.mark.parametrize("source", ["folder", "archive"])
def test_import_failure_text_shows_control_characters_visibly(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    source: str,
) -> None:
    """Windows holds no file of such a name, but an archive can."""
    name = "a\x1b[31mb\nImport incomplete: 99 of 99"
    if source == "folder":
        _write_torrent(tmp_path, name)
        path = tmp_path
    else:
        path = tmp_path / "archive.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(f"{name}.torrent", _build_torrent(name))
    configure_qbit_backend(client=FakeQbitClient(torrents_add_answer="Fails."))

    result = runner.invoke(
        app, ["torrents", "import", str(path), "--no-dry-run", "--yes"]
    )

    # The failing entry is named, so the two checks below look at it.
    assert "Import incomplete: 99" in result.stderr

    assert "\x1b" not in result.stderr
    assert not any(
        line.startswith("Import incomplete: 99")
        for line in result.stderr.splitlines()
    )
    assert result.exit_code == ExitCode.ERROR


def _hostile_error() -> RuntimeError:
    # Built here, never a real value.
    secret = "k" + "e" * 3 + "y9"
    return RuntimeError(
        f"bad http://tracker.example/announce?passkey={secret} and "
        f"http://user:{secret}@host.example/x \x1b[31mred\nforged"
    )


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_import_server_text_reaches_neither_text_nor_json_unsafe(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    output_format: str,
) -> None:
    _write_torrent(tmp_path, "sample")
    client = FakeQbitClient(torrents_add_error=_hostile_error())
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "torrents",
            "import",
            str(tmp_path),
            "--no-dry-run",
            "--yes",
            "--format",
            output_format,
        ],
    )

    shown = result.stdout + result.stderr
    assert "forged" in shown
    for leaked in ("tracker.example", "keeey9", "host.example", "\x1b"):
        assert leaked not in shown
    assert result.exit_code == ExitCode.ERROR


@pytest.mark.parametrize("answer_kind", ["fails", "partial", "pending"])
@pytest.mark.parametrize("assume_yes", [True, False])
def test_import_refused_screen_never_says_applied(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    answer_kind: str,
    assume_yes: bool,
) -> None:
    first = _write_torrent(tmp_path, "a")
    _write_torrent(tmp_path, "b")
    answer: Any = "Fails."
    if answer_kind != "fails":
        # "partial": one added, one refused; "pending": one added, one held.
        answer = {
            "success_count": 1,
            "failure_count": int(answer_kind == "partial"),
            "pending_count": int(answer_kind == "pending"),
            "added_torrent_ids": [decode_torrent(first.read_bytes()).info_hash],
        }
    configure_qbit_backend(client=FakeQbitClient(torrents_add_answer=answer))
    args = ["torrents", "import", str(tmp_path), "--no-dry-run"]
    if assume_yes:
        args.append("--yes")
    else:
        make_interactive(monkeypatch)

    result = runner.invoke(app, args, input="y\n")

    assert "INCOMPLETE" in result.stdout
    assert "APPLIED" not in result.stdout
    assert "Applied." not in result.stdout
    assert result.exit_code == ExitCode.ERROR


def test_import_complete_screen_still_says_applied(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _write_torrent(tmp_path, "a")
    configure_qbit_backend(client=FakeQbitClient())
    make_interactive(monkeypatch)

    result = runner.invoke(
        app,
        ["torrents", "import", str(tmp_path), "--no-dry-run"],
        input="y\n",
    )

    assert "APPLIED" in result.stdout
    assert "Applied." in result.stdout
    assert "INCOMPLETE" not in result.stdout


def test_import_lists_ten_refused_files_then_counts_the_rest(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    for index in range(12):
        _write_torrent(tmp_path, f"t{index:02d}")
    configure_qbit_backend(client=FakeQbitClient(torrents_add_answer="Fails."))

    result = runner.invoke(
        app, ["torrents", "import", str(tmp_path), "--no-dry-run", "--yes"]
    )

    listed = [
        line for line in result.stderr.splitlines() if ".torrent:" in line
    ]
    assert len(listed) == 10
    assert "and 2 more" in result.stderr
    assert "0 of 12" in result.stderr


# --- JSON output ------------------------------------------------------------


def test_import_json_output_schema(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    _write_torrent(tmp_path, "a")
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["torrents", "import", str(tmp_path), "--format", "json"]
    )

    payload = json.loads(result.stdout)
    assert payload["dry_run"] is True
    assert payload["ready"] == 1
    assert payload["results"] == []


def test_import_json_output_lists_results_on_real_import(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    _write_torrent(tmp_path, "a")
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "torrents",
            "import",
            str(tmp_path),
            "--no-dry-run",
            "--yes",
            "--format",
            "json",
        ],
    )

    payload = json.loads(result.stdout)
    assert payload["dry_run"] is False
    assert len(payload["results"]) == 1
    assert payload["results"][0]["status"] == "imported"


# --- confirmation flow (interactive, medium risk) --------------------------


def test_import_interactive_confirmation_can_be_declined(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    make_interactive(monkeypatch)
    path = _write_torrent(tmp_path, "sample")
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "import", str(path), "--no-dry-run"],
        input="n\n",
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert "Operation cancelled." in result.stdout
    assert client.added_torrent_files == []

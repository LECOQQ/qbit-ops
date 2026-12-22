"""Test the `backup restore` CLI command: options, output, exit codes."""

import builtins
import errno
import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.errors import QbitConnectionError
from qbit_core.features.backup import (
    BackupExportError,
    load_export_file,
    write_export_file,
)
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from tests.support import FakeQbitClient, make_torrent, use_windows_os

TORRENT_HASH = "hash-a"


def _write_export(tmp_path: Path, torrents: list[dict[str, Any]]) -> Path:
    path = tmp_path / "export.json"
    path.write_text(json.dumps({"torrents": torrents}), encoding="utf-8")
    return path


def _export_torrent(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "hash": TORRENT_HASH,
        "name": "Torrent A",
        "category": "movies",
        "tags": ["imported"],
        "trackers": [
            {
                "url": "https://tracker.example/announce",
                "status": "2",
                "disabled": False,
            }
        ],
    }
    entry.update(overrides)
    return entry


def _make_interactive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "qbit_ops.cli.rendering.is_interactive_terminal", lambda: True
    )


def test_restore_defaults_to_dry_run_and_performs_no_mutation(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    export_file = _write_export(tmp_path, [_export_torrent()])
    client = FakeQbitClient(
        torrents=[{"hash": TORRENT_HASH, "name": "Torrent A", "category": ""}]
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["backup", "restore", str(export_file)])

    assert result.exit_code == ExitCode.SUCCESS
    assert "PREVIEW" in result.stdout
    assert client.set_categories == []
    assert client.added_tags == []
    assert client.added_trackers == []


def test_restore_refuses_non_interactive_real_run_without_yes(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    export_file = _write_export(tmp_path, [_export_torrent()])
    client = FakeQbitClient(
        torrents=[{"hash": TORRENT_HASH, "name": "Torrent A", "category": ""}]
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["backup", "restore", str(export_file), "--no-dry-run"]
    )

    assert result.exit_code == ExitCode.ERROR
    assert "--yes" in result.stderr
    assert client.set_categories == []


def test_restore_yes_applies_without_prompting(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    export_file = _write_export(tmp_path, [_export_torrent()])
    client = FakeQbitClient(
        torrents=[{"hash": TORRENT_HASH, "name": "Torrent A", "category": ""}]
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["backup", "restore", str(export_file), "--no-dry-run", "--yes"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert "APPLIED" in result.stdout
    assert client.set_categories == [(TORRENT_HASH, "movies")]
    assert client.added_tags == [(TORRENT_HASH, ["imported"])]
    assert client.added_trackers == [
        (TORRENT_HASH, ["https://tracker.example/announce"])
    ]


def test_restore_never_overwrites_an_existing_category(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    export_file = _write_export(tmp_path, [_export_torrent(category="movies")])
    client = FakeQbitClient(
        torrents=[
            {"hash": TORRENT_HASH, "name": "Torrent A", "category": "kept"}
        ]
    )
    configure_qbit_backend(client=client)

    runner.invoke(
        app,
        ["backup", "restore", str(export_file), "--no-dry-run", "--yes"],
    )

    assert client.set_categories == []


def test_restore_no_match_when_nothing_present_locally(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    export_file = _write_export(tmp_path, [_export_torrent(hash="missing")])
    client = FakeQbitClient(torrents=[])
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["backup", "restore", str(export_file)])

    assert result.exit_code == ExitCode.NO_MATCH


def test_restore_api_failure_is_reported_and_exits_non_zero(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    export_file = _write_export(tmp_path, [_export_torrent()])
    client = FakeQbitClient(
        torrents=[{"hash": TORRENT_HASH, "name": "Torrent A", "category": ""}],
        set_category_error=RuntimeError("boom"),
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["backup", "restore", str(export_file), "--no-dry-run", "--yes"],
    )

    assert result.exit_code == ExitCode.ERROR


def test_restore_invalid_export_file_fails_cleanly(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    export_file = tmp_path / "bad.json"
    export_file.write_text("not json", encoding="utf-8")
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["backup", "restore", str(export_file)])

    assert result.exit_code == ExitCode.ERROR


def test_restore_json_output_schema(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    export_file = _write_export(tmp_path, [_export_torrent()])
    client = FakeQbitClient(
        torrents=[{"hash": TORRENT_HASH, "name": "Torrent A", "category": ""}]
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["backup", "restore", str(export_file), "--format", "json"]
    )

    payload = json.loads(result.stdout)
    assert payload["dry_run"] is True
    assert payload["matched"] == 1
    assert payload["category_changes"] == 1
    assert payload["result"] is None


def test_restore_json_output_reports_result_on_real_run(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    export_file = _write_export(tmp_path, [_export_torrent()])
    client = FakeQbitClient(
        torrents=[{"hash": TORRENT_HASH, "name": "Torrent A", "category": ""}]
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "backup",
            "restore",
            str(export_file),
            "--no-dry-run",
            "--yes",
            "--format",
            "json",
        ],
    )

    payload = json.loads(result.stdout)
    assert payload["dry_run"] is False
    assert payload["result"]["categories_restored"] == 1
    assert payload["result"]["tags_restored"] == 1
    assert payload["result"]["trackers_restored"] == 1
    assert payload["result"]["failures"] == []


def test_restore_verbose_never_prints_raw_tracker_urls(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
) -> None:
    export_file = _write_export(tmp_path, [_export_torrent()])
    client = FakeQbitClient(
        torrents=[{"hash": TORRENT_HASH, "name": "Torrent A", "category": ""}]
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["backup", "restore", str(export_file), "--verbose"]
    )

    assert "tracker.example" not in result.stdout


def test_restore_interactive_confirmation_can_be_declined(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _make_interactive(monkeypatch)
    export_file = _write_export(tmp_path, [_export_torrent()])
    client = FakeQbitClient(
        torrents=[{"hash": TORRENT_HASH, "name": "Torrent A", "category": ""}]
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["backup", "restore", str(export_file), "--no-dry-run"],
        input="n\n",
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert "Operation cancelled." in result.stdout
    assert client.set_categories == []


# --- backup export --output -------------------------------------------

SENTINEL_ANNOUNCE = "https://tracker.example/announce/PASSKEY_SENTINEL_4821"
LEAK_SENTINEL = "PASSKEY_SENTINEL_4821"


def _secret_client() -> FakeQbitClient:
    return FakeQbitClient(
        torrents=[make_torrent(hash=TORRENT_HASH, name="Torrent A")],
        trackers_by_hash={
            TORRENT_HASH: [{"url": SENTINEL_ANNOUNCE, "status": 2}]
        },
    )


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("umask", [0o022, 0o000, 0o277, 0o777])
def test_export_output_is_0600_whatever_the_umask(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    umask: int,
    existing: bool,
) -> None:
    configure_qbit_backend(client=_secret_client())
    target = tmp_path / "export.json"
    if existing:
        target.write_text("old", encoding="utf-8")
        target.chmod(0o644)

    previous = os.umask(umask)
    try:
        result = runner.invoke(
            app, ["backup", "export", "--output", str(target)]
        )
    finally:
        os.umask(previous)

    assert result.exit_code == ExitCode.SUCCESS
    assert _mode(target) == 0o600
    assert SENTINEL_ANNOUNCE in target.read_text(encoding="utf-8")


@pytest.mark.parametrize(("windows", "note"), [(False, " (0600)"), (True, "")])
def test_export_promises_a_mode_only_where_it_means_something(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    windows: bool,
    note: str,
) -> None:
    configure_qbit_backend(client=_secret_client())
    target = tmp_path / "export.json"
    if windows:
        use_windows_os(monkeypatch)

    result = runner.invoke(app, ["backup", "export", "--output", str(target)])

    assert result.exit_code == ExitCode.SUCCESS
    assert f"Wrote {target}{note}\n" in result.stdout
    assert SENTINEL_ANNOUNCE in target.read_text(encoding="utf-8")


def test_export_output_replaces_a_wider_existing_file_with_0600(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    configure_qbit_backend(client=_secret_client())
    target = tmp_path / "export.json"
    target.write_text("old", encoding="utf-8")
    target.chmod(0o644)

    result = runner.invoke(app, ["backup", "export", "--output", str(target)])

    assert result.exit_code == ExitCode.SUCCESS
    assert _mode(target) == 0o600
    assert json.loads(target.read_text(encoding="utf-8"))["torrents"]
    assert list(tmp_path.iterdir()) == [target]


def test_export_output_keeps_the_announce_url_off_stdout_and_stderr(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    configure_qbit_backend(client=_secret_client())
    target = tmp_path / "export.json"

    for extra in ([], ["--format", "json"], ["--format", "jsonl"]):
        result = runner.invoke(
            app, ["backup", "export", "--output", str(target), *extra]
        )
        assert result.exit_code == ExitCode.SUCCESS
        assert LEAK_SENTINEL not in result.stdout
        assert LEAK_SENTINEL not in result.stderr
        assert str(target) in result.stdout


def test_export_output_with_a_machine_format_prints_one_valid_document(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    configure_qbit_backend(client=_secret_client())
    target = tmp_path / "export.json"

    result = runner.invoke(
        app,
        ["backup", "export", "--output", str(target), "--format", "json"],
    )

    report = json.loads(result.stdout)
    assert report["output"] == str(target)
    assert report["summary"]["torrents"] == 1
    assert result.stderr == ""


def test_export_output_jsonl_is_one_line_and_loadable(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    configure_qbit_backend(client=_secret_client())
    target = tmp_path / "export.jsonl"

    result = runner.invoke(
        app,
        ["backup", "export", "--output", str(target), "--format", "jsonl"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert len(target.read_text(encoding="utf-8").splitlines()) == 1
    assert load_export_file(target)["torrents"]


def test_export_output_refuses_the_table_format(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    configure_qbit_backend(client=_secret_client())
    target = tmp_path / "export.json"

    result = runner.invoke(
        app,
        ["backup", "export", "--output", str(target), "--format", "table"],
    )

    assert result.exit_code == ExitCode.ERROR
    assert not target.exists()


def test_export_output_round_trips_through_restore_preview(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    source = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_HASH, name="Torrent A", category="movies")
        ],
        trackers_by_hash={
            TORRENT_HASH: [{"url": SENTINEL_ANNOUNCE, "status": 2}]
        },
    )
    configure_qbit_backend(client=source)
    target = tmp_path / "export.json"
    runner.invoke(app, ["backup", "export", "--output", str(target)])
    destination = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_HASH, name="Torrent A", category="")
        ]
    )
    configure_qbit_backend(client=destination)

    result = runner.invoke(
        app, ["backup", "restore", str(target), "--format", "json"]
    )

    report = json.loads(result.stdout)
    assert result.exit_code == ExitCode.SUCCESS
    assert report["dry_run"] is True
    assert report["matched"] == 1
    assert report["category_changes"] == 1
    assert report["tracker_changes"] == 1
    assert destination.set_categories == []


def test_export_to_stdout_still_prints_the_full_export(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_secret_client())

    result = runner.invoke(app, ["backup", "export", "--format", "json"])

    assert json.loads(result.stdout)["torrents"][0]["hash"] == TORRENT_HASH


def test_export_output_replaces_a_symlink_not_its_target(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    configure_qbit_backend(client=_secret_client())
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    link = tmp_path / "export.json"
    link.symlink_to(victim)

    result = runner.invoke(app, ["backup", "export", "--output", str(link)])

    assert result.exit_code == ExitCode.SUCCESS
    assert victim.read_text(encoding="utf-8") == "keep me"
    assert not link.is_symlink()
    assert _mode(link) == 0o600


def test_export_output_in_a_missing_directory_fails_cleanly(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    configure_qbit_backend(client=_secret_client())
    target = tmp_path / "absent" / "export.json"

    result = runner.invoke(app, ["backup", "export", "--output", str(target)])

    assert result.exit_code == ExitCode.ERROR
    assert "Unable to write export file" in result.stderr
    assert "Traceback" not in result.output
    assert list(tmp_path.iterdir()) == []


def test_export_output_failure_keeps_the_previous_export_and_leaves_no_temp(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure_qbit_backend(client=_secret_client())
    target = tmp_path / "export.json"
    target.write_text("previous", encoding="utf-8")

    def _refuse(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("qbit_core.shared.private_file.os.replace", _refuse)

    result = runner.invoke(app, ["backup", "export", "--output", str(target)])

    assert result.exit_code == ExitCode.ERROR
    assert "No space left on device" in result.stderr
    assert target.read_text(encoding="utf-8") == "previous"
    assert list(tmp_path.iterdir()) == [target]


def test_export_output_qbittorrent_failure_keeps_the_previous_export(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    configure_qbit_backend(client_error=QbitConnectionError("unreachable"))
    target = tmp_path / "export.json"
    target.write_text("previous", encoding="utf-8")

    result = runner.invoke(app, ["backup", "export", "--output", str(target)])

    assert result.exit_code == ExitCode.ERROR
    assert target.read_text(encoding="utf-8") == "previous"
    assert list(tmp_path.iterdir()) == [target]


# --- write_export_file: temporary file ---------------------------------

PRIVATE_FILE_MODULE = "qbit_core.shared.private_file"
TEMP_PREFIX = ".backup-export-"


def _tiny_state() -> dict[str, Any]:
    return {"summary": {"torrents": 0}, "torrents": []}


class _WriteSpy:
    """Wrap the temporary file's handle to observe or interrupt a write."""

    def __init__(self, handle: Any, on_write: Any) -> None:
        self._handle = handle
        self._on_write = on_write

    def __enter__(self) -> "_WriteSpy":
        self._handle.__enter__()
        return self

    def __exit__(self, *exc: Any) -> Any:
        return self._handle.__exit__(*exc)

    def fileno(self) -> int:
        return self._handle.fileno()

    def write(self, text: str) -> int:
        self._on_write(os.fstat(self._handle.fileno()))
        return self._handle.write(text)


def _spy_on_writes(monkeypatch: pytest.MonkeyPatch, on_write: Any) -> None:
    monkeypatch.setattr(
        f"{PRIVATE_FILE_MODULE}.open",
        lambda *args, **kwargs: _WriteSpy(
            builtins.open(*args, **kwargs), on_write
        ),
        raising=False,
    )


def test_export_temp_file_is_0600_before_its_first_byte(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    modes: list[int] = []
    _spy_on_writes(
        monkeypatch, lambda info: modes.append(stat.S_IMODE(info.st_mode))
    )

    previous = os.umask(0o277)
    try:
        write_export_file(tmp_path / "export.json", _tiny_state())
    finally:
        os.umask(previous)

    assert modes == [0o600]


def _interrupt_before_creation(monkeypatch: pytest.MonkeyPatch) -> None:
    def _interrupt(*_args: Any, **_kwargs: Any) -> int:
        raise KeyboardInterrupt

    monkeypatch.setattr(f"{PRIVATE_FILE_MODULE}.os.open", _interrupt)


def _interrupt_after_creation(monkeypatch: pytest.MonkeyPatch) -> None:
    def _interrupt(*_args: Any, **_kwargs: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(f"{PRIVATE_FILE_MODULE}.os.fchmod", _interrupt)


def _interrupt_during_write(monkeypatch: pytest.MonkeyPatch) -> None:
    def _interrupt(_info: Any) -> None:
        raise KeyboardInterrupt

    _spy_on_writes(monkeypatch, _interrupt)


def _interrupt_before_replace(monkeypatch: pytest.MonkeyPatch) -> None:
    def _interrupt(*_args: Any, **_kwargs: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(f"{PRIVATE_FILE_MODULE}.os.replace", _interrupt)


@pytest.mark.parametrize(
    "interrupt",
    [
        _interrupt_before_creation,
        _interrupt_after_creation,
        _interrupt_during_write,
        _interrupt_before_replace,
    ],
)
def test_interrupted_export_leaves_no_temp_and_keeps_the_previous_export(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, interrupt: Any
) -> None:
    target = tmp_path / "export.json"
    target.write_text("previous", encoding="utf-8")
    interrupt(monkeypatch)
    descriptors_before = len(os.listdir("/dev/fd"))

    # `caught` keeps the traceback, and so the frames, alive: a descriptor
    # only closed by garbage collection would still be open below.
    with pytest.raises(KeyboardInterrupt) as caught:
        write_export_file(target, _tiny_state())

    assert caught.value is not None
    assert list(tmp_path.iterdir()) == [target]
    assert target.read_text(encoding="utf-8") == "previous"
    assert len(os.listdir("/dev/fd")) == descriptors_before


def test_export_with_a_taken_temp_name_fails_and_removes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        f"{PRIVATE_FILE_MODULE}.secrets.token_hex", lambda _n: "same"
    )
    foreign = tmp_path / f"{TEMP_PREFIX}same.tmp"
    foreign.write_text("someone else's", encoding="utf-8")

    with pytest.raises(BackupExportError):
        write_export_file(tmp_path / "export.json", _tiny_state())

    assert foreign.read_text(encoding="utf-8") == "someone else's"
    assert list(tmp_path.iterdir()) == [foreign]

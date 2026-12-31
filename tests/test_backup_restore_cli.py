"""Test the `backup restore` CLI command: options, output, exit codes."""

import builtins
import errno
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi
from typer.testing import CliRunner

from qbit_core.errors import QbitAuthenticationError, QbitConnectionError
from qbit_core.features.backup import (
    BackupExportError,
    apply_backup_restore,
    diff_backup_exports,
    load_export_file,
    plan_backup_restore,
    write_export_file,
)
from qbit_core.qbit.client import (
    UNENCODABLE_VALUE_MESSAGE,
)
from qbit_ops.cli import rendering
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from tests.support import (
    FakeQbitClient,
    make_interactive,
    make_torrent,
    use_windows_os,
)

TORRENT_HASH = "hash-a"
FULL_HASH = "0123456789abcdef0123456789abcdef01234567"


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

    result = runner.invoke(
        app, ["backup", "restore", str(export_file), "--verbose"]
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert "PREVIEW" in result.stdout
    assert "--no-dry-run to apply" in result.stdout.splitlines()[-1]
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


@pytest.mark.parametrize(
    "options", [[], ["--format", "json"], ["--no-dry-run", "--yes"]]
)
def test_restore_says_where_the_added_trackers_announce(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    options: list[str],
) -> None:
    key = "c0de" * 8
    torrents = [
        _export_torrent(
            hash=torrent_hash,
            trackers=[
                {"url": f"https://{host}/{key}/announce?key={key}"}
                for host in hosts
            ],
        )
        for torrent_hash, hosts in (
            ("hash-a", ["b.example", "b.example:81"]),
            ("hash-b", ["b.example"]),
        )
    ]
    client = FakeQbitClient(
        torrents=[
            {"hash": "hash-a", "name": "A"},
            {"hash": "hash-b", "name": "B"},
        ]
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["backup", "restore", str(_write_export(tmp_path, torrents)), *options],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert (
        "announce to b.example (2 torrents), b.example:81 (1 torrent)."
        in " ".join(result.stderr.split())
    )
    assert key not in result.output
    if "json" in options:
        assert json.loads(result.stdout)["tracker_hosts"] == {
            "b.example": 2,
            "b.example:81": 1,
        }


def test_restore_verbose_leaves_the_json_alone(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    export_file = _write_export(tmp_path, [_export_torrent()])
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                {"hash": TORRENT_HASH, "name": "Torrent A", "category": ""}
            ]
        )
    )

    result = runner.invoke(
        app,
        ["backup", "restore", str(export_file), "--verbose"]
        + ["--format", "json"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    json.loads(result.stdout)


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
    make_interactive(monkeypatch)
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


# --- backup diff: category, tags and unreadable files --------------------


def _write_pair(
    tmp_path: Path, baseline: dict[str, Any], target: dict[str, Any]
) -> list[str]:
    paths: list[str] = []
    for name, fields in (("old.json", baseline), ("new.json", target)):
        path = tmp_path / name
        entry = {"hash": "h1", "name": "T", "normalized_trackers": []}
        path.write_text(
            json.dumps({"torrents": [{**entry, **fields}]}), encoding="utf-8"
        )
        paths.append(str(path))
    return paths


def test_diff_shows_category_and_tag_changes(
    runner: CliRunner, tmp_path: Path
) -> None:
    url = "https://a.example/UNMISTAKABLE-TAG/announce"
    paths = _write_pair(
        tmp_path,
        {"category": "", "tags": ["keep", "old"]},
        {"category": "[red]x[/red]", "tags": ["new\x1b[2J", "keep", url]},
    )

    text = runner.invoke(app, ["backup", "diff", *paths])
    machine = runner.invoke(app, ["backup", "diff", *paths, "--format", "json"])

    assert "UNMISTAKABLE" not in text.stdout + machine.stdout

    assert text.exit_code == ExitCode.NO_MATCH
    assert "[red]x[/red]" in text.stdout
    assert "(none)" in text.stdout
    assert "new\\x1b[2J" in text.stdout
    assert "\x1b[2J" not in text.stdout
    assert machine.exit_code == ExitCode.NO_MATCH
    report = json.loads(machine.stdout)
    assert report["category_changes"][0]["target"] == "[red]x[/red]"
    assert report["tag_changes"][0]["removed"] == ["old"]
    assert report["summary"]["tag_changes"] == 1


def test_diff_of_an_older_export_says_unknown_and_exits_zero(
    runner: CliRunner, tmp_path: Path
) -> None:
    paths = _write_pair(tmp_path, {}, {"category": "tv", "tags": ["a"]})

    text = runner.invoke(app, ["backup", "diff", *paths])
    machine = runner.invoke(app, ["backup", "diff", *paths, "--format", "json"])

    assert text.exit_code == ExitCode.SUCCESS
    assert "unknown" in text.stdout
    assert "identical" not in text.stdout
    assert machine.exit_code == ExitCode.SUCCESS
    assert json.loads(machine.stdout)["summary"]["identical"] is None


def test_diff_table_never_counts_an_uncompared_field_as_zero(
    runner: CliRunner, tmp_path: Path
) -> None:
    paths = _write_pair(
        tmp_path,
        {"normalized_trackers": ["a.example"]},
        {"normalized_trackers": ["b.example"]},
    )

    result = runner.invoke(app, ["backup", "diff", *paths])

    rows = dict(
        line.rsplit(maxsplit=1)
        for line in result.stdout.splitlines()
        if line.startswith(("category", "tag changes"))
    )
    assert [value for value in rows.values()] == ["unknown", "unknown"]


def test_diff_table_keeps_the_count_beside_a_partly_uncompared_field(
    runner: CliRunner, tmp_path: Path
) -> None:
    recorded = {"name": "T", "category": "tv", "tags": ["a"]}
    paths = []
    for name, changed in (("old.json", "tv"), ("new.json", "films")):
        torrents = [
            {**recorded, "hash": "h1", "category": changed},
            {"hash": "h2", "name": "U"},
        ]
        path = tmp_path / name
        path.write_text(json.dumps({"torrents": torrents}), encoding="utf-8")
        paths.append(str(path))

    result = runner.invoke(app, ["backup", "diff", *paths])

    rows = dict(
        line.split(" changes")
        for line in result.stdout.splitlines()
        if line.startswith(("category changes", "tag changes"))
    )
    assert {name: value.strip() for name, value in rows.items()} == {
        "category": "1 (unknown for 1)",
        "tag": "0 (unknown for 1)",
    }


def _column(out: str, header: str, next_header: str | None) -> str:
    """Join what one column of the last table holds, folded or not."""
    lines = out.splitlines()
    headed = [i for i, line in enumerate(lines) if header in line]
    assert headed, f"no {header!r} column:\n{out}"
    top = headed[0]
    start = lines[top].index(header)
    end = lines[top].index(next_header) if next_header else None
    return "".join(line[start:end].strip() for line in lines[top + 1 :])


_SHARED_START = "movies/documentaries/"
_LONG_WORD = "abcdefghij" * 6


@pytest.mark.parametrize(
    ("field", "old", "new"),
    [
        pytest.param(
            "category",
            _SHARED_START + "nature-4k-remux",
            _SHARED_START + "history-4k-remux",
            id="categories-with-the-same-start",
        ),
        pytest.param(
            "category",
            _LONG_WORD[:-1] + "Y",
            _LONG_WORD[:-1] + "Z",
            id="60-characters-without-a-space",
        ),
        pytest.param(
            "tags",
            _SHARED_START + "nature-4k-remux",
            _SHARED_START + "history-4k-remux",
            id="long-tags",
        ),
        pytest.param(
            "tags",
            _SHARED_START + "keep",
            _LONG_WORD,
            id="60-character-tag-without-a-space",
        ),
    ],
)
def test_diff_table_at_80_columns_keeps_the_torrent_and_both_values(
    runner: CliRunner,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    field: str,
    old: str,
    new: str,
) -> None:
    monkeypatch.setattr(rendering.console, "width", 80)
    entry = {"hash": FULL_HASH, "name": "Some Torrent Name"}
    paths = []
    for filename, value in (("old.json", old), ("new.json", new)):
        path = tmp_path / filename
        recorded = value if field == "category" else [value]
        path.write_text(
            json.dumps({"torrents": [{**entry, field: recorded}]}),
            encoding="utf-8",
        )
        paths.append(str(path))

    result = runner.invoke(app, ["backup", "diff", *paths])

    # Tags are listed as added then removed: the new value comes first.
    headers, values = (
        (("Baseline", "Target"), (old, new))
        if field == "category"
        else (("Tags Added", "Tags Removed"), (new, old))
    )
    out = result.stdout
    assert result.exit_code == ExitCode.NO_MATCH, result.output
    assert FULL_HASH in out, out
    assert "Some Torrent Name" in out, out
    assert _column(out, headers[0], headers[1]) == values[0], out
    assert _column(out, headers[1], None) == values[1], out


# What a JSON `\udcff` escape reads as: a character no output can encode.
_UNPRINTABLE = "x\udcff"
_SHOWN = "x\\udcff"


def _strings(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [s for item in value.items() for s in _strings(list(item))]
    if isinstance(value, list):
        return [s for item in value for s in _strings(item)]
    return [value] if isinstance(value, str) else []


@pytest.mark.parametrize(
    "options",
    [[], ["--reveal-sensitive"], ["--format", "json"], ["--format", "jsonl"]],
    ids=["table", "revealed", "json", "jsonl"],
)
def test_diff_shows_a_character_no_output_can_encode(
    runner: CliRunner, tmp_path: Path, options: list[str]
) -> None:
    url = f"http://{_UNPRINTABLE}.example/announce"
    paths = _write_pair(
        tmp_path,
        {"category": "", "tags": []},
        {
            "category": _UNPRINTABLE,
            "tags": [_UNPRINTABLE],
            "normalized_trackers": [url],
        },
    )
    added = {"hash": "h2", "name": _UNPRINTABLE}
    payload = json.loads(Path(paths[1]).read_text(encoding="utf-8"))
    payload["torrents"].append(added)
    payload["tracker_usage"] = {url: 1}
    Path(paths[1]).write_text(json.dumps(payload), encoding="utf-8")

    result = runner.invoke(app, ["backup", "diff", *paths, *options])
    same = runner.invoke(app, ["backup", "diff", paths[1], paths[1], *options])

    assert same.exit_code == ExitCode.SUCCESS, same.output
    assert result.exit_code == ExitCode.NO_MATCH, result.output
    if "--format" not in options:
        assert _SHOWN in result.stdout
        return
    # Escaped on the wire, the exact value once read.
    assert _UNPRINTABLE in _strings(json.loads(result.stdout))


@pytest.mark.parametrize(
    "options",
    [["--verbose"], ["--no-dry-run", "--yes", "--format", "json"]],
    ids=["details", "applied-json"],
)
def test_restore_shows_a_character_no_output_can_encode(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    options: list[str],
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=TORRENT_HASH, name=_UNPRINTABLE, category="")
        ]
    )
    configure_qbit_backend(client=client)
    export_file = _write_export(
        tmp_path,
        [_export_torrent(category=_UNPRINTABLE, tags=[_UNPRINTABLE])],
    )

    result = runner.invoke(
        app, ["backup", "restore", str(export_file), *options]
    )

    if "json" not in options:
        assert result.exit_code == ExitCode.SUCCESS, result.output
        assert _SHOWN in result.stdout
        return
    # No request can carry it: each action fails and says why.
    assert result.exit_code == ExitCode.ERROR, result.output
    failures = json.loads(result.stdout)["result"]["failures"]
    assert [(f["action"], f["message"]) for f in failures] == [
        (action, UNENCODABLE_VALUE_MESSAGE)
        for action in ("create_category", "set_category", "add_tags")
    ]
    assert failures[0]["name"] == _UNPRINTABLE
    assert client.created_categories == []


@pytest.mark.parametrize("verbose", [[], ["--verbose"]], ids=["plain", "v"])
def test_restore_table_lists_failed_actions_and_never_calls_them_restored(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    verbose: list[str],
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    export_file = _write_export(tmp_path, [_export_torrent()])
    client = FakeQbitClient(
        torrents=[{"hash": TORRENT_HASH, "name": "Torrent A", "category": ""}],
        set_category_error=RuntimeError("boom"),
    )
    configure_qbit_backend(client=client)
    argv = ["backup", "restore", str(export_file), "--no-dry-run", "--yes"]

    result = runner.invoke(app, [*argv, *verbose])

    assert result.exit_code == ExitCode.ERROR
    assert "set_category" in result.stderr
    assert "boom" in result.stderr
    assert "APPLIED" not in result.output
    rows = [line for line in result.stdout.splitlines() if "movies" in line]
    assert len(rows) == len(verbose)
    assert not any("restored" in line for line in rows)


@pytest.mark.parametrize("command", ["diff", "restore"])
def test_a_file_that_is_not_utf8_exits_one(
    runner: CliRunner, tmp_path: Path, command: str
) -> None:
    export_file = tmp_path / "export.json"
    export_file.write_bytes("é".encode("latin-1"))
    arguments = [str(export_file)] * (2 if command == "diff" else 1)

    result = runner.invoke(app, ["backup", command, *arguments])

    assert result.exit_code == ExitCode.ERROR
    assert "Internal error" not in result.stderr


# --- backup export: destination checked before any request ---------------


def _destination(tmp_path: Path, case: str) -> Path:
    if case == "missing folder":
        return tmp_path / "absent" / "export.json"
    if case == "folder in place":
        (tmp_path / "export.json").mkdir()
        return tmp_path / "export.json"
    if case == "folder is a file":
        (tmp_path / "file").write_text("kept", encoding="utf-8")
        return tmp_path / "file" / "export.json"
    if case == "name too long":
        return tmp_path / ("n" * 300)
    (tmp_path / "locked").mkdir(mode=0o500)
    return tmp_path / "locked" / "export.json"


@pytest.mark.parametrize(
    "case",
    [
        "missing folder",
        "folder in place",
        "folder is a file",
        "name too long",
        pytest.param(
            "folder not writable",
            marks=pytest.mark.skipif(
                not hasattr(os, "geteuid") or os.geteuid() == 0,
                reason="needs POSIX permissions and a non-root user",
            ),
        ),
    ],
)
def test_export_refuses_a_destination_before_any_request(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: str,
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=[]))
    opened: list[str] = []
    monkeypatch.setattr(
        "qbit_ops.cli.error_boundary.create_qbit_client",
        lambda: opened.append("client"),
    )
    output = _destination(tmp_path, case)
    before = sorted(tmp_path.rglob("*"))

    result = runner.invoke(app, ["backup", "export", "--output", str(output)])

    assert result.exit_code == ExitCode.ERROR
    assert "Unable to write export file" in result.stderr
    assert opened == []
    assert sorted(tmp_path.rglob("*")) == before


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges")
def test_export_still_replaces_a_symlink_to_a_folder(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    configure_qbit_backend(client=FakeQbitClient(torrents=[]))
    folder = tmp_path / "folder"
    folder.mkdir()
    output = tmp_path / "export.json"
    output.symlink_to(folder, target_is_directory=True)

    result = runner.invoke(app, ["backup", "export", "--output", str(output)])

    assert result.exit_code == ExitCode.SUCCESS
    assert not output.is_symlink()
    assert list(folder.iterdir()) == []


# --- RSS auto-download rules ---------------------------------------------

FEED_KEY = "UNMISTAKABLE-feed-passkey"
FEED = f"https://feeds.example/rss?passkey={FEED_KEY}"


def _rule(**settings: Any) -> dict[str, Any]:
    return {
        "enabled": True,
        "mustContain": "linux",
        "affectedFeeds": [FEED],
        "lastMatch": "",
        **settings,
    }


def _write_rules_export(
    path: Path, rules: Any, torrents: list[dict[str, Any]] | None = None
) -> Path:
    path.write_text(
        json.dumps({"torrents": torrents or [], "rss_rules": rules}),
        encoding="utf-8",
    )
    return path


def _rule_writes(client: FakeQbitClient) -> list[str]:
    return [args[0] for name, args, _ in client.calls if name == "rss_set_rule"]


def _rule_set() -> tuple[dict[str, Any], FakeQbitClient]:
    """One rule to add, one already there, one there with other settings."""
    exported = {
        "new": _rule(),
        "same": _rule(lastMatch="before"),
        "other": _rule(mustContain="bsd"),
    }
    client = FakeQbitClient(
        torrents=[],
        rss_rules={
            "same": _rule(lastMatch="after", priority=3),
            "other": _rule(
                mustContain="hurd", affectedFeeds=[f"{FEED}&extra=1"]
            ),
        },
    )
    return exported, client


def test_export_keeps_the_rules_and_their_feed_addresses_in_the_file(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(torrents=[], rss_rules={"new": _rule()})
    )
    output = tmp_path / "export.json"

    result = runner.invoke(
        app,
        ["backup", "export", "--output", str(output), "--format", "json"],
    )

    assert result.exit_code == ExitCode.SUCCESS
    state = json.loads(output.read_text(encoding="utf-8"))
    assert state["rss_rules"] == {"new": _rule()}
    assert state["summary"]["rss_rules"] == 1
    assert json.loads(result.stdout)["summary"]["rss_rules"] == 1
    assert FEED_KEY not in result.output


@pytest.mark.parametrize(
    "error",
    [
        QbitConnectionError(f"UNMISTAKABLE-cause {FEED}"),
        QbitAuthenticationError(f"UNMISTAKABLE-cause {FEED}"),
        OSError(f"UNMISTAKABLE-cause {FEED}"),
        qbittorrentapi.APIError("UNMISTAKABLE-cause"),
        None,
    ],
    ids=["connection", "login", "socket", "library", "not-rules"],
)
def test_export_says_unreadable_rules_are_unknown_not_none(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    error: Exception | None,
) -> None:
    client = FakeQbitClient(
        torrents=[],
        rss_rules={"new": "not a rule"},
        rss_rules_error=error,
    )
    configure_qbit_backend(client=client)
    output = tmp_path / "export.json"

    result = runner.invoke(app, ["backup", "export", "--output", str(output)])

    assert result.exit_code == ExitCode.SUCCESS
    state = json.loads(output.read_text(encoding="utf-8"))
    assert state["rss_rules"] is None
    assert state["summary"]["rss_rules"] is None
    assert "unknown" in result.stdout
    assert "⚠" in result.stderr
    # A bare library error is an unreadable answer: its text is not said.
    said = error is not None and type(error) is not qbittorrentapi.APIError
    assert ("UNMISTAKABLE-cause" in result.stderr) is said
    assert FEED_KEY not in result.output


def test_export_does_not_hide_a_defect_behind_unknown_rules(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    client = FakeQbitClient(
        torrents=[], rss_rules_error=TypeError("UNMISTAKABLE-defect")
    )
    configure_qbit_backend(client=client)
    output = tmp_path / "export.json"

    result = runner.invoke(app, ["backup", "export", "--output", str(output)])

    assert result.exit_code != ExitCode.SUCCESS
    assert not output.exists()


@pytest.mark.parametrize(
    "options",
    [[], ["--verbose"], ["--format", "json"], ["--verbose", "--no-dry-run"]],
    ids=["preview", "verbose", "json", "declined"],
)
def test_restore_shows_rules_without_their_feed_addresses(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
    options: list[str],
) -> None:
    caplog.set_level("DEBUG")
    exported, client = _rule_set()
    # A rule's name is free text: one of each fate carries an address.
    for fate in ("added", "unchanged", "differing"):
        exported[f"{fate} {FEED}"] = _rule()
    client.rules[f"unchanged {FEED}"] = _rule()
    client.rules[f"differing {FEED}"] = _rule(mustContain="hurd")
    configure_qbit_backend(client=client)
    make_interactive(monkeypatch)
    export_file = _write_rules_export(tmp_path / "export.json", exported)

    result = runner.invoke(
        app, ["backup", "restore", str(export_file), *options], input="n\n"
    )

    assert _rule_writes(client) == []
    assert "rss" in result.stdout.lower()
    assert FEED_KEY not in result.output
    assert FEED_KEY not in caplog.text


def test_restore_adds_only_the_rules_whose_name_is_free(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    exported, client = _rule_set()
    other_before = dict(client.rules["other"])
    configure_qbit_backend(client=client)
    export_file = _write_rules_export(tmp_path / "export.json", exported)

    result = runner.invoke(
        app,
        [
            *["backup", "restore", str(export_file), "--no-dry-run", "--yes"],
            *["--format", "json"],
        ],
    )

    # No torrent matched: the rules alone make something to restore.
    assert result.exit_code == ExitCode.SUCCESS
    assert _rule_writes(client) == ["new"]
    assert client.rules["new"] == _rule()
    assert client.rules["other"] == other_before
    payload = json.loads(result.stdout)
    assert payload["rss_rules"] == {
        "to_add": ["new"],
        "unchanged": ["same"],
        "differing": ["other"],
    }
    assert payload["result"]["rss_rules_restored"] == 1
    assert FEED_KEY not in result.output


def test_restore_names_a_rule_it_will_not_overwrite(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    exported, client = _rule_set()
    del exported["new"]
    configure_qbit_backend(client=client)
    export_file = _write_rules_export(tmp_path / "export.json", exported)

    result = runner.invoke(
        app, ["backup", "restore", str(export_file), "--no-dry-run", "--yes"]
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert _rule_writes(client) == []
    assert "other" in result.stderr
    assert "same" not in result.stderr


@pytest.mark.parametrize("output_format", ["table", "json"])
@pytest.mark.parametrize(
    ("options", "answer"),
    [(["--no-dry-run"], "n\n"), (["--no-dry-run"], "y\n"), ([], "")],
    ids=["declined", "confirmed", "preview"],
)
def test_restore_says_what_it_leaves_once_and_before_asking(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    options: list[str],
    answer: str,
    output_format: str,
) -> None:
    exported, client = _rule_set()
    exported["zz-mine"] = _rule()
    client.rules["zz-mine"] = _rule(mustContain="hurd")
    configure_qbit_backend(client=client)
    make_interactive(monkeypatch)
    export_file = _write_rules_export(tmp_path / "export.json", exported)

    result = runner.invoke(
        app,
        [
            *["backup", "restore", str(export_file), *options],
            *["--format", output_format],
        ],
        input=answer,
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert result.stderr.count("zz-mine") == 1
    if options:
        # Both warnings: the rules left out, and the download one.
        assert result.stderr.partition("[y/n]")[0].count("⚠") == 2
    if output_format == "json" and answer != "n\n":
        assert "rss_rules" in json.loads(result.stdout)


@pytest.mark.parametrize("output_format", ["table", "json"])
def test_restore_masks_the_feed_address_a_refused_rule_echoes(
    runner: CliRunner,
    configure_qbit_backend,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
    output_format: str,
) -> None:
    caplog.set_level("DEBUG")
    client = FakeQbitClient(
        torrents=[], set_rule_error=RuntimeError(f"refused {FEED}")
    )
    configure_qbit_backend(client=client)
    export_file = _write_rules_export(
        tmp_path / "export.json", {f"named {FEED}": _rule()}
    )

    result = runner.invoke(
        app,
        [
            *["backup", "restore", str(export_file), "--no-dry-run", "--yes"],
            *["--verbose", "--format", output_format],
        ],
    )

    assert result.exit_code == ExitCode.ERROR
    assert "set_rss_rule" in result.output
    assert FEED_KEY not in result.output
    assert FEED_KEY not in caplog.text


def test_restore_changes_nothing_when_the_live_rules_are_unreadable(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path
) -> None:
    client = FakeQbitClient(
        torrents=[{"hash": TORRENT_HASH, "name": "Torrent A", "category": ""}],
        rss_rules={"new": "not a rule"},
    )
    configure_qbit_backend(client=client)
    export_file = _write_rules_export(
        tmp_path / "export.json",
        {"new": _rule()},
        [_export_torrent(trackers=[])],
    )

    result = runner.invoke(
        app, ["backup", "restore", str(export_file), "--no-dry-run", "--yes"]
    )

    assert result.exit_code == ExitCode.ERROR
    assert client.set_categories == []
    assert _rule_writes(client) == []
    assert FEED_KEY not in result.output


def test_apply_does_not_overwrite_a_rule_added_after_the_preview() -> None:
    client = FakeQbitClient(torrents=[])
    export = {
        "torrents": [],
        "rss_rules": {"changed": _rule(), "identical": _rule()},
    }
    plan = plan_backup_restore(client, export)
    client.rules = {
        "changed": _rule(mustContain="hurd"),
        "identical": _rule(),
    }

    result = apply_backup_restore(client, plan)

    assert _rule_writes(client) == []
    assert result.rules_restored == 0
    assert [(f.action, f.name) for f in result.failures] == [
        ("set_rss_rule", "changed")
    ]


@pytest.mark.parametrize(
    ("live", "recorded", "writes"),
    [
        (["mine"], ["mine ", " mine", "mine\t"], 0),
        (["mine "], ["mine"], 0),
        ([], ["new", "new ", " new"], 1),
        (["mine"], ["Mine"], 1),
    ],
    ids=["file-spaced", "live-spaced", "twice-in-file", "other-case"],
)
def test_a_name_that_differs_only_by_spaces_around_it_is_taken(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    live: list[str],
    recorded: list[str],
    writes: int,
) -> None:
    client = FakeQbitClient(
        torrents=[], rss_rules={name: _rule() for name in live}
    )
    configure_qbit_backend(client=client)
    export_file = _write_rules_export(
        tmp_path / "export.json", {name: _rule() for name in recorded}
    )

    result = runner.invoke(
        app,
        [
            *["backup", "restore", str(export_file), "--no-dry-run", "--yes"],
            *["--format", "json"],
        ],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert len(_rule_writes(client)) == writes
    left = json.loads(result.stdout)["rss_rules"]["differing"]
    assert len(left) == len(recorded) - writes


def test_apply_takes_a_spaced_name_added_after_the_preview_as_taken() -> None:
    client = FakeQbitClient(torrents=[])
    plan = plan_backup_restore(
        client, {"torrents": [], "rss_rules": {"new": _rule()}}
    )
    client.rules = {"new ": _rule()}

    result = apply_backup_restore(client, plan)

    assert _rule_writes(client) == []
    assert [failure.name for failure in result.failures] == ["new"]


def test_a_rule_found_identical_at_apply_time_is_not_counted_as_added(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = FakeQbitClient(torrents=[])
    configure_qbit_backend(client=client)
    make_interactive(monkeypatch)
    export_file = _write_rules_export(
        tmp_path / "export.json", {"early": _rule(), "new": _rule()}
    )
    summaries: list[dict[str, Any]] = []
    tables: list[list[list[str]]] = []

    def _answer_yes_after_another_session_added_one(_: str) -> bool:
        client.rules["early"] = _rule()
        return True

    monkeypatch.setattr(
        rendering, "confirm", _answer_yes_after_another_session_added_one
    )
    monkeypatch.setattr(
        rendering, "print_summary", lambda rows: summaries.append(rows)
    )
    monkeypatch.setattr(
        rendering,
        "print_table",
        lambda title, columns, rows: tables.append(rows),
    )

    result = runner.invoke(
        app,
        ["backup", "restore", str(export_file), "--no-dry-run", "--verbose"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert _rule_writes(client) == ["new"]
    assert summaries[-1]["rss_rules_to_add"] == 1
    assert summaries[-1]["rss_rules_unchanged"] == 1
    actions = {row[2]: row[0] for row in tables[-1]}
    assert actions == {"early": "unchanged", "new": "restored"}


def test_the_question_counts_the_enabled_rules_to_add(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    client = FakeQbitClient(torrents=[])
    configure_qbit_backend(client=client)
    make_interactive(monkeypatch)
    unset = _rule()
    del unset["enabled"]
    export_file = _write_rules_export(
        tmp_path / "export.json",
        {"on": _rule(), "unset": unset, "off": _rule(enabled=False)},
    )
    asked: list[str] = []

    def _decline(prompt: str) -> bool:
        asked.append(prompt)
        return False

    monkeypatch.setattr(rendering, "confirm", _decline)

    runner.invoke(app, ["backup", "restore", str(export_file), "--no-dry-run"])

    # The last two numbers asked about: rules to add, then enabled ones.
    # A rule without the setting is enabled for qBittorrent.
    assert re.findall(r"\d+", asked[0])[-2:] == ["3", "2"]
    assert _rule_writes(client) == []


@pytest.mark.parametrize("output_format", ["table", "json", "jsonl"])
def test_diff_masks_an_address_in_the_name_of_a_setting(
    runner: CliRunner, tmp_path: Path, output_format: str
) -> None:
    setting = f"by {FEED}"
    baseline = _write_rules_export(
        tmp_path / "a.json", {"mine": _rule(**{setting: 1})}
    )
    target = _write_rules_export(
        tmp_path / "b.json", {"mine": _rule(**{setting: 2})}
    )

    result = runner.invoke(
        app,
        [
            *["backup", "diff", str(baseline), str(target)],
            *["--format", output_format],
        ],
    )

    assert result.exit_code == ExitCode.NO_MATCH
    assert "mine" in result.stdout
    assert "by " in result.stdout
    assert FEED_KEY not in result.output


def test_apply_writes_no_rule_it_cannot_check_first() -> None:
    client = FakeQbitClient(torrents=[])
    plan = plan_backup_restore(
        client, {"torrents": [], "rss_rules": {"new": _rule()}}
    )
    client.rss_rules_error = QbitConnectionError("lost")

    result = apply_backup_restore(client, plan)

    assert _rule_writes(client) == []
    assert [failure.name for failure in result.failures] == ["new"]
    assert FEED_KEY not in repr(plan)


@pytest.mark.parametrize(
    ("export", "expected"),
    [
        ({}, None),
        (
            {"rss_rules": None},
            {"to_add": None, "unchanged": None, "differing": None},
        ),
        ({"rss_rules": {}}, {"to_add": [], "unchanged": [], "differing": []}),
    ],
    ids=["older-export", "rules-not-read", "no-rule"],
)
def test_restore_without_recorded_rules_reads_none(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    export: dict[str, Any],
    expected: Any,
) -> None:
    client = FakeQbitClient(
        torrents=[{"hash": TORRENT_HASH, "name": "Torrent A", "category": ""}]
    )
    configure_qbit_backend(client=client)
    export_file = tmp_path / "export.json"
    export_file.write_text(
        json.dumps({"torrents": [_export_torrent(trackers=[])], **export}),
        encoding="utf-8",
    )

    result = runner.invoke(
        app, ["backup", "restore", str(export_file), "--format", "json"]
    )

    assert result.exit_code == ExitCode.SUCCESS
    assert json.loads(result.stdout)["rss_rules"] == expected
    assert "rss_rules" not in [name for name, _, _ in client.calls]


@pytest.mark.parametrize(
    "rules", [[], "all", {"new": FEED}, {"new": [FEED]}, 0]
)
def test_an_export_with_malformed_rules_is_refused(
    runner: CliRunner, tmp_path: Path, rules: Any
) -> None:
    export_file = _write_rules_export(tmp_path / "export.json", rules)

    for command in (
        ["backup", "restore", str(export_file)],
        ["backup", "diff", str(export_file), str(export_file)],
    ):
        result = runner.invoke(app, command)

        assert result.exit_code == ExitCode.ERROR
        assert "rss_rules" in result.output
        assert FEED_KEY not in result.output


@pytest.mark.parametrize("output_format", ["table", "json", "jsonl"])
@pytest.mark.parametrize("reveal", [[], ["--reveal-sensitive"]])
def test_diff_names_changed_rules_and_settings_but_no_value(
    runner: CliRunner,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
    output_format: str,
    reveal: list[str],
) -> None:
    caplog.set_level("DEBUG")
    baseline = _write_rules_export(
        tmp_path / "a.json",
        {"gone": _rule(), "kept": _rule(), f"named {FEED}": _rule()},
    )
    target = _write_rules_export(
        tmp_path / "b.json",
        {
            "fresh": _rule(),
            "kept": _rule(affectedFeeds=[f"{FEED}&extra=1"], lastMatch="x"),
            f"altered {FEED}": _rule(savePath=FEED),
        },
    )
    state = json.loads(baseline.read_text(encoding="utf-8"))
    state["rss_rules"][f"altered {FEED}"] = _rule(savePath="")
    _write_rules_export(baseline, state["rss_rules"])

    result = runner.invoke(
        app,
        [
            *["backup", "diff", str(baseline), str(target)],
            *["--format", output_format, *reveal],
        ],
    )

    assert result.exit_code == ExitCode.NO_MATCH
    for word in ("fresh", "gone", "kept", "affectedFeeds"):
        assert word in result.stdout
    assert "lastMatch" not in result.stdout
    # A rule's own name is shown as written under `--reveal-sensitive`,
    # like any other name of the report.
    if not reveal:
        assert FEED_KEY not in result.output
    assert FEED_KEY not in caplog.text


@pytest.mark.parametrize(
    ("baseline", "target", "identical", "unknown"),
    [
        ({}, {}, True, False),
        ({"rss_rules": {}}, {"rss_rules": {}}, True, False),
        ({"rss_rules": {"a": {}}}, {}, None, True),
        ({}, {"rss_rules": {"a": {}}}, None, True),
        ({"rss_rules": None}, {"rss_rules": None}, None, True),
        ({"rss_rules": None}, {}, None, True),
        ({"rss_rules": {}}, {"rss_rules": {"a": {}}}, False, False),
    ],
)
def test_diff_never_reads_unrecorded_rules_as_no_rule(
    baseline: dict[str, Any],
    target: dict[str, Any],
    identical: bool | None,
    unknown: bool,
) -> None:
    summary = diff_backup_exports(
        {"torrents": [], **baseline}, {"torrents": [], **target}
    )["summary"]

    assert summary["identical"] is identical
    assert summary["rss_rules_unknown"] is unknown
    compared = "rss_rules" in baseline and "rss_rules" in target
    compared = compared and None not in (
        baseline["rss_rules"],
        target["rss_rules"],
    )
    assert (summary["rss_rules_added"] is None) is not compared

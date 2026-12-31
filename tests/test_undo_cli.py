"""The change journal, and `qbit-ops undo`, through the CLI."""

import json
import os
import re
import shlex
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi
import requests
from typer.testing import CliRunner

from qbit_core.errors import QbitAuthenticationError, QbitBannedError
from qbit_core.shared.execution import MutationOperation
from qbit_ops import changes_store
from qbit_ops.changes_store import (
    MAY_BE_TOO_LARGE,
    NOT_RECORDED,
    NOT_UPDATED,
    TOO_LARGE,
    address_keys,
    instance_keys,
    read_journal,
    record_and_apply,
)
from qbit_ops.cli import rendering
from qbit_ops.cli.app import app
from qbit_ops.cli.commands.undo import (
    CHANGED_SINCE_PREVIEW,
    CONFIGURATION_UNREAD,
    NOT_FINISHED,
    NOTHING_IN_LATEST,
    PARTLY_UNDONE,
)
from tests.conftest import ConfigureQbitBackend
from tests.support import make_interactive
from tests.test_tui_state import _aim, _controller
from tests.test_undo import (
    OTHER_TRACKER,
    PUBLIC_TRACKER,
    LiveClient,
    states,
    torrent,
    tracker,
)

HOST = "http://admin:UNMISTAKABLE-HOSTPASS@qbit.example:8080"
OLD_KEYED = "https://tracker.example.org/announce?passkey=UNMISTAKABLE-OLD-KEY"
NEW_KEYED = "https://tracker.example.org/announce?passkey=UNMISTAKABLE-NEW-KEY"
MOVED_KEYED = "https://moved.example.net/announce?passkey=UNMISTAKABLE-NEXT"
APPLY = ["--no-dry-run", "--yes"]
# Apart from the word before it: written whole, the scan for secrets reads a
# real key, and its exceptions name a line that moves.
MADE_UP = "UNMISTAKABLE"


@pytest.fixture
def journal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tmp_path / "state" / "qbit-ops" / "changes"


def live(*torrents: dict[str, Any], **options: Any) -> LiveClient:
    client = LiveClient(list(torrents), **options)
    client.host = HOST  # type: ignore[attr-defined]
    return client


def whole_journal(journal: Path) -> str:
    return "".join(
        path.read_text(encoding="utf-8") for path in sorted(journal.iterdir())
    )


def entry_of(journal: Path) -> changes_store.JournalEntry:
    (entry,) = read_journal()
    assert entry.record is not None
    return entry


def test_an_applied_change_is_written_for_its_owner_alone(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = live(torrent("a"), torrent("b", state="stoppedUP"))
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["torrents", "pause", "--all", *APPLY[:1]])

    assert result.exit_code == 0, result.output
    entry = entry_of(journal)
    assert entry.state == "applied"
    assert entry.instance == instance_keys(client)[0]
    assert entry.record is not None
    assert entry.record.action == "torrents_pause"
    assert [t.hash for t in entry.record.torrents] == ["a"]
    assert journal.stat().st_mode & 0o777 == 0o700
    assert entry.path.stat().st_mode & 0o777 == 0o600
    assert [path.name for path in journal.iterdir()] == [entry.path.name]


def test_tags_given_with_commas_are_removed_and_undone(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = live(torrent("a", tags="old"))
    configure_qbit_backend(client=client)

    def tags_after(*command: str) -> str:
        result = runner.invoke(app, [*command, "--no-dry-run"])
        assert result.exit_code == 0, result.output
        return client.torrents[0]["tags"]

    add = ("torrents", "tag", "add", " keep , linux,", "--all")
    remove = ("torrents", "tag", "remove", "keep,linux", "--all")
    assert tags_after(*add) == "keep, linux, old"
    assert tags_after("undo", "--yes") == "old"
    assert tags_after(*add) == "keep, linux, old"
    assert "NO_CHANGES" in runner.invoke(app, add).output
    assert tags_after(*remove) == "old"
    assert tags_after("undo", "--yes") == "keep, linux, old"


def test_a_preview_writes_nothing(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    configure_qbit_backend(client=live(torrent("a")))

    result = runner.invoke(app, ["torrents", "pause", "--all"])

    assert result.exit_code == 0, result.output
    assert not journal.exists()


@pytest.mark.parametrize(
    ("error", "state", "kept"),
    [
        (RuntimeError, "partial", ["a"]),
        # The call cut by Ctrl-C may still be carried out.
        (KeyboardInterrupt, "unconfirmed", ["a", "b"]),
    ],
)
def test_a_change_cut_short_keeps_what_may_have_been_altered(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    error: type[BaseException],
    state: str,
    kept: list[str],
) -> None:
    class CutShort(LiveClient):
        def torrents_remove_trackers(
            self, torrent_hash: str, urls: list[str]
        ) -> None:
            if torrent_hash == "b":
                raise error()
            super().torrents_remove_trackers(torrent_hash, urls)

    client = CutShort(
        [torrent("a"), torrent("b")],
        trackers_by_hash={
            name: [tracker(PUBLIC_TRACKER), tracker(OTHER_TRACKER)]
            for name in ("a", "b")
        },
    )
    client.host = HOST  # type: ignore[attr-defined]
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["trackers", "remove", "--tracker", PUBLIC_TRACKER, *APPLY]
    )

    assert result.exit_code != 0
    entry = entry_of(journal)
    assert entry.state == state
    assert entry.record is not None
    assert [t.hash for t in entry.record.torrents] == kept
    assert entry.record.count == len(kept)
    preview = runner.invoke(app, ["undo", "--format", "json"])
    assert json.loads(preview.stdout)["unfinished"] is (state != "partial")


@pytest.mark.parametrize(
    ("failing", "entries"),
    [("create_category_error", 0), ("set_category_error", 1)],
)
def test_the_journal_keeps_a_new_category_only_once_it_exists(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    failing: str,
    entries: int,
) -> None:
    client = live(torrent("a"), **{failing: RuntimeError("refused")})
    configure_qbit_backend(client=client)
    arguments = ["torrents", "category", "set", "films", "--create", "--all"]

    result = runner.invoke(app, [*arguments, *APPLY])

    assert result.exit_code != 0
    assert len(read_journal()) == entries


def test_a_preview_with_nothing_to_restore_lists_no_table(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = live(torrent("a"))
    configure_qbit_backend(client=client)
    runner.invoke(app, ["torrents", "pause", "--all", *APPLY[:1]])
    client.torrents_start(["a"])

    result = runner.invoke(app, ["undo", entry_of(journal).id, "--verbose"])

    assert result.exit_code == 0, result.output
    assert "Would restore" not in result.stdout


@pytest.mark.parametrize("command", ["torrents delete --all", "undo"])
def test_a_change_confirmed_at_the_prompt_is_applied_in_its_json(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    monkeypatch: pytest.MonkeyPatch,
    journal: Path,
    command: str,
) -> None:
    client = live(torrent("a"))
    configure_qbit_backend(client=client)
    if command == "undo":
        runner.invoke(app, ["torrents", "pause", "--all", *APPLY])
    make_interactive(monkeypatch)
    arguments = [*command.split(), "--no-dry-run", "--format", "json"]

    result = runner.invoke(app, arguments, input="y\n")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert (payload["status"], payload["dry_run"]) == ("applied", False)


def test_the_command_to_apply_is_printed_on_one_line(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    monkeypatch: pytest.MonkeyPatch,
    journal: Path,
) -> None:
    configure_qbit_backend(client=live(torrent("a")))
    runner.invoke(app, ["torrents", "pause", "--all", *APPLY[:1]])
    identifier = entry_of(journal).id
    monkeypatch.setattr(rendering.console, "_width", 20)

    result = runner.invoke(app, ["undo"])

    command = f"qbit-ops undo {identifier} --no-dry-run"
    assert f"Apply with: {command}" in result.stdout.splitlines()


def test_the_list_names_the_instance_of_an_entry_without_a_name(
    runner: CliRunner,
    two_instances: dict[str, LiveClient],
    journal: Path,
) -> None:
    box = ["--instance", "box"]
    run(runner, "torrents", "tag", "add", "seen", "--all", *box, *APPLY)
    path = entry_of(journal).path
    held = json.loads(path.read_text(encoding="utf-8"))
    del held["name"]
    path.write_text(json.dumps(held), encoding="utf-8")

    listed = run(runner, "undo", "--list", "--format", "json")

    (change,) = json.loads(listed.stdout)["changes"]
    assert change["instance"] == "box"


def test_a_configured_instance_that_cannot_be_read_is_not_said_gone(
    runner: CliRunner,
    two_instances: dict[str, LiveClient],
    monkeypatch: pytest.MonkeyPatch,
    journal: Path,
) -> None:
    box = ["--instance", "box"]
    run(runner, "torrents", "tag", "add", "seen", "--all", *box, *APPLY)
    identifier = entry_of(journal).id
    monkeypatch.delenv("QBIT_BOX_PASSWORD")

    result = runner.invoke(app, ["undo", identifier])

    assert result.exit_code == 1, result.output
    assert CONFIGURATION_UNREAD.format(name="box") in said(result)


def test_a_change_that_altered_nothing_leaves_no_entry(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = live(torrent("a"), set_category_error=RuntimeError("no"))
    client.categories["films"] = {"name": "films"}
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app, ["torrents", "category", "set", "films", "--all", *APPLY]
    )

    assert result.exit_code != 0
    assert read_journal() == []


def test_a_restore_with_failures_keeps_only_what_it_restored(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    tmp_path: Path,
) -> None:
    client = live(
        torrent("a", category="films", tags="kept"),
        categories={"films": {"name": "films"}},
    )
    configure_qbit_backend(client=client)
    export = tmp_path / "export.json"
    exported = runner.invoke(app, ["backup", "export", "--output", str(export)])
    assert exported.exit_code == 0, exported.output
    client.torrents[0].update(category="", tags="")
    client.add_tags_error = RuntimeError("no")

    runner.invoke(app, ["backup", "restore", str(export), *APPLY])

    entry = entry_of(journal)
    assert entry.state == "partial"
    assert entry.record is not None
    (recorded,) = entry.record.torrents
    assert [change.kind for change in recorded.changes] == ["category"]


@pytest.mark.parametrize("broken", ["directory", "reading"])
def test_a_journal_that_cannot_be_written_does_not_stop_the_change(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    broken: str,
) -> None:
    class Unreadable(LiveClient):
        def torrents_info(self, torrent_hashes: Any = None, **kwargs: Any):
            if torrent_hashes is not None:
                raise RuntimeError("http://user:UNMISTAKABLE-PASS@qbit/")
            return super().torrents_info(torrent_hashes, **kwargs)

    client: LiveClient = live(torrent("a"))
    if broken == "directory":
        journal.parent.parent.write_text("not a directory", encoding="utf-8")
    else:
        client = Unreadable([torrent("a")])
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["torrents", "pause", "--all", "--no-dry-run"])

    assert result.exit_code == 0, result.output
    assert states(client) == ["stoppedUP"]
    assert NOT_RECORDED in " ".join(result.stderr.split())
    assert "UNMISTAKABLE" not in result.output + result.stderr


def test_a_journal_that_cannot_be_closed_is_said(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written: list[str] = []
    write = changes_store.write_private_text

    def once(path: Path, text: str, **kwargs: Any) -> None:
        if written:
            raise OSError("disk full")
        written.append(text)
        write(path, text, **kwargs)

    monkeypatch.setattr(changes_store, "write_private_text", once)
    client = live(torrent("a"))
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["torrents", "pause", "--all", "--no-dry-run"])

    assert result.exit_code == 0, result.output
    assert NOT_UPDATED in " ".join(result.stderr.split())
    # What was written before the change stays.
    assert entry_of(journal).state == "applying"


def test_no_passkey_nor_password_reaches_the_journal(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    tmp_path: Path,
) -> None:
    named = f"release {OLD_KEYED}"
    client = live(
        torrent("a", name=named, category=OLD_KEYED, tags=OLD_KEYED),
        trackers_by_hash={"a": [tracker(OLD_KEYED), tracker(PUBLIC_TRACKER)]},
        categories={"films": {"name": "films"}},
    )
    configure_qbit_backend(client=client)
    export = tmp_path / "export.json"
    runner.invoke(app, ["backup", "export", "--output", str(export)])
    magnet = f"magnet:?xt=urn:btih:{'a' * 40}&tr={OLD_KEYED}"
    commands: list[tuple[list[str], str]] = [
        (["torrents", "category", "set", "films", "--all", *APPLY], ""),
        (["torrents", "tag", "remove", OLD_KEYED, "--all", *APPLY], ""),
        (["torrents", "tag", "add", "seen", "--all", *APPLY], ""),
        (["torrents", "pause", "--all", "--no-dry-run"], ""),
        (
            ["trackers", "replace-passkey", "--passkey-stdin", *APPLY],
            "UNMISTAKABLE-OLD-KEY\nUNMISTAKABLE-NEW-KEY\n",
        ),
        (
            [
                "trackers",
                "replace",
                "--source",
                NEW_KEYED,
                "--target",
                MOVED_KEYED,
                *APPLY,
            ],
            "",
        ),
        (
            [
                "trackers",
                "add-if-present",
                "--source",
                PUBLIC_TRACKER,
                "--target",
                NEW_KEYED,
                *APPLY,
            ],
            "",
        ),
        (["trackers", "remove", "--tracker", MOVED_KEYED, *APPLY], ""),
        (["torrents", "add", magnet, *APPLY], ""),
        (["backup", "restore", str(export), *APPLY], ""),
        (["torrents", "delete", "--all", *APPLY], ""),
    ]

    for argv, stdin in commands:
        result = runner.invoke(app, argv, input=stdin)
        assert result.exit_code == 0, (argv[:2], result.output)

    # The witness: every change did go through the journal.
    actions = [
        entry.record.action
        for entry in reversed(read_journal())
        if entry.record is not None
    ]
    assert actions == [
        "torrents_category_set",
        "torrents_tag_remove",
        "torrents_tag_add",
        "torrents_pause",
        "trackers_replace_passkey",
        "trackers_replace",
        "trackers_add_if_present",
        "trackers_remove",
        "torrents_add",
        "backup_restore",
        "torrents_delete",
    ]
    content = whole_journal(journal)
    for secret in (
        "UNMISTAKABLE",
        "passkey=",
        "magnet:",
        "isolated-password",
    ):
        assert secret not in content, secret


@pytest.mark.parametrize(
    "content",
    [
        "",
        "not json",
        "[]",
        "null",
        "[" * 100_000,
        '{"version": 2}',
        "{entry}version=2",
        "{entry}state=lost",
        "{entry}count=-1",
        "{entry}count=true",
        "{entry}count=1000000000000",
        "{entry}version=true",
        "{entry}version=1.0",
        '{entry}torrents=[{"hash": "https://t.example/announce?passkey=x", '
        '"name": "n", "changes": []}]',
        '{entry}torrents=[{"hash": "a", "name": "n", "changes": [{"kind": '
        '"download_limit", "before": 9223372036854775808, "after": 0, '
        '"key": "", "tier": 0, "into": ""}]}]',
        "{entry}torrents={}",
        '{entry}torrents=[{"hash": "all", "name": "n", "changes": []}]',
        '{entry}torrents=[{"hash": "a|b", "name": "n", "changes": []}]',
        '{entry}torrents=[{"hash": "a", "name": 1, "changes": []}]',
        '{entry}torrents=[{"hash": "a", "name": "n", "changes": {}}]',
        "{change}kind=files",
        "{change}before=paused",
        '{change}tier="0"',
        "{change}tier=-1",
        "{change}tier=100000000",
        "{change}key=null",
        "{entry}action=files_shred",
        '{entry}torrents=[{"hash": "a", "name": "n", "changes": [{"kind": '
        '"tracker", "before": true, "after": false, "key": '
        '"https://t.example/announce?passkey=x", "tier": 0, "into": ""}]}]',
        '{entry}torrents=[{"hash": "a", "name": "n", "changes": [{"kind": '
        '"tracker", "before": true, "after": false, "key": '
        '"https://t.example/announce", "tier": 0, "into": '
        '"https://t.example/abc/announce"}]}]',
        # A text qbit-ops would not have written is not shown either.
        '{entry}kept=["https://t.example/announce?passkey=x"]',
    ],
)
def test_a_damaged_or_later_entry_is_listed_as_unreadable(
    journal: Path, content: str
) -> None:
    change = {
        "kind": "run",
        "before": "running",
        "after": "stopped",
        "key": "",
        "tier": 0,
        "into": "",
    }
    entry = {
        "version": 1,
        "id": "0" * 8,
        "at": "2026-01-01T00:00:00Z",
        "instance": "i",
        "state": "applied",
        "undone_at": None,
        "action": "torrents_pause",
        "count": 1,
        "kept": [],
        "torrents": [{"hash": "a", "name": "n", "changes": [change]}],
    }
    journal.mkdir(parents=True)
    path = journal / f"{1:019d}-{'0' * 8}.json"
    path.write_text(json.dumps(entry), encoding="utf-8")
    assert read_journal()[0].record is not None

    for marker, target in (("{entry}", entry), ("{change}", change)):
        if content.startswith(marker):
            name, _, value = content.removeprefix(marker).partition("=")
            try:
                target[name] = json.loads(value)
            except ValueError:
                target[name] = value
            content = json.dumps(entry)
    path.write_text(content, encoding="utf-8")

    (read,) = read_journal()

    assert read.record is None
    assert read.id == "0" * 8


@pytest.mark.parametrize(
    "held",
    [
        {"kind": "category", "before": "passkey: UNMISTAKABLE-0123"},
        {"kind": "category", "before": f"API_Key: {MADE_UP}2024"},
        {
            "kind": "tag",
            "before": False,
            "after": True,
            "key": "https://t.example/announce?x=UNMISTAKABLE1",
        },
    ],
)
def test_a_value_an_earlier_version_wrote_costs_only_itself(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    held: dict[str, Any],
) -> None:
    client = live(
        torrent("a", category="old"),
        torrent("b", category="old"),
        categories={"old": {"name": "old"}},
    )
    configure_qbit_backend(client=client)
    runner.invoke(
        app, ["torrents", "category", "set", "new", "--create", "--all", *APPLY]
    )
    path = entry_of(journal).path
    entry = json.loads(path.read_text(encoding="utf-8"))
    entry["torrents"][0]["changes"][0].update(held)
    path.write_text(json.dumps(entry), encoding="utf-8")

    result = runner.invoke(app, ["undo", *APPLY])

    assert "UNMISTAKABLE" not in result.output
    assert "1 value(s) that look like" in " ".join(result.output.split())
    restored = entry["torrents"][1]["hash"]
    assert {item["hash"]: item["category"] for item in client.torrents} == {
        entry["torrents"][0]["hash"]: "new",
        restored: "old",
    }


def test_a_name_put_in_the_file_by_hand_is_not_shown(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = live(torrent("a"))
    configure_qbit_backend(client=client)
    runner.invoke(app, ["torrents", "pause", "--all", *APPLY[:1]])
    path = entry_of(journal).path
    held = json.loads(path.read_text(encoding="utf-8"))
    held["torrents"][0]["name"] = OLD_KEYED
    path.write_text(json.dumps(held), encoding="utf-8")
    client.torrents.clear()

    result = runner.invoke(app, ["undo", "--format", "json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["gone"] == [
        {"hash": "a", "name": "<redacted>"}
    ]
    assert "UNMISTAKABLE" not in result.output


def test_a_journal_directory_open_to_others_is_closed_when_read(
    journal: Path,
) -> None:
    journal.mkdir(parents=True)
    journal.chmod(0o755)

    assert read_journal() == []

    assert journal.stat().st_mode & 0o777 == 0o700


def test_a_pipe_named_like_an_entry_is_not_waited_on(journal: Path) -> None:
    journal.mkdir(parents=True)
    os.mkfifo(journal / f"{1:019d}-{'0' * 8}.json")
    read: list[changes_store.JournalEntry] = []
    reader = threading.Thread(
        target=lambda: read.extend(read_journal()), daemon=True
    )

    reader.start()
    reader.join(timeout=10)

    assert not reader.is_alive()
    assert [entry.record for entry in read] == [None]


@pytest.mark.parametrize("writable", [True, False])
def test_a_change_applied_from_the_tui_is_journaled_too(
    journal: Path, writable: bool
) -> None:
    client = live(torrent("a"))
    if not writable:
        journal.parent.parent.write_text("not a directory", encoding="utf-8")
    controller = _controller(client)
    controller.refresh()
    plan = _aim(controller, "pause", ("a",))

    assert controller.apply_bulk_plan(plan)

    assert states(client) == ["stoppedUP"]
    if writable:
        assert controller.journal_failure is None
        entry = entry_of(journal)
        assert entry.state == "applied"
        assert entry.record is not None
        assert entry.record.action == "torrents_pause"
    else:
        assert controller.journal_failure == NOT_RECORDED


def pause_one(client: LiveClient) -> None:
    record_and_apply(
        client,
        MutationOperation.TORRENTS_ADD,
        type("Plan", (), {"sources": ("one",)})(),
        lambda: None,
        warn=pytest.fail,
    )


def test_two_writers_at_once_lose_nothing(journal: Path) -> None:
    writers = [
        threading.Thread(target=pause_one, args=(live(),)) for _ in range(40)
    ]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join()

    entries = read_journal()

    assert len(entries) == 40
    assert all(entry.state == "applied" for entry in entries)
    assert len(list(journal.iterdir())) == 40


@pytest.mark.parametrize(
    ("limit", "value"),
    [("MAX_ENTRIES", 3), ("MAX_JOURNAL_BYTES", 900)],
)
def test_the_journal_drops_its_oldest_entries(
    journal: Path,
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
    value: int,
) -> None:
    monkeypatch.setattr(changes_store, limit, value)
    seen: list[str] = []
    for _ in range(8):
        pause_one(live())
        seen.append(read_journal()[0].id)

    kept = [entry.id for entry in read_journal()]

    assert 0 < len(kept) < 8
    assert kept == seen[::-1][: len(kept)]
    if limit == "MAX_ENTRIES":
        assert len(kept) == 3
    else:
        assert sum(p.stat().st_size for p in journal.iterdir()) <= value


def test_the_trim_keeps_the_entry_just_written(
    journal: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pause_one(live())
    older = read_journal()[0].id
    monkeypatch.setattr(changes_store, "MAX_JOURNAL_BYTES", 10)
    while_applying: list[changes_store.JournalEntry] = []

    # A process killed during the change leaves what is on disk then.
    record_and_apply(
        live(),
        MutationOperation.TORRENTS_ADD,
        type("Plan", (), {"sources": ("one",)})(),
        lambda: while_applying.extend(read_journal()),
        warn=pytest.fail,
    )

    (kept,) = while_applying
    assert kept.id != older
    assert kept.state == "applying"


def test_an_oversized_change_is_recorded_without_its_torrents(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(changes_store, "MAX_ENTRY_BYTES", 500)
    configure_qbit_backend(
        client=live(*(torrent(f"{n:040d}") for n in range(20)))
    )

    runner.invoke(app, ["torrents", "pause", "--all", "--no-dry-run"])

    entry = entry_of(journal)
    assert entry.record is not None
    assert entry.record.torrents == ()
    assert entry.record.count == 20
    assert TOO_LARGE in entry.record.kept


@pytest.mark.parametrize("left", [False, True], ids=["back", "left"])
def test_an_entry_with_nothing_to_put_back_is_marked_once_applied(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    left: bool,
) -> None:
    client = live(torrent("a"))
    configure_qbit_backend(client=client)
    run(runner, "torrents", "pause", "--all", *APPLY[:1])
    # As an undo sent and never answered leaves it, or a change made since.
    if left:
        client.torrents_set_force_start(torrent_hashes=["a"], enable=True)
    else:
        client.torrents_start(torrent_hashes=["a"])

    previewed = run(runner, "undo")
    assert entry_of(journal).undone_at is None
    assert NOTHING_IN_LATEST in said(previewed)

    applied = run(runner, "undo", *APPLY[:1])

    entry = entry_of(journal)
    assert entry.undone_at is not None
    assert entry.record is not None
    assert bool(entry.record.kept) is left
    assert NOTHING_IN_LATEST not in said(applied)


def test_a_change_which_did_not_finish_is_not_marked(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    client.set_category_error = qbittorrentapi.APIConnectionError("cut")
    runner.invoke(app, ["torrents", "category", "set", "new", "--all", *APPLY])

    run(runner, "undo", *APPLY)

    assert entry_of(journal).undone_at is None


def test_an_entry_which_cannot_be_read_back_is_not_marked(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = live(torrent("a"))
    configure_qbit_backend(client=client)
    run(runner, "torrents", "pause", "--all", *APPLY[:1])

    def lost(*args: Any, **kwargs: Any) -> Any:
        raise qbittorrentapi.APIConnectionError("gone")

    monkeypatch.setattr(client, "torrents_info", lost)

    result = runner.invoke(app, ["undo", *APPLY[:1]])

    assert result.exit_code != 0, result.output
    assert entry_of(journal).undone_at is None


def test_an_entry_none_of_whose_values_is_read_back_is_not_marked(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(changes_store, "MAX_ENTRY_BYTES", 500)
    configure_qbit_backend(
        client=live(*(torrent(f"{n:040d}") for n in range(20)))
    )
    run(runner, "torrents", "pause", "--all", *APPLY[:1])
    applied = entry_of(journal)
    assert applied.state == "applied" and applied.record is not None
    assert not applied.record.torrents

    runner.invoke(app, ["undo", *APPLY[:1]])

    assert entry_of(journal).undone_at is None


THIRD_TRACKER = "https://third.example.com/announce"
MUTATORS = {
    "torrents_pause",
    "torrents_resume",
    "torrents_start",
    "torrents_set_force_start",
    "torrents_set_category",
    "torrents_add_tags",
    "torrents_remove_tags",
    "torrents_set_download_limit",
    "torrents_set_upload_limit",
    "torrents_add_trackers",
    "torrents_remove_trackers",
    "torrents_edit_tracker",
    "torrents_delete",
}


def library() -> LiveClient:
    client = live(
        torrent("a", category="old", tags="keep", dl_limit=10, up_limit=20),
        torrent("b", state="stoppedUP"),
        torrent("c", state="forcedUP", category="new"),
        trackers_by_hash={
            name: [tracker(PUBLIC_TRACKER), tracker(OTHER_TRACKER, 1)]
            for name in ("a", "b", "c")
        },
    )
    client.categories.update({name: {"name": name} for name in ("old", "new")})
    return client


def values(client: LiveClient) -> Any:
    return (
        [dict(item) for item in client.torrents],
        {
            name: sorted((e["url"], e["tier"]) for e in entries)
            for name, entries in client.trackers_by_hash.items()
        },
    )


def mutations(client: LiveClient) -> list[str]:
    return [name for name, _, _ in client.calls if name in MUTATORS]


def run(runner: CliRunner, *argv: str) -> Any:
    result = runner.invoke(app, list(argv))
    assert result.exit_code == 0, result.output
    return result


def said(result: Any) -> str:
    return " ".join((result.stdout + " " + result.stderr).split())


@pytest.mark.parametrize(
    "command",
    [
        ["torrents", "pause"],
        ["torrents", "resume"],
        ["torrents", "start"],
        ["torrents", "category", "set", "new"],
        ["torrents", "category", "clear"],
        ["torrents", "tag", "add", "seen"],
        ["torrents", "tag", "remove", "keep"],
        ["torrents", "throttle", "--down", "1MiB", "--up", "2MiB"],
        [
            "trackers",
            "add-if-present",
            "--source",
            PUBLIC_TRACKER,
            "--target",
            THIRD_TRACKER,
        ],
        ["trackers", "remove", "--tracker", PUBLIC_TRACKER],
        [
            "trackers",
            "replace",
            "--source",
            PUBLIC_TRACKER,
            "--target",
            THIRD_TRACKER,
        ],
    ],
    ids=lambda command: " ".join(command[:3]),
)
def test_undo_puts_back_every_kind_of_change(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    command: list[str],
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    before = values(client)
    everything = [] if command[0] == "trackers" else ["--all"]
    run(runner, *command, *everything, *APPLY)
    assert values(client) != before

    run(runner, "undo", *APPLY)

    assert values(client) == before
    latest, original = read_journal()
    assert latest.record is not None
    assert latest.record.action == "undo"
    assert original.undone_at is not None


def test_undo_puts_back_what_a_restore_added(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    tmp_path: Path,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    export = tmp_path / "export.json"
    run(runner, "backup", "export", "--output", str(export))
    client.torrents[0].update(category="", tags="")
    client.trackers_by_hash["a"].pop()
    before = values(client)
    run(runner, "backup", "restore", str(export), *APPLY)
    assert values(client) != before

    run(runner, "undo", *APPLY)

    assert values(client) == before


def test_the_preview_changes_nothing_and_names_what_stays(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    run(runner, "torrents", "category", "set", "new", "--all", *APPLY)
    client.torrents[0]["category"] = ""
    del client.torrents[1]
    before, done = values(client), mutations(client)

    result = run(runner, "undo")

    assert values(client) == before
    assert mutations(client) == done
    text = said(result)
    assert "name-a" in text and "category changed since" in text
    assert "name-b" in text and "no longer there" in text
    assert "Automatic Torrent Management" not in text
    assert len(read_journal()) == 1

    run(runner, "undo", *APPLY)

    assert client.torrents[0]["category"] == ""


def test_the_preview_as_json_carries_what_stays(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    run(runner, "torrents", "pause", "--all", *APPLY)
    client.torrents[0]["state"] = "forcedUP"

    result = run(runner, "undo", "--format", "json")

    payload = json.loads(result.stdout)
    assert payload["status"] == "preview"
    assert payload["dry_run"] is True
    assert [item["name"] for item in payload["left"]] == ["name-a"]
    assert [item["hash"] for item in payload["restores"]] == ["c"]
    assert payload["restores"][0]["changes"] == ["run: stopped -> forced"]


def test_a_category_restore_warns_that_files_may_move(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    configure_qbit_backend(client=library())
    run(runner, "torrents", "category", "clear", "--all", *APPLY)

    result = run(runner, "undo")

    assert "Automatic Torrent Management" in said(result)


def test_an_unrecorded_tracker_is_said_before_undoing(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = live(
        torrent("a"),
        trackers_by_hash={"a": [tracker(OLD_KEYED), tracker(PUBLIC_TRACKER)]},
    )
    configure_qbit_backend(client=client)
    run(runner, "trackers", "remove", "--tracker", OLD_KEYED, *APPLY)

    result = runner.invoke(app, ["undo"])

    assert "undo will not restore that change" in said(result)
    assert "UNMISTAKABLE" not in said(result)


def test_an_undo_is_applied_once(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    run(runner, "torrents", "pause", "--all", *APPLY)
    (entry,) = read_journal()
    run(runner, "undo", *APPLY)
    run(runner, "torrents", "pause", "--all", *APPLY)
    run(runner, "undo", *APPLY)
    done = mutations(client)

    named = run(runner, "undo", entry.id, *APPLY)
    bare = runner.invoke(app, ["undo", *APPLY])

    assert "already undone" in said(named)
    assert bare.exit_code == 2, bare.output
    assert mutations(client) == done


def test_the_latest_change_is_the_one_undone(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    run(runner, "torrents", "tag", "add", "first", "--all", *APPLY)
    run(runner, "torrents", "tag", "add", "second", "--all", *APPLY)

    run(runner, "undo", *APPLY)

    assert client.torrents[1]["tags"] == "first"
    run(runner, "undo", *APPLY)
    assert client.torrents[1]["tags"] == ""


def test_an_undo_without_confirmation_is_refused(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    run(runner, "torrents", "pause", "--all", *APPLY)
    done = mutations(client)

    result = runner.invoke(app, ["undo", "--no-dry-run"])

    assert result.exit_code == 1, result.output
    assert "--yes" in said(result)
    assert mutations(client) == done
    assert len(read_journal()) == 1


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("delete", "A deletion can't be undone."),
        ("passkey", "A passkey rotation can't be undone."),
        ("add", "Adding torrents can't be undone."),
        ("instance", "applied to another instance"),
        ("unreadable", "cannot be read"),
    ],
)
def test_what_cannot_be_undone_is_refused_and_nothing_older_is_undone(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    change: str,
    reason: str,
) -> None:
    client = library()
    client.trackers_by_hash["a"].append(tracker(OLD_KEYED))
    configure_qbit_backend(client=client)
    run(runner, "torrents", "tag", "add", "older", "--all", *APPLY)
    if change == "delete":
        run(runner, "torrents", "delete", "--all", *APPLY)
    elif change == "passkey":
        result = runner.invoke(
            app,
            ["trackers", "replace-passkey", "--passkey-stdin", *APPLY],
            input="UNMISTAKABLE-OLD-KEY\nUNMISTAKABLE-NEW-KEY\n",
        )
        assert result.exit_code == 0, result.output
    elif change == "add":
        magnet = f"magnet:?xt=urn:btih:{'d' * 40}"
        run(runner, "torrents", "add", magnet, *APPLY)
    elif change == "instance":
        client.host = "http://elsewhere.example:8080"  # type: ignore[attr-defined]
        run(runner, "torrents", "tag", "add", "there", "--all", *APPLY)
        client.host = HOST  # type: ignore[attr-defined]
    else:
        (journal / f"{10**18 * 9:019d}-{'f' * 8}.json").write_text("{")
    done = mutations(client)
    newest = read_journal()[0].id

    bare = runner.invoke(app, ["undo", *APPLY])
    named = runner.invoke(app, ["undo", newest, *APPLY])
    listed = run(runner, "undo", "--list", "--format", "json")

    if change == "instance":
        # The latest change of this instance is the one undone.
        assert bare.exit_code == 0, bare.output
    else:
        assert bare.exit_code == 1, bare.output
        assert reason in said(bare)
        assert mutations(client) == done
    assert named.exit_code == 1, named.output
    assert reason in said(named)
    notes = {e["id"]: e["note"] for e in json.loads(listed.stdout)["changes"]}
    assert reason in notes[newest]
    run(runner, "undo", "--list")


@pytest.mark.parametrize("argv", [["undo"], ["undo", "0" * 8]])
def test_there_may_be_nothing_to_undo(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    argv: list[str],
) -> None:
    client = library()
    configure_qbit_backend(client=client)

    result = runner.invoke(app, argv)

    assert result.exit_code == 2, result.output
    assert mutations(client) == []


@pytest.mark.parametrize(
    "extra", [["0" * 8], ["--no-dry-run"]], ids=["id", "apply"]
)
def test_the_list_takes_nothing_else(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    extra: list[str],
) -> None:
    configure_qbit_backend(client=library())

    result = runner.invoke(app, ["undo", "--list", *extra])

    assert result.exit_code == 1, result.output


def test_the_list_says_what_was_undone(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    configure_qbit_backend(client=library())
    assert "No change recorded" in said(run(runner, "undo", "--list"))
    run(runner, "torrents", "pause", "--all", *APPLY)
    run(runner, "undo", *APPLY)

    result = run(runner, "undo", "--list", "--format", "json")

    latest, original = json.loads(result.stdout)["changes"]
    assert (latest["action"], latest["note"]) == (
        "undo",
        "An undo can't be undone.",
    )
    assert original["action"] == "torrents_pause"
    assert original["torrents"] == 2
    assert original["note"] == "Undone since."
    table = said(run(runner, "undo", "--list"))
    assert "Undone since." in table
    assert "torrents pause" in table


def test_the_list_cuts_no_time_nor_id_in_80_columns(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    monkeypatch: pytest.MonkeyPatch,
    journal: Path,
) -> None:
    configure_qbit_backend(client=library())
    run(runner, "torrents", "category", "set", "new", "--all", *APPLY)
    run(runner, "torrents", "delete", "--hash", "a", *APPLY)
    changes = json.loads(
        run(runner, "undo", "--list", "--format", "json").stdout
    )["changes"]
    monkeypatch.setattr(rendering.console, "width", 80)

    table = run(runner, "undo", "--list").stdout

    for change in changes:
        assert change["id"] in table, table
        assert change["at"] in table, table
    assert "torrents category set" in table, table


def test_an_undo_that_fails_halfway_can_be_run_again(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    before = values(client)
    run(runner, "torrents", "throttle", "--down", "1MiB", "--all", *APPLY)
    run(
        runner,
        "torrents",
        "throttle",
        "--down",
        "2MiB",
        "--up",
        "2MiB",
        "--all",
        *APPLY,
    )
    client.set_limit_error = RuntimeError("http://user:UNMISTAKABLE-PASS@qbit/")

    failed = runner.invoke(app, ["undo", *APPLY])

    assert failed.exit_code == 1, failed.output
    assert "UNMISTAKABLE" not in said(failed)
    assert all(e.undone_at is None for e in read_journal())

    client.set_limit_error = None
    run(runner, "undo", *APPLY)
    run(runner, "undo", *APPLY)

    assert values(client) == before


@pytest.mark.parametrize("extra", [[], ["--format", "json"], APPLY])
def test_a_deletion_is_announced_as_final(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    extra: list[str],
) -> None:
    configure_qbit_backend(client=library())

    result = run(runner, "torrents", "delete", "--all", *extra)

    assert "A deletion can't be undone." in " ".join(result.stderr.split())
    if "json" in extra:
        assert json.loads(result.stdout)["dry_run"] is True


@pytest.mark.parametrize("extra", [[], APPLY])
def test_another_change_is_not_announced_as_final(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    extra: list[str],
) -> None:
    configure_qbit_backend(client=library())

    result = run(runner, "torrents", "pause", "--all", *extra)

    assert "undone" not in said(result)


REPLACE_TARGETS = [
    "https://third.example.com/announce?passkey=UNMISTAKABLE-KEY",
    "https://third.example.com/announce/UNMISTAKABLEPASSKEY0002",
    "https://third.example.com/tracker/announce",
]


@pytest.mark.parametrize(
    "target", REPLACE_TARGETS, ids=["query", "path", "odd"]
)
def test_a_replacement_that_cannot_be_recorded_is_said_and_left_alone(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    target: str,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    replace = [
        "trackers",
        "replace",
        "--source",
        PUBLIC_TRACKER,
        "--target",
        target,
    ]

    preview = run(runner, *replace)
    applied = run(runner, *replace, *APPLY)
    after, done = values(client), mutations(client)
    undone = runner.invoke(app, ["undo", *APPLY])

    record = entry_of(journal).record
    assert record is not None
    (note,) = record.kept
    for result in (preview, applied, undone):
        assert note in said(result)
        assert "UNMISTAKABLE" not in said(result)
    assert values(client) == after
    assert mutations(client) == done


def many(count: int, name: str) -> list[dict[str, Any]]:
    return [torrent(f"{n:040d}", name=f"{name}-{n}") for n in range(count)]


def test_a_change_of_ten_thousand_torrents_is_recorded_and_undone(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = live(*many(10_000, "é" * 120))
    configure_qbit_backend(client=client)

    applied = run(runner, "torrents", "pause", "--all", "--no-dry-run")
    entry = entry_of(journal)
    run(runner, "undo", *APPLY)

    assert TOO_LARGE not in said(applied)
    assert entry.record is not None
    assert len(entry.record.torrents) == 10_000
    assert entry.path.stat().st_size <= changes_store.MAX_ENTRY_BYTES
    assert set(states(client)) == {"uploading"}


def test_names_go_before_torrents_and_come_back_from_the_library(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(changes_store, "MAX_ENTRY_BYTES", 5_000)
    client = live(*many(20, "long" * 100))
    configure_qbit_backend(client=client)
    names = [t["name"] for t in client.torrents]

    applied = run(runner, "torrents", "pause", "--all", "--no-dry-run")
    record = entry_of(journal).record
    assert record is not None
    stored = [t.name for t in record.torrents]
    undone = run(runner, "undo", "--format", "json", *APPLY)

    assert TOO_LARGE not in said(applied)
    assert stored == [""] * 20
    payload = json.loads(undone.stdout)
    assert sorted(item["name"] for item in payload["restores"]) == sorted(names)
    assert set(states(client)) == {"uploading"}


def test_a_change_too_large_to_record_is_said_before_the_question(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(changes_store, "MAX_ENTRY_BYTES", 500)
    torrents = many(20, "n")
    configure_qbit_backend(
        client=live(
            *torrents,
            trackers_by_hash={
                item["hash"]: [tracker(PUBLIC_TRACKER), tracker(OTHER_TRACKER)]
                for item in torrents
            },
        )
    )
    make_interactive(monkeypatch)
    events: list[str] = []

    def asked(_message: str) -> bool:
        events.append("question")
        return True

    monkeypatch.setattr("qbit_ops.cli.rendering.confirm", asked)
    monkeypatch.setattr("qbit_ops.cli.rendering.print_warning", events.append)

    run(
        runner,
        "trackers",
        "remove",
        "--tracker",
        PUBLIC_TRACKER,
        "--no-dry-run",
    )

    assert events == [MAY_BE_TOO_LARGE, "question", TOO_LARGE]
    listed = run(runner, "undo", "--list", "--format", "json")
    (change,) = json.loads(listed.stdout)["changes"]
    assert TOO_LARGE in change["note"]


@pytest.mark.parametrize("extra", [[], APPLY])
def test_a_change_too_large_to_record_is_said_without_a_question(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    monkeypatch: pytest.MonkeyPatch,
    extra: list[str],
) -> None:
    monkeypatch.setattr(changes_store, "MAX_ENTRY_BYTES", 500)
    configure_qbit_backend(client=live(*many(20, "n")))

    result = run(runner, "torrents", "pause", "--all", *extra)

    # Before applying, the size is an estimate: only the write is sure.
    warned = " ".join(result.stderr.split())
    assert MAY_BE_TOO_LARGE in warned
    assert (TOO_LARGE in warned) is bool(extra)


def meanwhile(monkeypatch: pytest.MonkeyPatch, act: Any) -> None:
    """Run `act` while the confirmation question is on screen."""
    make_interactive(monkeypatch)

    def asked(_message: str) -> bool:
        act()
        return True

    monkeypatch.setattr("qbit_ops.cli.rendering.confirm", asked)


def set_field(field: str, value: Any) -> Any:
    return lambda client: client.torrents[0].update({field: value})


@pytest.mark.parametrize(
    ("command", "change"),
    [
        (
            ["torrents", "category", "set", "new", "--all"],
            set_field("category", "old"),
        ),
        (["torrents", "tag", "add", "seen", "--all"], set_field("tags", "")),
        (["torrents", "pause", "--all"], set_field("state", "forcedUP")),
        (
            ["torrents", "throttle", "--down", "1MiB", "--all"],
            set_field("dl_limit", 5),
        ),
        (
            ["trackers", "remove", "--tracker", PUBLIC_TRACKER],
            lambda client: client.trackers_by_hash["a"].append(
                tracker(PUBLIC_TRACKER)
            ),
        ),
        (["torrents", "pause", "--all"], lambda client: client.torrents.pop(0)),
    ],
    ids=["category", "tag", "pause", "limit", "tracker", "gone"],
)
def test_an_undo_is_refused_when_a_value_changed_during_the_question(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
    change: Any,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    run(runner, *command, *APPLY)
    seen: dict[str, Any] = {}

    def act() -> None:
        change(client)
        seen["values"], seen["done"] = values(client), mutations(client)

    meanwhile(monkeypatch, act)

    result = runner.invoke(app, ["undo", "--no-dry-run"])

    assert result.exit_code == 1, result.output
    assert CHANGED_SINCE_PREVIEW in said(result)
    assert values(client) == seen["values"]
    assert mutations(client) == seen["done"]
    (entry,) = read_journal()
    assert entry.undone_at is None


def test_an_undo_is_refused_when_another_undo_ran_during_the_question(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    run(runner, "torrents", "tag", "add", "seen", "--all", *APPLY)
    done = mutations(client)
    meanwhile(
        monkeypatch,
        lambda: changes_store.mark_undone(read_journal()[0], pytest.fail),
    )

    result = runner.invoke(app, ["undo", "--no-dry-run"])

    assert result.exit_code == 1, result.output
    assert CHANGED_SINCE_PREVIEW in said(result)
    assert mutations(client) == done
    assert len(read_journal()) == 1


def test_the_preview_names_the_tracker_and_ends_with_its_command(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    configure_qbit_backend(client=library())
    run(runner, "trackers", "remove", "--tracker", PUBLIC_TRACKER, *APPLY)
    (entry,) = read_journal()

    preview = run(runner, "undo", "--verbose")
    payload = json.loads(run(runner, "undo", "--format", "json").stdout)

    assert "tracker.example.org" in preview.stdout
    assert preview.stdout.rstrip().endswith(
        f"qbit-ops undo {entry.id} --no-dry-run"
    )
    assert all(
        PUBLIC_TRACKER in " ".join(item["changes"])
        for item in payload["restores"]
    )
    applied = run(runner, "undo", *APPLY)
    assert f"qbit-ops undo {entry.id}" not in applied.stdout


BOX_HOST = "http://box.invalid:2"


@pytest.fixture
def two_instances(monkeypatch: pytest.MonkeyPatch) -> dict[str, LiveClient]:
    """The default instance and `box`, each with its own library by host."""
    monkeypatch.setenv("QBIT_INSTANCES", "default,box")
    monkeypatch.setenv("QBIT_BOX_HOST", BOX_HOST)
    monkeypatch.setenv("QBIT_BOX_USER", "isolated-user")
    monkeypatch.setenv("QBIT_BOX_PASSWORD", "isolated-password")
    clients: dict[str, LiveClient] = {}

    def connect(config: Any) -> LiveClient:
        client = clients.setdefault(config.host, library())
        client.host = config.host  # type: ignore[attr-defined]
        return client

    monkeypatch.setattr("qbit_ops.app_services._create_qbit_client", connect)
    return clients


def test_the_printed_apply_command_reads_the_previewed_instance(
    runner: CliRunner,
    two_instances: dict[str, LiveClient],
    monkeypatch: pytest.MonkeyPatch,
    journal: Path,
) -> None:
    tag = ["torrents", "tag", "add", "seen", "--all", "--instance", "box"]
    run(runner, *tag, *APPLY)
    preview = run(runner, "undo", "--instance", "box")
    (command,) = [
        line.removeprefix("Apply with: ")
        for line in preview.stdout.splitlines()
        if line.startswith("Apply with: ")
    ]
    program, *argv = shlex.split(command)
    make_interactive(monkeypatch)
    monkeypatch.setattr("qbit_ops.cli.rendering.confirm", lambda _message: True)

    run(runner, *argv)

    assert program == "qbit-ops"
    assert values(two_instances[BOX_HOST]) == values(library())


@pytest.mark.parametrize("pointed_from", ["unknown ID", "refused", "nothing"])
def test_the_printed_list_command_reads_the_same_instance(
    runner: CliRunner,
    two_instances: dict[str, LiveClient],
    journal: Path,
    pointed_from: str,
) -> None:
    box = ["--instance", "box"]
    run(runner, "torrents", "tag", "add", "seen", "--all", *box, *APPLY)
    asked = ["undo", *box]
    if pointed_from == "unknown ID":
        asked = ["undo", "nosuchid", *box]
    elif pointed_from == "refused":
        run(runner, "torrents", "delete", "--all", *box, *APPLY)
    else:
        client = two_instances[BOX_HOST]
        client.torrents_remove_tags(["a", "b", "c"], ["seen"])

    (command,) = re.findall(
        r"`qbit-ops (undo --list[^`]*)`", said(runner.invoke(app, asked))
    )
    followed = run(runner, *shlex.split(command))

    assert followed.stdout == run(runner, "undo", "--list", *box).stdout


def answered(error: type[requests.HTTPError], status: int) -> Exception:
    response = requests.Response()
    response.status_code = status
    return error("answered", response=response)


@pytest.mark.parametrize(
    ("error", "kept"),
    [
        (qbittorrentapi.APIConnectionError("cut"), True),
        (requests.exceptions.ReadTimeout("slow"), True),
        (answered(qbittorrentapi.InternalServerError500Error, 504), True),
        (KeyboardInterrupt(), True),
        (answered(qbittorrentapi.Conflict409Error, 409), False),
        (answered(qbittorrentapi.InternalServerError500Error, 500), False),
        (qbittorrentapi.LoginFailed("refused"), False),
    ],
    ids=["cut", "timeout", "gateway", "interrupt", "409", "500", "login"],
)
def test_a_call_with_no_answer_stays_in_the_journal(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    error: BaseException,
    kept: bool,
) -> None:
    class Silent(LiveClient):
        def torrents_pause(self, torrent_hashes: Any) -> None:
            raise error

    client = Silent([torrent("a")])
    client.host = HOST  # type: ignore[attr-defined]
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["torrents", "pause", "--all", "--no-dry-run"])

    assert result.exit_code != 0
    if kept:
        entry = entry_of(journal)
        assert entry.state == "unconfirmed"
        assert entry.record is not None
        assert [t.hash for t in entry.record.torrents] == ["a"]
    else:
        assert read_journal() == []


def test_a_restore_that_shows_nothing_altered_stays_in_the_journal(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    tmp_path: Path,
) -> None:
    client = live(torrent("a", tags="kept"))
    configure_qbit_backend(client=client)
    export = tmp_path / "export.json"
    run(runner, "backup", "export", "--output", str(export))
    client.torrents[0].update(tags="")
    client.add_tags_error = qbittorrentapi.APIConnectionError("cut")

    runner.invoke(app, ["backup", "restore", str(export), *APPLY])

    assert entry_of(journal).state == "unconfirmed"


def test_a_refused_restore_that_altered_nothing_leaves_no_entry(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    tmp_path: Path,
) -> None:
    client = live(torrent("a", tags="kept"))
    configure_qbit_backend(client=client)
    export = tmp_path / "export.json"
    run(runner, "backup", "export", "--output", str(export))
    client.torrents[0].update(tags="")
    client.add_tags_error = answered(qbittorrentapi.Conflict409Error, 409)

    restored = runner.invoke(app, ["backup", "restore", str(export), *APPLY])

    assert restored.exit_code != 0
    assert read_journal() == []


def test_a_refused_deletion_leaves_no_entry(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    refused = answered(qbittorrentapi.Conflict409Error, 409)
    configure_qbit_backend(
        client=live(torrent("a"), torrents_delete_error=refused)
    )

    result = runner.invoke(app, ["torrents", "delete", "--all", *APPLY])

    assert result.exit_code != 0
    assert read_journal() == []


@pytest.mark.parametrize("left", ["category", "tracker", "rule", "set"])
def test_a_refused_change_that_left_something_stays_the_latest(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    tmp_path: Path,
    left: str,
) -> None:
    """What stays is in the note alone: no recorded value was altered."""
    client = live(
        torrent("a", category="films"),
        categories={"films": {"name": "films"}},
        rss_rules={"new-films": {"enabled": False}},
        trackers_by_hash={"a": [tracker(PUBLIC_TRACKER), tracker(OLD_KEYED)]},
    )
    configure_qbit_backend(client=client)
    export = tmp_path / "export.json"
    run(runner, "backup", "export", "--output", str(export))
    client.torrents[0]["category"] = ""
    command = ["backup", "restore", str(export)]
    match left:
        case "category":
            client.categories.clear()
        case "tracker":
            client.trackers_by_hash["a"].pop()
        case "rule":
            client.rules.clear()
        case "set":
            command = ["torrents", "category", "set", "new", "--create"]
            command.append("--all")
    run(runner, "torrents", "tag", "add", "seen", "--all", *APPLY)
    client.set_category_error = answered(qbittorrentapi.Conflict409Error, 409)

    refused = runner.invoke(app, [*command, *APPLY])

    assert refused.exit_code != 0
    # The witness: the refused change did leave something behind.
    assert client.categories.keys() >= {"films"}
    assert client.rules.keys() == {"new-films"}
    assert len(client.trackers_by_hash["a"]) == 2
    assert ("new" in client.categories) is (left == "set")
    done, altered = mutations(client), values(client)

    undone = run(runner, "undo", *APPLY)

    assert mutations(client) == done
    assert values(client) == altered
    latest, tagged = read_journal()
    assert latest.record is not None
    assert tagged.undone_at is None
    (note,) = latest.record.kept
    text = " ".join(undone.stderr.split())
    for warned in (NOT_FINISHED, note, NOTHING_IN_LATEST):
        assert warned in text
    listed = run(runner, "undo", "--list", "--format", "json")
    assert note in json.loads(listed.stdout)["changes"][0]["note"]
    assert "UNMISTAKABLE" not in whole_journal(journal)


class CutOnOne(LiveClient):
    """Leave one call for the torrent `b` without an answer."""

    cut = ""

    def _lose(self, call: str, torrent_hash: Any) -> None:
        if call == self.cut and torrent_hash == "b":
            raise qbittorrentapi.APIConnectionError("cut")

    def torrents_set_category(self, torrent_hashes: Any, category: str) -> None:
        self._lose("set_category", torrent_hashes)
        super().torrents_set_category(torrent_hashes, category)

    def torrents_add_tags(self, torrent_hashes: Any, tags: Any) -> None:
        self._lose("add_tags", torrent_hashes)
        super().torrents_add_tags(torrent_hashes, tags)

    def torrents_add_trackers(self, torrent_hash: str, urls: Any) -> None:
        self._lose("add_trackers", torrent_hash)
        super().torrents_add_trackers(torrent_hash, urls)


@pytest.mark.parametrize("call", ["set_category", "add_tags", "add_trackers"])
def test_a_restore_with_a_call_left_unanswered_keeps_every_value(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    tmp_path: Path,
    call: str,
) -> None:
    client = CutOnOne(
        [
            torrent("a", category="films", tags="seen"),
            torrent("b", category="tv", tags="seen"),
        ],
        trackers_by_hash={
            name: [tracker(PUBLIC_TRACKER), tracker(OTHER_TRACKER, 1)]
            for name in ("a", "b")
        },
    )
    client.host = HOST  # type: ignore[attr-defined]
    client.categories.update({name: {"name": name} for name in ("films", "tv")})
    configure_qbit_backend(client=client)
    export = tmp_path / "export.json"
    run(runner, "backup", "export", "--output", str(export))
    for item in client.torrents:
        item.update(category="", tags="")
    for entries in client.trackers_by_hash.values():
        del entries[1]
    lost = values(client)

    client.cut = call
    restored = runner.invoke(app, ["backup", "restore", str(export), *APPLY])
    assert restored.exit_code != 0
    assert entry_of(journal).state == "unconfirmed"

    # qBittorrent carries the unanswered call out after all.
    client.cut = ""
    if call == "set_category":
        client.torrents_set_category("b", "tv")
    elif call == "add_tags":
        client.torrents_add_tags("b", ["seen"])
    else:
        client.torrents_add_trackers("b", [OTHER_TRACKER])
    run(runner, "undo", *APPLY)

    assert values(client) == lost


def test_the_list_says_what_undo_cannot_restore(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = live(
        torrent("a"),
        trackers_by_hash={"a": [tracker(OLD_KEYED), tracker(PUBLIC_TRACKER)]},
    )
    configure_qbit_backend(client=client)
    run(runner, "trackers", "remove", "--tracker", OLD_KEYED, *APPLY)

    listed = run(runner, "undo", "--list", "--format", "json")

    record = entry_of(journal).record
    assert record is not None
    (change,) = json.loads(listed.stdout)["changes"]
    assert record.kept[0] in change["note"]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("delete", "A deletion can't be undone."),
        ("undo", "An undo can't be undone."),
    ],
)
def test_the_list_says_a_final_change_did_not_finish(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    change: str,
    reason: str,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    run(runner, "torrents", "tag", "add", "seen", "--all", *APPLY)
    if change == "delete":
        client.torrents_delete_error = qbittorrentapi.APIConnectionError("cut")
        runner.invoke(app, ["torrents", "delete", "--all", *APPLY])
    else:
        run(runner, "undo", *APPLY)
        # As a killed process leaves it: the state written before applying.
        newest = read_journal()[0].path
        written = json.loads(newest.read_text(encoding="utf-8"))
        newest.write_text(json.dumps(written | {"state": "applying"}))

    listed = run(runner, "undo", "--list", "--format", "json")

    note = json.loads(listed.stdout)["changes"][0]["note"]
    assert note == f"Did not finish. {reason}"


def test_the_list_says_when_part_of_a_change_stayed(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    run(runner, "torrents", "tag", "add", "seen", "--all", *APPLY)
    client.torrents[0]["tags"] = ""
    del client.torrents[1]
    run(runner, "undo", *APPLY)

    listed = run(runner, "undo", "--list", "--format", "json")

    notes = [item["note"] for item in json.loads(listed.stdout)["changes"]]
    assert notes[1] == PARTLY_UNDONE


def test_a_journal_that_cannot_be_trimmed_keeps_the_change(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refused(**_kwargs: Any) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(changes_store, "_prune", refused)
    configure_qbit_backend(client=live(torrent("a")))

    result = run(runner, "torrents", "pause", "--all", "--no-dry-run")

    assert NOT_RECORDED not in " ".join(result.stderr.split())
    assert entry_of(journal).state == "applied"


def test_the_undo_of_a_created_category_says_it_stays(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    run(
        runner,
        "torrents",
        "category",
        "set",
        "brand-new",
        "--create",
        "--all",
        *APPLY,
    )

    result = run(runner, "undo")

    record = entry_of(journal).record
    assert record is not None
    (note,) = record.kept
    assert note in said(result)


def test_the_instance_key_keeps_no_address() -> None:
    client = live()

    keys = instance_keys(client)

    assert {len(key) for key in keys} == {16}
    assert "example" not in "".join(keys)
    client.host = HOST.replace("qbit.example", "other.example")  # type: ignore[attr-defined]
    assert not {*instance_keys(client)} & {*keys}
    client.host = HOST.replace("admin", "other")  # type: ignore[attr-defined]
    assert not {*instance_keys(client)} & {*keys}
    client.host = HOST.replace("UNMISTAKABLE-HOSTPASS", "changed")  # type: ignore[attr-defined]
    assert instance_keys(client) == keys


@pytest.mark.parametrize(
    "host",
    [
        "http://admin:pw@qbit.example:8080/",
        "admin:pw@qbit.example:8080",
        "//admin:pw@qbit.example:8080",
    ],
)
def test_the_instance_key_reads_the_user_however_it_is_written(
    host: str,
) -> None:
    keys = address_keys(host)

    assert not {*keys} & {*address_keys(host.replace("admin", "other"))}
    assert not {*keys} & {*address_keys(host.replace("admin:pw@", ""))}
    assert keys == address_keys(host.replace("pw", "changed"))


def test_the_instance_key_reads_an_encoded_user_as_the_user() -> None:
    written = "http://me@example.org:pw@qbit.example"
    encoded = "http://me%40example.org:pw@qbit.example"

    assert address_keys(written) == address_keys(encoded) != ("",)


def test_an_undecodable_user_still_has_an_instance_key() -> None:
    assert "" not in address_keys("http://us\udce9r:pw@qbit.example")


def test_an_address_that_does_not_read_has_no_instance_key() -> None:
    assert address_keys("http://admin:p%40w@[qbit") == ("",)
    assert address_keys("adm\u2100n:pw@qbit.example") == ("",)


class Unanswering(LiveClient):
    """Raise `failure` on a pause. A refused login refuses the reads too."""

    failure: Exception | None = None
    locked_out = False

    def torrents_pause(self, torrent_hashes: Any) -> None:
        if self.failure is None:
            super().torrents_pause(torrent_hashes)
            return
        self.locked_out = isinstance(self.failure, QbitAuthenticationError)
        raise self.failure

    def torrents_info(
        self,
        torrent_hashes: list[str] | None = None,
        include_trackers: bool | None = None,
    ) -> list[dict[str, Any]]:
        if self.locked_out and self.failure is not None:
            raise self.failure
        return super().torrents_info(torrent_hashes, include_trackers)


def refused_login(error: type[QbitAuthenticationError]) -> Exception:
    refusal = error("refused")
    vars(refusal)["refused_login"] = True
    return refusal


FAILURES: dict[str, Exception | None] = {
    "cut": qbittorrentapi.APIConnectionError("cut"),
    "refused": refused_login(QbitAuthenticationError),
    "banned": refused_login(QbitBannedError),
    "restore": None,
    "killed": None,
}


@pytest.mark.parametrize("kind", list(FAILURES))
@pytest.mark.parametrize(
    "extra",
    [["--no-dry-run"], APPLY, [*APPLY, "--format", "json"]],
    ids=["asked", "yes", "json"],
)
def test_undo_says_a_change_may_not_have_been_made(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kind: str,
    extra: list[str],
) -> None:
    client = Unanswering([torrent("a", tags="kept")])
    client.host = HOST  # type: ignore[attr-defined]
    configure_qbit_backend(client=client)
    export = tmp_path / "export.json"
    if kind == "restore":
        run(runner, "backup", "export", "--output", str(export))
        client.torrents[0]["tags"] = ""
        client.add_tags_error = qbittorrentapi.APIConnectionError("cut")
        runner.invoke(app, ["backup", "restore", str(export), *APPLY])
        client.add_tags_error = None
        client.torrents[0]["tags"] = "kept"
    else:
        client.failure = FAILURES[kind]
        runner.invoke(app, ["torrents", "pause", "--all", "--no-dry-run"])
        if kind == "killed":
            entry = entry_of(journal)
            changes_store._write(replace(entry, state="applying"))
        client.failure, client.locked_out = None, False
        # Set by hand: the change itself never reached qBittorrent.
        client.torrents[0]["state"] = "stoppedUP"
    assert entry_of(journal).state != "applied"

    previewed = run(runner, "undo")
    document = run(runner, "undo", "--format", "json")

    for result in (previewed, document):
        assert NOT_FINISHED in " ".join(result.stderr.split())
    assert json.loads(document.stdout)["unfinished"] is True

    events: list[str] = []

    def asked(_message: str) -> bool:
        events.append("question")
        return True

    if extra == ["--no-dry-run"]:
        make_interactive(monkeypatch)
        monkeypatch.setattr("qbit_ops.cli.rendering.confirm", asked)
        monkeypatch.setattr(
            "qbit_ops.cli.rendering.print_warning", events.append
        )

    applied = run(runner, "undo", *extra)

    if extra == ["--no-dry-run"]:
        assert events == [NOT_FINISHED, "question"]
    else:
        assert NOT_FINISHED in " ".join(applied.stderr.split())
    if "json" in extra:
        assert json.loads(applied.stdout)["unfinished"] is True


@pytest.mark.parametrize("extra", [[], APPLY, ["--format", "json"]])
def test_undo_blocked_by_an_empty_change_points_to_the_list(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    extra: list[str],
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    run(runner, "torrents", "pause", "--all", *APPLY)
    client.set_category_error = qbittorrentapi.APIConnectionError("cut")
    runner.invoke(app, ["torrents", "category", "set", "new", "--all", *APPLY])
    client.set_category_error = None
    cut, paused = read_journal()

    blocked = run(runner, "undo", *extra)
    named = run(runner, "undo", cut.id, *extra)
    useful = run(runner, "undo", paused.id, *extra)

    assert NOTHING_IN_LATEST in " ".join(blocked.stderr.split())
    if "json" in extra:
        assert json.loads(blocked.stdout)["restores"] == []
    for result in (named, useful):
        assert NOTHING_IN_LATEST not in " ".join(result.stderr.split())


def test_undo_blocked_by_an_unrecorded_change_points_to_the_list(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    client = library()
    configure_qbit_backend(client=client)
    run(
        runner,
        "trackers",
        "replace",
        "--source",
        PUBLIC_TRACKER,
        "--target",
        REPLACE_TARGETS[0],
        *APPLY,
    )

    blocked = runner.invoke(app, ["undo"])

    assert blocked.exit_code == 2
    assert NOTHING_IN_LATEST in " ".join(blocked.stderr.split())


@pytest.mark.parametrize("state", ["applied", "partial"])
def test_undo_says_nothing_more_of_a_change_that_finished(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    state: str,
) -> None:
    configure_qbit_backend(client=live(torrent("a")))
    run(runner, "torrents", "pause", "--all", "--no-dry-run")
    changes_store._write(replace(entry_of(journal), state=state))

    previewed = run(runner, "undo")
    applied = run(runner, "undo", *APPLY, "--format", "json")

    for result in (previewed, applied):
        assert NOT_FINISHED not in " ".join(result.stderr.split())
    assert json.loads(applied.stdout)["unfinished"] is False

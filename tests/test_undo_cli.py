"""The change journal, and `qbit-ops undo`, through the CLI."""

import json
import threading
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.shared.execution import MutationOperation
from qbit_ops import changes_store
from qbit_ops.changes_store import (
    NOT_RECORDED,
    NOT_UPDATED,
    TOO_LARGE,
    instance_key,
    read_journal,
    record_and_apply,
)
from qbit_ops.cli.app import app
from tests.conftest import ConfigureQbitBackend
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
    assert entry.instance == instance_key(client)
    assert entry.record is not None
    assert entry.record.action == "torrents_pause"
    assert [t.hash for t in entry.record.torrents] == ["a"]
    assert journal.stat().st_mode & 0o777 == 0o700
    assert entry.path.stat().st_mode & 0o777 == 0o600
    assert [path.name for path in journal.iterdir()] == [entry.path.name]


def test_a_preview_writes_nothing(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
) -> None:
    configure_qbit_backend(client=live(torrent("a")))

    result = runner.invoke(app, ["torrents", "pause", "--all"])

    assert result.exit_code == 0, result.output
    assert not journal.exists()


@pytest.mark.parametrize("error", [RuntimeError, KeyboardInterrupt])
def test_a_change_cut_short_keeps_only_what_it_altered(
    runner: CliRunner,
    configure_qbit_backend: ConfigureQbitBackend,
    journal: Path,
    error: type[BaseException],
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
    assert entry.state == "partial"
    assert entry.record is not None
    assert [t.hash for t in entry.record.torrents] == ["a"]
    assert entry.record.count == 1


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


def test_the_instance_key_keeps_no_address() -> None:
    client = live()

    key = instance_key(client)

    assert len(key) == 16
    assert "example" not in key
    client.host = HOST.replace("qbit.example", "other.example")  # type: ignore[attr-defined]
    assert instance_key(client) != key
    client.host = HOST.replace("UNMISTAKABLE-HOSTPASS", "changed")  # type: ignore[attr-defined]
    assert instance_key(client) == key

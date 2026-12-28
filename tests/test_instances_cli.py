"""Several instances in one command, against one fake server each."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.config import QbitConfig
from qbit_core.features.history import library_reading
from qbit_ops import app_services
from qbit_ops.changes_store import read_journal
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode, StatusExitCode
from qbit_ops.config import _forget_project_env_history
from qbit_ops.history_store import HistoryRecorder, history_path
from tests.support import FakeQbitClient, make_interactive, make_torrent
from tests.test_torrents_add_cli import _torrent

_MAIN_PASS = "UNMISTAKABLE-MAIN-PASS"
_BOX_PASS = "UNMISTAKABLE-BOX-PASS"
_TWO = (
    'QBIT_INSTANCES="main,box"\n'
    "QBIT_MAIN_HOST=http://main:1\nQBIT_MAIN_USER=main-user\n"
    f"QBIT_MAIN_PASSWORD={_MAIN_PASS}\n"
    "QBIT_BOX_HOST=http://box:2\nQBIT_BOX_USER=box-user\n"
    f"QBIT_BOX_PASSWORD={_BOX_PASS}\n"
)
# The same hash on both: two torrents.
_SHARED = "a" * 40


@pytest.fixture
def user_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[Path]:
    for name in list(os.environ):
        if name.startswith("QBIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    path = tmp_path / "config" / "qbit-ops" / ".env"
    path.parent.mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    _forget_project_env_history()
    path.write_text(_TWO)
    yield path
    _forget_project_env_history()


class _Servers:
    """One fake server per host, and those that do not answer."""

    def __init__(self) -> None:
        self.by_host = {
            "http://main:1": _server("main"),
            "http://box:2": _server("box"),
        }
        self.muted: set[str] = set()
        self.asked: list[str] = []

    def connect(self, config: QbitConfig, **_: object) -> Any:
        self.asked.append(config.host)
        if config.host in self.muted:
            raise OSError("no route")
        server = self.by_host[config.host]
        server.host = config.host  # type: ignore[attr-defined]
        return server

    @property
    def main(self) -> FakeQbitClient:
        return self.by_host["http://main:1"]

    @property
    def box(self) -> FakeQbitClient:
        return self.by_host["http://box:2"]


@pytest.fixture
def servers(monkeypatch: pytest.MonkeyPatch, user_file: Path) -> _Servers:
    servers = _Servers()
    monkeypatch.setattr(app_services, "_create_qbit_client", servers.connect)
    return servers


def _server(name: str) -> FakeQbitClient:
    server = FakeQbitClient()
    server.torrents = [
        make_torrent(hash=_SHARED, name=f"on-{name}", category="linux")
    ]
    return server


def _writes(client: FakeQbitClient) -> list[Any]:
    return client.paused_hashes


def test_a_preview_names_each_instance_and_sends_nothing(
    runner: CliRunner, servers: _Servers
) -> None:
    result = runner.invoke(
        app,
        ["torrents", "pause", "--category", "linux", "--instance", "all"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert "main" in result.output and "box" in result.output
    assert _writes(servers.main) == [] and _writes(servers.box) == []


def test_each_instance_receives_its_own_plan(
    runner: CliRunner, servers: _Servers
) -> None:
    servers.box.torrents[0]["hash"] = "b" * 40

    result = runner.invoke(
        app,
        ["torrents", "pause", "--category", "linux", "--instance", "main,box"]
        + ["--no-dry-run", "--format", "json"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert _writes(servers.main) == [[_SHARED]]
    assert _writes(servers.box) == [["b" * 40]]
    told = json.loads(result.stdout)["instances"]
    assert [(one["instance"], one["applied"]) for one in told] == [
        ("main", True),
        ("box", True),
    ]


def test_an_instance_silent_at_the_preview_receives_nothing(
    runner: CliRunner, servers: _Servers, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_interactive(monkeypatch)
    servers.muted.add("http://box:2")

    def back_on_line(*_: object) -> bool:
        servers.muted.clear()
        return True

    monkeypatch.setattr("qbit_ops.cli.rendering.confirm", back_on_line)

    result = runner.invoke(
        app,
        ["torrents", "delete", "--category", "linux", "--instance", "all"]
        + ["--no-dry-run"],
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert "box:" in result.stderr
    assert servers.main.deleted_hashes == [([_SHARED], False)]
    assert servers.box.deleted_hashes == []
    assert servers.asked.count("http://box:2") == 1


def test_one_confirmation_names_the_instances_and_counts(
    runner: CliRunner, servers: _Servers, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_interactive(monkeypatch)
    asked: list[str] = []

    def decline(prompt: str) -> bool:
        asked.append(prompt)
        return False

    monkeypatch.setattr("qbit_ops.cli.rendering.confirm", decline)

    result = runner.invoke(
        app,
        ["torrents", "delete", "--category", "linux", "--instance", "all"]
        + ["--no-dry-run"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert len(asked) == 1
    assert "main (1 torrent), box (1 torrent)" in asked[0]
    assert servers.main.deleted_hashes == [] == servers.box.deleted_hashes


def test_without_yes_nothing_is_applied_anywhere(
    runner: CliRunner, servers: _Servers
) -> None:
    result = runner.invoke(
        app,
        ["torrents", "delete", "--category", "linux", "--instance", "all"]
        + ["--no-dry-run"],
    )

    assert result.exit_code == ExitCode.ERROR
    assert servers.main.deleted_hashes == [] == servers.box.deleted_hashes


def test_a_failure_in_the_middle_says_where(
    runner: CliRunner, servers: _Servers, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*_: object, **__: object) -> None:
        raise OSError("session gone")

    monkeypatch.setattr(servers.main, "torrents_pause", refused)

    result = runner.invoke(
        app,
        ["torrents", "pause", "--category", "linux", "--instance", "all"]
        + ["--no-dry-run"],
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert "main:" in result.stderr
    assert "Applied on: box." in result.stderr
    assert _writes(servers.box) == [[_SHARED]]


def test_an_interruption_stops_and_says_where(
    runner: CliRunner, servers: _Servers, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(servers.main, "torrents_pause", interrupted)

    result = runner.invoke(
        app,
        ["torrents", "pause", "--category", "linux", "--instance", "all"]
        + ["--no-dry-run"],
    )

    assert result.exit_code != ExitCode.SUCCESS
    assert "Interrupted on main" in result.stderr
    assert "Not started: box." in result.stderr
    assert _writes(servers.box) == []


def test_the_journal_names_the_instance_of_each_change(
    runner: CliRunner, servers: _Servers
) -> None:
    result = runner.invoke(
        app,
        ["torrents", "pause", "--category", "linux", "--instance", "all"]
        + ["--no-dry-run"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert sorted(entry.name for entry in read_journal()) == ["box", "main"]


def _paused_on_box(runner: CliRunner) -> str:
    result = runner.invoke(
        app,
        ["torrents", "pause", "--category", "linux", "--instance", "box"]
        + ["--no-dry-run"],
    )
    assert result.exit_code == ExitCode.SUCCESS, result.output
    (entry,) = read_journal()
    return entry.id


def _renamed_to_nas(text: str) -> str:
    return text.replace("main,box", "main,nas").replace("_BOX_", "_NAS_")


def test_undo_follows_a_renamed_instance(
    runner: CliRunner, servers: _Servers, user_file: Path
) -> None:
    change = _paused_on_box(runner)
    user_file.write_text(_renamed_to_nas(_TWO))

    elsewhere = runner.invoke(app, ["undo", change])
    found = runner.invoke(
        app, ["undo", change, "--instance", "nas", "--format", "json"]
    )

    assert elsewhere.exit_code == ExitCode.ERROR, elsewhere.output
    assert "--instance nas" in elsewhere.stderr
    assert found.exit_code == ExitCode.SUCCESS, found.output
    assert json.loads(found.stdout)["instance"] == "nas"
    again = [change, "--instance", "nas", "--format", "json"]
    runner.invoke(app, ["undo", *again, "--no-dry-run", "--yes"])
    assert (
        json.loads(runner.invoke(app, ["undo", *again]).stdout)["instance"]
        == "nas"
    )


def test_undo_refuses_a_change_of_a_removed_instance(
    runner: CliRunner, servers: _Servers, user_file: Path
) -> None:
    change = _paused_on_box(runner)
    user_file.write_text(
        "".join(
            line
            for line in _TWO.replace("main,box", "main").splitlines(True)
            if "_BOX_" not in line
        )
    )

    result = runner.invoke(app, ["undo", change, "--no-dry-run", "--yes"])

    assert result.exit_code == ExitCode.ERROR, result.output
    assert "box, which is no longer configured" in result.stderr
    assert servers.main.resumed_hashes == [] == servers.main.started_hashes


def test_two_names_at_one_address_keep_their_own_changes(
    runner: CliRunner, servers: _Servers, user_file: Path
) -> None:
    # Two logins of one address may reach two servers.
    user_file.write_text(_TWO.replace("http://box:2", "http://main:1"))
    change = _paused_on_box(runner)

    latest = runner.invoke(app, ["undo"])
    named = runner.invoke(app, ["undo", change])
    listed = runner.invoke(app, ["undo", "--list", "--format", "json"])

    assert latest.exit_code == ExitCode.NO_MATCH, latest.output
    assert named.exit_code == ExitCode.ERROR, named.output
    assert "--instance box" in named.stderr
    (row,) = json.loads(listed.stdout)["changes"]
    assert row["instance"] == "box" and "--instance box" in row["note"]


def test_a_journal_name_that_is_no_name_is_not_shown(
    runner: CliRunner, servers: _Servers
) -> None:
    _paused_on_box(runner)
    (entry,) = read_journal()
    text = entry.path.read_text()
    entry.path.write_text(text.replace('"box"', '"UNMISTAKABLE PASTE"'))

    result = runner.invoke(app, ["undo", "--list", "--instance", "box"])

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert "UNMISTAKABLE" not in result.output


def test_a_hash_list_is_refused_over_several_instances(
    runner: CliRunner, servers: _Servers, tmp_path: Path
) -> None:
    listed = tmp_path / "hashes"
    listed.write_text(_SHARED)

    result = runner.invoke(
        app,
        ["torrents", "pause", "--hashes-from", str(listed)]
        + ["--instance", "all"],
    )

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert servers.asked == []


def test_a_passkey_piped_once_serves_every_instance(
    runner: CliRunner, servers: _Servers
) -> None:
    old = "https://tracker.example/announce?passkey=UNMISTAKABLE-OLD-KEY"
    for server in (servers.main, servers.box):
        server.trackers_by_hash = {_SHARED: [{"url": old}]}

    result = runner.invoke(
        app,
        ["trackers", "replace-passkey", "--passkey-stdin", "--instance", "all"]
        + ["--tracker", "https://tracker.example/announce?passkey={passkey}"]
        + ["--no-dry-run", "--yes"],
        input="UNMISTAKABLE-NEW-KEY\n",
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    for server in (servers.main, servers.box):
        assert [
            new.endswith("UNMISTAKABLE-NEW-KEY")
            for _, _, new in server.edited_trackers
        ] == [True]
    assert "UNMISTAKABLE" not in result.output


def test_a_target_passkey_piped_once_serves_every_instance(
    runner: CliRunner, servers: _Servers
) -> None:
    old = "https://old.example/announce"
    for server in (servers.main, servers.box):
        server.trackers_by_hash = {_SHARED: [{"url": old}]}

    result = runner.invoke(
        app,
        ["trackers", "replace", "--passkey-stdin", "--instance", "all"]
        + ["--source", old]
        + ["--target", "https://new.example/announce?passkey={passkey}"]
        + ["--no-dry-run", "--yes"],
        input="UNMISTAKABLE-NEW-KEY\n",
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    for server in (servers.main, servers.box):
        assert [
            new.endswith("UNMISTAKABLE-NEW-KEY")
            for _, _, new in server.edited_trackers
        ] == [True]
    assert "UNMISTAKABLE" not in result.output


def test_a_tracker_removal_is_listed_once_per_instance(
    runner: CliRunner, servers: _Servers
) -> None:
    servers.box.torrents[0]["hash"] = "b" * 40
    url = "https://gone.example/announce"
    servers.main.trackers_by_hash = {_SHARED: [{"url": url}]}
    servers.box.trackers_by_hash = {"b" * 40: [{"url": url}]}

    result = runner.invoke(
        app,
        ["trackers", "remove", "--tracker", url, "--verbose"]
        + ["--instance", "all", "--no-dry-run", "--yes"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert servers.main.removed_trackers == [(_SHARED, [url])]
    assert servers.box.removed_trackers == [("b" * 40, [url])]


@pytest.mark.parametrize(
    "command", [["torrents", "list"], ["doctor"], ["status"]]
)
def test_an_error_names_the_variables_of_the_instance_read(
    runner: CliRunner, user_file: Path, command: list[str]
) -> None:
    # Refused before anything is sent, by the real client.
    user_file.write_text(_TWO.replace("http://box:2", "http://[x"))

    result = runner.invoke(app, [*command, "--instance", "box"])

    assert result.exit_code != ExitCode.SUCCESS, result.output
    assert "QBIT_BOX_HOST" in result.output
    assert "QBIT_HOST" not in result.output


def test_a_suggested_command_reads_the_instance_asked_for(
    runner: CliRunner, servers: _Servers
) -> None:
    servers.box.torrents[0]["state"] = "stalledUP"

    result = runner.invoke(
        app,
        ["explain", "torrent", "--hash", _SHARED, "--instance", "box"]
        + ["--format", "json"],
    )

    commands = [
        command
        for finding in json.loads(result.stdout)["findings"]
        for command in finding["next_commands"]
    ]
    assert commands
    assert all(command.endswith(" --instance box") for command in commands)


def test_one_of_a_list_is_named_in_the_preview_and_the_result(
    runner: CliRunner, servers: _Servers
) -> None:
    result = runner.invoke(
        app,
        ["torrents", "pause", "--category", "linux", "--instance", "box"]
        + ["--format", "json"],
    )

    assert json.loads(result.stdout)["instance"] == "box"


@pytest.mark.parametrize(
    "command",
    [["torrents", "add"], ["torrents", "import"], ["backup", "restore"]],
)
def test_a_command_of_one_instance_names_it_in_its_json(
    runner: CliRunner,
    servers: _Servers,
    tmp_path: Path,
    command: list[str],
) -> None:
    source = tmp_path / "given.torrent"
    source.write_bytes(_torrent("one"))
    if command[0] == "backup":
        source = tmp_path / "export.json"
        source.write_text(json.dumps({"torrents": []}))

    result = runner.invoke(
        app, [*command, str(source), "--instance", "box", "--format", "json"]
    )

    assert json.loads(result.stdout)["instance"] == "box", result.output


@pytest.mark.parametrize(
    ("command", "rows"),
    [
        (["torrents", "list"], "torrents"),
        (["torrents", "search", "on-"], "matches"),
    ],
)
def test_the_same_hash_on_two_instances_stays_two_torrents(
    runner: CliRunner, servers: _Servers, command: list[str], rows: str
) -> None:
    result = runner.invoke(
        app, [*command, "--instance", "all", "--format", "json"]
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert sorted(
        (one["instance"], one["hash"])
        for one in json.loads(result.stdout)[rows]
    ) == [("box", _SHARED), ("main", _SHARED)]


def test_a_merged_list_is_sorted_and_limited_as_one(
    runner: CliRunner, servers: _Servers
) -> None:
    result = runner.invoke(
        app,
        ["torrents", "list", "--instance", "all"]
        + ["--sort", "name", "--limit", "1"],
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert "on-box" in result.stdout and "on-main" not in result.stdout
    assert "2" in result.stdout.split("matched", 1)[1].splitlines()[0]


def test_freed_space_is_kept_apart_per_instance(
    runner: CliRunner, servers: _Servers
) -> None:
    for server, size in ((servers.main, 1024), (servers.box, 3 * 1024)):
        server.torrents[0].update(
            content_path=f"/data/{size}",
            save_path="/data",
            state="uploading",
            size=size,
            completed=size,
        )

    result = runner.invoke(
        app,
        ["torrents", "list", "--instance", "all", "--sort", "freed"],
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    rows = [line for line in result.stdout.splitlines() if "on-" in line]
    assert len(rows) == 2
    assert "main" in rows[0] and "1.0 KiB" in rows[0], result.stdout
    assert "box" in rows[1] and "3.0 KiB" in rows[1], result.stdout


@pytest.mark.parametrize(
    "command",
    [
        ["status"],
        ["torrents", "categories"],
        ["torrents", "stats"],
        ["trackers", "list"],
        ["trackers", "status"],
        ["report"],
        ["peers"],
    ],
)
def test_a_report_per_instance_is_one_document(
    runner: CliRunner, servers: _Servers, command: list[str]
) -> None:
    result = runner.invoke(
        app, [*command, "--instance", "all", "--format", "json"]
    )

    told = json.loads(result.stdout)["instances"]
    assert [(one["instance"], one["read"]) for one in told] == [
        ("main", True),
        ("box", True),
    ], result.output


def test_status_reports_a_silent_instance_and_the_others(
    runner: CliRunner, servers: _Servers
) -> None:
    servers.muted.add("http://box:2")

    result = runner.invoke(
        app, ["status", "--instance", "all", "--format", "json"]
    )

    assert result.exit_code == StatusExitCode.UNAVAILABLE, result.output
    assert "box:" in result.stderr
    main, box = json.loads(result.stdout)["instances"]
    assert box["report"]["health"] == "unavailable"
    assert main["report"]["connection"]["connected"] is True


@pytest.mark.parametrize(
    "command",
    [
        ["torrents", "list"],
        ["torrents", "search", "on-"],
        ["torrents", "categories"],
        ["torrents", "stats"],
        ["trackers", "list"],
        ["trackers", "status"],
        ["peers"],
    ],
)
def test_a_silent_instance_is_named_and_the_others_are_read(
    runner: CliRunner, servers: _Servers, command: list[str]
) -> None:
    servers.muted.add("http://box:2")

    result = runner.invoke(
        app, [*command, "--instance", "all", "--format", "json"]
    )

    assert result.exit_code != ExitCode.SUCCESS, result.output
    assert "box:" in result.stderr
    told = json.loads(result.stdout)["instances"]
    assert [(one["instance"], one["read"]) for one in told] == [
        ("main", True),
        ("box", False),
    ]


def test_several_silent_instances_show_no_secret(
    runner: CliRunner, servers: _Servers
) -> None:
    servers.muted.update(servers.by_host)

    result = runner.invoke(app, ["torrents", "list", "--instance", "all"])

    assert result.exit_code == ExitCode.ERROR, result.output
    assert "main:" in result.stderr and "box:" in result.stderr
    assert "UNMISTAKABLE" not in result.output


@pytest.mark.parametrize(
    "command",
    [
        ["torrents", "list", "--format", "csv"],
        ["torrents", "list", "--format", "json"],
        ["torrents", "stats", "--format", "json"],
        ["torrents", "categories", "--format", "csv"],
        ["status", "--format", "json"],
    ],
)
def test_one_instance_of_a_list_is_read_as_before(
    runner: CliRunner, servers: _Servers, command: list[str]
) -> None:
    unnamed = runner.invoke(app, command)
    named = runner.invoke(app, [*command, "--instance", "main"])

    def timeless(text: str) -> str:
        return re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+\+00:00", "NOW", text)

    assert named.exit_code == unnamed.exit_code == ExitCode.SUCCESS
    assert timeless(named.stdout) == timeless(unnamed.stdout)
    assert '"instances"' not in named.stdout
    assert not named.stdout.splitlines()[0].endswith(",instance")


@pytest.mark.parametrize(
    "command",
    [
        ["torrents", "list", "--format", "lines"],
        ["status", "--watch"],
        ["status", "--format", "waybar"],
    ],
)
def test_an_output_of_one_instance_is_refused_before_any_call(
    runner: CliRunner, servers: _Servers, command: list[str]
) -> None:
    result = runner.invoke(app, [*command, "--instance", "all"])

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert servers.asked == []


def _record_sent(host: str, sent: int) -> None:
    recorder = HistoryRecorder(history_path(host), keep="3years")
    for minute, total in ((0, 0), (1, sent)):
        at = datetime(2026, 6, 20, 12, minute).astimezone()
        items = [make_torrent(hash=_SHARED, uploaded=total, downloaded=0)]
        recorder.observe(library_reading(items, at=at))
        recorder.close()


def test_report_reads_the_history_of_the_instance_asked_for(
    runner: CliRunner, servers: _Servers
) -> None:
    _record_sent("http://box:2", 700)

    box = runner.invoke(
        app, ["report", "--instance", "box", "--format", "json"]
    )
    main = runner.invoke(
        app, ["report", "--instance", "main", "--format", "json"]
    )

    assert json.loads(box.stdout)["sent_bytes"] == 700, box.output
    assert json.loads(main.stdout)["sent_bytes"] != 700, main.output
    assert servers.asked == []


def test_two_names_for_one_address_count_their_history_once(
    runner: CliRunner, servers: _Servers, user_file: Path
) -> None:
    user_file.write_text(_TWO.replace("http://box:2", "http://main:1"))
    _record_sent("http://main:1", 700)

    result = runner.invoke(
        app, ["report", "--instance", "all", "--format", "json"]
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    main, box = json.loads(result.stdout)["instances"]
    assert main["report"]["sent_bytes"] == 700
    assert box["report"] == {"same_history_as": "main"}
    assert "same address as main" in result.stderr

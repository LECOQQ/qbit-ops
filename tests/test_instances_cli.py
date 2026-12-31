"""Several instances in one command, against one fake server each."""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from typer.main import get_command
from typer.testing import CliRunner

from qbit_core.config import QbitConfig
from qbit_core.features import link_filter
from qbit_core.features.history import library_reading
from qbit_core.features.link_filter import is_not_hardlinked
from qbit_core.features.undo import _IRREVERSIBLE, irreversible_reason
from qbit_core.shared.execution import MutationOperation
from qbit_ops import app_services, changes_store
from qbit_ops.changes_store import NOT_RECORDED, read_journal
from qbit_ops.cli import fleet
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode, StatusExitCode
from qbit_ops.config import _forget_project_env_history
from qbit_ops.history_store import HistoryRecorder, history_path
from qbit_ops.tui.canvas.pages import space_links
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
    assert result.stdout.count("--no-dry-run to apply") == 1
    assert "--no-dry-run to apply" in result.stdout.splitlines()[-1]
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


def test_the_user_an_address_names_tells_two_servers_apart(
    runner: CliRunner, servers: _Servers, user_file: Path
) -> None:
    # A proxy may reach one server per user of the same address.
    for user in ("main", "box"):
        servers.by_host[f"http://{user}:pw@seed:1"] = _server(user)
    shared = _TWO.replace("http://main:1", "http://main:pw@seed:1").replace(
        "http://box:2", "http://box:pw@seed:1"
    )
    user_file.write_text(shared)
    change = _paused_on_box(runner)
    user_file.write_text(_renamed_to_nas(shared))
    # Paused there by hand: a mistaken undo would start it again.
    main = servers.by_host["http://main:pw@seed:1"]
    main.torrents = [
        make_torrent(hash=_SHARED, category="linux", state="pausedUP")
    ]

    elsewhere = runner.invoke(
        app, ["undo", change, "--instance", "main", "--no-dry-run", "--yes"]
    )
    found = runner.invoke(
        app, ["undo", change, "--instance", "nas", "--format", "json"]
    )

    assert elsewhere.exit_code == ExitCode.ERROR, elsewhere.output
    assert "--instance nas" in elsewhere.stderr
    assert main.resumed_hashes == [] == main.started_hashes
    assert found.exit_code == ExitCode.SUCCESS, found.output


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


@pytest.mark.parametrize(
    "command", [["torrents", "pause"], ["torrents", "stats"], ["peers"]]
)
def test_several_hashes_are_refused_over_several_instances(
    runner: CliRunner, servers: _Servers, command: list[str]
) -> None:
    result = runner.invoke(
        app, [*command, "--hash", "aa", "--hash", "bb", "--instance", "all"]
    )

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert "give --instance NAME" in result.stderr
    assert servers.asked == []


def test_an_instance_given_twice_reads_both(
    runner: CliRunner, servers: _Servers
) -> None:
    both = ["--instance", "main", "--instance", "box"]

    listed = runner.invoke(app, ["torrents", "list", *both])
    asked = len(servers.asked)
    refused = runner.invoke(app, ["torrents", "inspect", "aa", *both])

    assert listed.exit_code == ExitCode.SUCCESS, listed.output
    assert asked == 2
    assert refused.exit_code == ExitCode.INVALID_USAGE, refused.output
    assert "one instance at a time" in " ".join(refused.stderr.split())
    assert len(servers.asked) == asked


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


_DELETE = ["torrents", "delete", "--category", "linux"]


def _answering(
    monkeypatch: pytest.MonkeyPatch, *, yes: bool = False
) -> list[str]:
    """Be at a terminal and answer each question; return what was asked."""
    make_interactive(monkeypatch)
    asked: list[str] = []

    def answer(prompt: str) -> bool:
        asked.append(prompt)
        return yes

    monkeypatch.setattr("qbit_ops.cli.rendering.confirm", answer)
    return asked


@pytest.mark.parametrize("instances", ["main", "all"])
@pytest.mark.parametrize("output", [["--format", "json"], []])
def test_a_declined_question_stays_off_stdout(
    runner: CliRunner,
    servers: _Servers,
    monkeypatch: pytest.MonkeyPatch,
    instances: str,
    output: list[str],
) -> None:
    asked = _answering(monkeypatch)

    result = runner.invoke(
        app, [*_DELETE, "--instance", instances, "--no-dry-run", *output]
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert len(asked) == 1
    assert "?" not in result.stdout
    if output:
        assert result.stdout == ""
    assert servers.main.deleted_hashes == [] == servers.box.deleted_hashes


def test_an_accepted_question_leaves_one_json_document(
    runner: CliRunner, servers: _Servers, monkeypatch: pytest.MonkeyPatch
) -> None:
    _answering(monkeypatch, yes=True)

    result = runner.invoke(
        app,
        [*_DELETE, "--instance", "all", "--no-dry-run", "--format", "json"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    told = json.loads(result.stdout)["instances"]
    assert [(one["instance"], one["applied"]) for one in told] == [
        ("main", True),
        ("box", True),
    ]
    assert servers.main.deleted_hashes == [([_SHARED], False)]


def test_the_one_question_says_what_is_definitive(
    runner: CliRunner, servers: _Servers, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _answering(monkeypatch)
    for server in (servers.main, servers.box):
        server.trackers_by_hash = {
            _SHARED: [{"url": "https://tracker.example/announce?passkey=old"}]
        }
    every = ["--instance", "all", "--no-dry-run"]

    runner.invoke(app, [*_DELETE, *every])
    runner.invoke(app, [*_DELETE, "--with-data", *every])
    monkeypatch.setattr(
        "qbit_ops.cli.rendering.prompt_secret",
        lambda _: "UNMISTAKABLE-NEW-KEY",
    )
    runner.invoke(
        app,
        ["trackers", "replace-passkey", *every]
        + ["--tracker", "https://tracker.example/announce?passkey={passkey}"],
    )

    kept, with_data, rotation = asked
    deletion = irreversible_reason(MutationOperation.TORRENTS_DELETE)
    assert deletion and deletion in kept and deletion in with_data
    assert kept != with_data
    rotated = irreversible_reason(MutationOperation.TRACKERS_REPLACE_PASSKEY)
    assert rotated and rotated in rotation
    for prompt in asked:
        assert "main (1 torrent), box (1 torrent)" in prompt


_MAGNET = f"magnet:?xt=urn:btih:{'c' * 40}"
_TEMPLATE = "https://tracker.example/announce?passkey={passkey}"


def _delete(_: CliRunner, __: _Servers, ___: Path) -> list[str]:
    return _DELETE


def _add(_: CliRunner, __: _Servers, ___: Path) -> list[str]:
    return ["torrents", "add", _MAGNET]


def _import(_: CliRunner, __: _Servers, tmp_path: Path) -> list[str]:
    source = tmp_path / "one.torrent"
    source.write_bytes(_torrent("one"))
    return ["torrents", "import", str(source)]


def _rotate(_: CliRunner, servers: _Servers, __: Path) -> list[str]:
    for server in (servers.main, servers.box):
        server.trackers_by_hash = {
            _SHARED: [{"url": "https://tracker.example/announce?passkey=old"}]
        }
    return ["trackers", "replace-passkey", "--tracker", _TEMPLATE]


# One command for each operation undo cannot take back: an operation added
# to the table and not here, nor left out below, fails the test.
_PREVIEWS = {
    MutationOperation.TORRENTS_DELETE: _delete,
    MutationOperation.TORRENTS_ADD: _add,
    MutationOperation.TORRENTS_IMPORT: _import,
    MutationOperation.TRACKERS_REPLACE_PASSKEY: _rotate,
}
# Left out, and why.
_UNANNOUNCED = {
    MutationOperation.UNDO: (
        "an undo is the way back: neither the command line nor the TUI adds "
        "the sentence to its preview"
    ),
}
# Their command refuses several instances: nothing to preview there.
_ONE_INSTANCE_ONLY = {
    MutationOperation.TORRENTS_ADD,
    MutationOperation.TORRENTS_IMPORT,
}


@pytest.mark.parametrize(
    "mode",
    [[], ["--no-dry-run"], ["--no-dry-run", "--yes"]],
    ids=["dry-run", "question", "yes"],
)
@pytest.mark.parametrize("instances", ["main", "all"])
@pytest.mark.parametrize(
    "operation",
    [one for one in _IRREVERSIBLE if one not in _UNANNOUNCED],
    ids=lambda one: one.name,
)
def test_a_preview_says_once_that_undo_will_not_take_it_back(
    runner: CliRunner,
    servers: _Servers,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    operation: MutationOperation,
    instances: str,
    mode: list[str],
) -> None:
    command = _PREVIEWS[operation](runner, servers, tmp_path)
    asked = _answering(monkeypatch)
    monkeypatch.setattr(
        "qbit_ops.cli.rendering.prompt_secret",
        lambda _: "UNMISTAKABLE-NEW-KEY",
    )

    result = runner.invoke(app, [*command, "--instance", instances, *mode])

    if instances == "all" and operation in _ONE_INSTANCE_ONLY:
        assert result.exit_code == ExitCode.INVALID_USAGE, result.output
        return
    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert len(asked) == (mode == ["--no-dry-run"])
    reason = _IRREVERSIBLE[operation]
    said = " ".join(" ".join([result.output, *asked]).split())
    assert said.count(reason) == 1, said
    # A redirected output keeps to what was asked of the command.
    assert reason not in result.stdout


@pytest.mark.parametrize("output", [["--format", "json"], []])
def test_declining_after_a_silent_instance_is_a_failure(
    runner: CliRunner,
    servers: _Servers,
    monkeypatch: pytest.MonkeyPatch,
    output: list[str],
) -> None:
    asked = _answering(monkeypatch)
    servers.muted.add("http://box:2")

    result = runner.invoke(
        app, [*_DELETE, "--instance", "all", "--no-dry-run", *output]
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert len(asked) == 1 and "box" in asked[0]
    if output:
        assert result.stdout == ""
    assert servers.main.deleted_hashes == []


@pytest.mark.parametrize("answered", [["--yes"], []])
def test_a_failed_apply_leaves_one_json_document(
    runner: CliRunner,
    servers: _Servers,
    monkeypatch: pytest.MonkeyPatch,
    answered: list[str],
) -> None:
    _answering(monkeypatch, yes=True)

    def refused(*_: object, **__: object) -> None:
        raise OSError("session gone")

    monkeypatch.setattr(servers.main, "torrents_pause", refused)

    result = runner.invoke(
        app,
        ["torrents", "pause", "--category", "linux", "--instance", "all"]
        + ["--no-dry-run", "--format", "json", *answered],
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    told = json.loads(result.stdout)["instances"]
    assert {one["instance"] for one in told} == {"main", "box"}
    assert "main: " in result.stderr
    assert _writes(servers.box) == [[_SHARED]]


def test_no_terminal_leaves_json_stdout_empty(
    runner: CliRunner, servers: _Servers
) -> None:
    result = runner.invoke(
        app, [*_DELETE, "--instance", "all", "--no-dry-run", "--format", "json"]
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert result.stdout == ""
    assert servers.main.deleted_hashes == [] == servers.box.deleted_hashes


@pytest.mark.parametrize(
    "command",
    [
        ["torrents", "pause", "--hash", "a" * 8],
        ["torrents", "category", "set", "iso", "--category", "linux"],
    ],
)
def test_a_refusal_of_one_instance_does_not_hold_the_others(
    runner: CliRunner, servers: _Servers, command: list[str]
) -> None:
    # On box, the prefix is ambiguous and the category `iso` is not there.
    servers.main.categories = {"iso": {"name": "iso"}}
    servers.box.torrents.append(make_torrent(hash="a" * 39 + "b"))

    result = runner.invoke(
        app, [*command, "--instance", "all", "--no-dry-run", "--yes"]
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert "box: " in result.stderr
    assert (servers.main.paused_hashes or servers.main.set_categories) != []
    assert servers.box.paused_hashes == [] == servers.box.set_categories


_OLD = "https://old.example/announce"
_NEW = "https://new.example/announce"
_EACH_CHANGE = {
    "delete": _DELETE,
    "pause": ["torrents", "pause", "--category", "linux"],
    "add": ["trackers", "add-if-present", "--source", _OLD, "--target", _NEW],
    "remove": ["trackers", "remove", "--tracker", _OLD],
    "replace": ["trackers", "replace", "--source", _OLD, "--target", _NEW],
    "passkey": [
        "trackers",
        "replace-passkey",
        "--passkey-stdin",
        "--tracker",
        "https://old.example/announce?passkey={passkey}",
    ],
}


def _both_on_a_tracker(servers: _Servers, url: str = _OLD) -> None:
    for server in (servers.main, servers.box):
        server.trackers_by_hash = {_SHARED: [{"url": url}]}


@pytest.mark.parametrize("apply", [[], ["--no-dry-run", "--yes"]])
@pytest.mark.parametrize("command", _EACH_CHANGE)
def test_every_detail_table_says_its_instance(
    runner: CliRunner, servers: _Servers, command: str, apply: list[str]
) -> None:
    _both_on_a_tracker(
        servers, _OLD + ("?passkey=old" if command == "passkey" else "")
    )

    result = runner.invoke(
        app,
        [*_EACH_CHANGE[command], "--instance", "all", "--verbose", *apply],
        input="UNMISTAKABLE-NEW-KEY\n" if command == "passkey" else None,
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    cells = [
        [cell.strip() for cell in line.split("│")[1:-1]]
        for line in result.stdout.splitlines()
        if "on-" in line
    ]
    assert cells, result.stdout
    assert all(row[0] in ("main", "box") for row in cells), result.stdout
    assert all(f"on-{row[0]}" in row for row in cells), result.stdout
    # Every table but the summaries, those of the URL forms included.
    headers = [
        line.split("┃")[1].strip()
        for line in result.stdout.splitlines()
        if line.startswith("┃")
    ]
    assert set(headers) <= {"Instance", "Metric"}, result.stdout


def test_one_instance_keeps_its_detail_table(
    runner: CliRunner, servers: _Servers
) -> None:
    result = runner.invoke(
        app,
        [*_DELETE, "--instance", "box", "--verbose"],
        env={"COLUMNS": "200"},
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert "┃ Instance" not in result.stdout


def _warnings(stderr: str) -> list[str]:
    return [
        line.removeprefix("⚠ ")
        for line in stderr.splitlines()
        if line.startswith("⚠ ")
    ]


@pytest.mark.parametrize("apply", [[], ["--no-dry-run", "--yes"]])
def test_a_warning_of_every_instance_is_said_once(
    runner: CliRunner, servers: _Servers, apply: list[str]
) -> None:
    result = runner.invoke(app, [*_DELETE, "--instance", "all", *apply])

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert _warnings(result.stderr) == [
        irreversible_reason(MutationOperation.TORRENTS_DELETE)
    ]


def test_a_warning_of_one_instance_names_it(
    runner: CliRunner, servers: _Servers
) -> None:
    servers.box.torrents[0]["category"] = "other"

    result = runner.invoke(app, [*_DELETE, "--instance", "all"])

    assert result.exit_code == ExitCode.SUCCESS, result.output
    reason = irreversible_reason(MutationOperation.TORRENTS_DELETE)
    assert _warnings(result.stderr) == [f"main: {reason}"]


@pytest.mark.parametrize(
    ("lost", "said"),
    [
        (("main", "box"), [NOT_RECORDED]),
        (("box",), [f"box: {NOT_RECORDED}"]),
    ],
)
def test_a_journal_warning_says_which_instances_it_is_about(
    runner: CliRunner,
    servers: _Servers,
    monkeypatch: pytest.MonkeyPatch,
    lost: tuple[str, ...],
    said: list[str],
) -> None:
    write = changes_store._write

    def refused(entry: Any) -> Any:
        if entry.name in lost:
            raise OSError("disk full")
        return write(entry)

    monkeypatch.setattr(changes_store, "_write", refused)

    result = runner.invoke(
        app,
        ["torrents", "pause", "--category", "linux", "--instance", "all"]
        + ["--no-dry-run"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert _warnings(result.stderr) == said


def test_a_figure_the_servers_do_not_give_is_said_once(
    runner: CliRunner, servers: _Servers
) -> None:
    result = runner.invoke(
        app,
        ["torrents", "pause", "--wasted-min", "1MiB", "--instance", "all"],
    )

    assert result.exit_code == ExitCode.NO_MATCH, result.output
    (warning,) = _warnings(result.stderr)
    assert not warning.startswith(("main:", "box:"))


def test_equal_counts_on_two_instances_stay_two_warnings(
    runner: CliRunner, servers: _Servers
) -> None:
    _both_on_a_tracker(servers, f"{_OLD}/UNMISTAKABLEKEY0000000000000001")

    result = runner.invoke(
        app,
        ["trackers", "replace", "--source", "old.example", "--target", _NEW]
        + ["--instance", "all", "--no-dry-run", "--yes"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    counted = [w for w in _warnings(result.stderr) if "1 torrent(s)" in w]
    assert counted and all(w.startswith(("main: ", "box: ")) for w in counted)
    # Not recorded, would lose, lost: once each on each instance.
    assert len(counted) == len(set(counted)) == 6, counted


@pytest.mark.parametrize(
    ("main", "box"),
    [
        ("http://main:1", "http://main:1"),
        ("http://main:1", "HTTP://MAIN:1/"),
        ("http://main:1", "main:1"),
        ("http://gate@main:1/qb", "http://gate@main:1/qb/"),
        ("http://gate:one@main:1", "http://gate:two@main:1"),
    ],
)
@pytest.mark.parametrize(
    "apply", [["--dry-run"], ["--no-dry-run", "--yes"]], ids=["dry", "apply"]
)
def test_one_instance_under_two_names_is_not_changed_twice(
    runner: CliRunner,
    servers: _Servers,
    user_file: Path,
    main: str,
    box: str,
    apply: list[str],
) -> None:
    user_file.write_text(
        _TWO.replace("http://main:1", main)
        .replace("http://box:2", box)
        .replace("box-user", "main-user")
    )
    one = servers.main
    servers.by_host = defaultdict(lambda: one, {"http://main:1": one})

    result = runner.invoke(app, [*_DELETE, "--instance", "all", *apply])

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert servers.asked == []
    assert result.stdout == ""
    assert "main" in result.stderr and "box" in result.stderr
    assert "UNMISTAKABLE" not in result.output
    assert "gate" not in result.output


def test_one_key_under_two_names_is_not_changed_twice(
    runner: CliRunner, servers: _Servers, user_file: Path
) -> None:
    key = "qbt_" + "UNMISTAKABLEKEY000000000001A"
    user_file.write_text(
        _TWO.replace("http://box:2", "http://main:1")
        + f"QBIT_MAIN_API_KEY={key}\nQBIT_BOX_API_KEY={key}\n"
    )

    result = runner.invoke(app, [*_DELETE, "--instance", "main,box"])

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert servers.asked == []
    assert "UNMISTAKABLE" not in result.output


def _write_two_with(user_file: Path, setting: str) -> None:
    """Write `_TWO`, the lines of `setting` in place of its own."""
    lines = {line.partition("=")[0]: line for line in setting.splitlines(True)}
    user_file.write_text(
        "".join(
            lines.pop(line.partition("=")[0], line)
            for line in _TWO.splitlines(True)
        )
        + "".join(lines.values())
    )


_KEY = "qbt_UNMISTAKABLEKEY000000000001A"
_OTHER_KEY = "qbt_UNMISTAKABLEKEY000000000002B"
_SAME_LOGIN = "QBIT_BOX_USER=main-user\n"


@pytest.mark.parametrize(
    "setting",
    [
        # A login for one and a key for the other: maybe one account.
        "QBIT_BOX_HOST=http://main:1\n"
        + _SAME_LOGIN
        + f"QBIT_BOX_API_KEY={_KEY}\n",
        f"QBIT_BOX_HOST=http://main:1\nQBIT_MAIN_API_KEY={_KEY}\n",
        # One key, whatever the logins left beside it.
        "QBIT_BOX_HOST=http://main:1\n"
        f"QBIT_MAIN_API_KEY={_KEY}\nQBIT_BOX_API_KEY={_KEY}\n",
        # The default port, written or not.
        "QBIT_MAIN_HOST=http://main\nQBIT_BOX_HOST=http://main:80\n"
        + _SAME_LOGIN,
        "QBIT_MAIN_HOST=https://main:443\nQBIT_BOX_HOST=https://MAIN/\n"
        + _SAME_LOGIN,
        # The user of the address, encoded or not.
        "QBIT_MAIN_HOST=http://ga%74e@main:1\n"
        "QBIT_BOX_HOST=http://gate@main:1\n" + _SAME_LOGIN,
    ],
)
def test_two_names_that_may_be_one_instance_are_not_both_changed(
    runner: CliRunner, servers: _Servers, user_file: Path, setting: str
) -> None:
    _write_two_with(user_file, setting)

    result = runner.invoke(app, [*_DELETE, "--instance", "main,box"])

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert servers.asked == []
    assert "UNMISTAKABLE" not in result.output


@pytest.mark.parametrize(
    "setting",
    [
        "QBIT_BOX_HOST=http://main:1\n",  # another login
        "QBIT_BOX_HOST=http://main:2\nQBIT_BOX_USER=main-user\n",
        "QBIT_BOX_HOST=https://main:1\nQBIT_BOX_USER=main-user\n",
        "QBIT_BOX_HOST=http://main:1/other\nQBIT_BOX_USER=main-user\n",
        "QBIT_BOX_HOST=http://gate@main:1\nQBIT_BOX_USER=main-user\n",
        # Two keys.
        f"QBIT_BOX_HOST=http://main:1\nQBIT_MAIN_API_KEY={_KEY}\n"
        f"QBIT_BOX_API_KEY={_OTHER_KEY}\n",
        # The default port of another scheme.
        "QBIT_MAIN_HOST=http://main\nQBIT_BOX_HOST=http://main:443\n"
        + _SAME_LOGIN,
    ],
)
def test_two_instances_that_differ_are_both_changed(
    runner: CliRunner, servers: _Servers, user_file: Path, setting: str
) -> None:
    _write_two_with(user_file, setting)
    servers.by_host = dict.fromkeys(
        re.findall(r"_HOST=(\S+)", user_file.read_text()), servers.main
    )

    result = runner.invoke(app, [*_DELETE, "--instance", "all"])

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert len(servers.asked) == 2


@pytest.mark.parametrize(
    "command",
    [
        ["torrents", "list", "--instance", "all"],
        [*_DELETE, "--instance", "box"],
    ],
)
def test_two_names_of_one_instance_are_read_and_changed_one_at_a_time(
    runner: CliRunner, servers: _Servers, user_file: Path, command: list[str]
) -> None:
    user_file.write_text(
        _TWO.replace("http://box:2", "http://main:1").replace(
            "box-user", "main-user"
        )
    )

    result = runner.invoke(app, command)

    assert result.exit_code == ExitCode.SUCCESS, result.output


@pytest.mark.parametrize(
    "command",
    [
        ["torrents", "list"],
        ["torrents", "pause", "--category", "linux", "--no-dry-run"],
    ],
)
def test_a_configuration_fault_stops_before_any_instance_is_called(
    runner: CliRunner,
    servers: _Servers,
    user_file: Path,
    command: list[str],
) -> None:
    user_file.write_text(_TWO.replace(f"QBIT_BOX_PASSWORD={_BOX_PASS}\n", ""))

    result = runner.invoke(app, [*command, "--instance", "all"])

    assert result.exit_code == ExitCode.INVALID_USAGE, result.output
    assert servers.asked == []
    assert result.stdout == ""


def test_each_instance_is_applied_under_its_own_proxy_settings(
    runner: CliRunner,
    servers: _Servers,
    user_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The shell's box is not the file's: the file's proxy is for main only.
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.setenv("QBIT_BOX_HOST", "http://box:2")
    monkeypatch.setenv("QBIT_BOX_USER", "box-user")
    monkeypatch.setenv("QBIT_BOX_PASSWORD", _BOX_PASS)
    user_file.write_text(
        _TWO.replace("http://box:2", "http://not-this-box:9")
        + "HTTPS_PROXY=http://proxy.example:3128\n"
    )
    used: dict[str, str | None] = {}
    for name, server in (("main", servers.main), ("box", servers.box)):
        monkeypatch.setattr(
            server,
            "torrents_pause",
            lambda *_, name=name, **__: used.update(
                {name: os.environ.get("HTTPS_PROXY")}
            ),
        )

    result = runner.invoke(
        app,
        ["torrents", "pause", "--category", "linux", "--instance", "all"]
        + ["--no-dry-run"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert used == {"main": "http://proxy.example:3128", "box": None}


def test_a_passkey_asked_once_is_not_in_the_batch_repr(
    runner: CliRunner, servers: _Servers, monkeypatch: pytest.MonkeyPatch
) -> None:
    _both_on_a_tracker(servers, f"{_OLD}?passkey=old")
    seen: list[str] = []
    monkeypatch.setattr(
        servers.main,
        "torrents_edit_tracker",
        lambda *_, **__: seen.append(repr(fleet._batch)),
    )

    result = runner.invoke(
        app,
        [*_EACH_CHANGE["passkey"], "--instance", "all"]
        + ["--no-dry-run", "--yes"],
        input="UNMISTAKABLE-NEW-KEY\n",
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert seen and "UNMISTAKABLE-NEW-KEY" not in seen[0]


@pytest.mark.parametrize(
    ("command", "several"),
    [(["torrents", "pause"], True), (["torrents", "add"], False)],
)
def test_help_says_which_commands_take_several_instances(
    command: list[str], several: bool
) -> None:
    found: Any = get_command(app)
    for name in command:
        found = found.commands[name]
    (option,) = [one for one in found.params if one.name == "instance"]

    assert ("all" in re.findall(r"\w+", option.help)) is several
    assert ("comma" in option.help) is several


def _a_file_per_instance(
    servers: _Servers, root: Path, *, linked: str
) -> dict[str, str]:
    """On each instance, a torrent whose file only the path map finds, with a
    link outside for `linked` alone, and a linked one which shows that the
    disk counts links. The path map settings, one per name."""
    settings = {}
    for name, server in (("main", servers.main), ("box", servers.box)):
        folder = root / name
        folder.mkdir()
        server.torrents = []
        for index, title in enumerate((name, f"witness-{name}")):
            here = folder / f"{title}.mkv"
            here.write_bytes(b"x" * 1000)
            if title != name or name == linked:
                os.link(here, root / f"outside-{title}.mkv")
            server.torrents.append(
                make_torrent(
                    hash=_SHARED[:-1] + str(index),
                    name=f"on-{title}",
                    content_path=f"/srv/{name}/{title}.mkv",
                    save_path=f"/srv/{name}",
                    size=1000,
                    completed=1000,
                    state="uploading",
                )
            )
        settings[name] = f"QBIT_{name.upper()}_PATH_MAP=/srv/{name}={folder}\n"
    return settings


def test_each_instance_is_read_with_its_own_path_map(
    runner: CliRunner, servers: _Servers, user_file: Path, tmp_path: Path
) -> None:
    settings = _a_file_per_instance(servers, tmp_path, linked="main")
    user_file.write_text(_TWO + "".join(settings.values()))

    result = runner.invoke(
        app,
        ["torrents", "list", "--not-hardlinked", "--instance", "all"]
        + ["--format", "json"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.stderr
    matched = json.loads(result.stdout)["torrents"]
    assert [(one["instance"], one["name"]) for one in matched] == [
        ("box", "on-box")
    ]


def test_a_link_made_before_the_send_stops_that_instance_alone(
    runner: CliRunner,
    servers: _Servers,
    user_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_interactive(monkeypatch)
    settings = _a_file_per_instance(servers, tmp_path, linked="")
    user_file.write_text(_TWO + "".join(settings.values()))
    # A second torrent stays in main's selection: something is left to ask
    # about, which several instances do not do.
    (tmp_path / "main/extra.mkv").write_bytes(b"x" * 1000)
    servers.main.torrents.append(
        make_torrent(
            hash="c" * 40,
            name="on-extra",
            content_path="/srv/main/extra.mkv",
            save_path="/srv/main",
            size=1000,
            completed=1000,
            state="uploading",
        )
    )
    real = link_filter.scan_hardlinks
    reads: list[None] = []

    def _scan(libraries: Any) -> Any:
        reads.append(None)
        # One read per instance for the preview, then main's before its send.
        if len(reads) == 3:
            os.link(tmp_path / "main/main.mkv", tmp_path / "late.mkv")
        return real(libraries)

    monkeypatch.setattr(link_filter, "scan_hardlinks", _scan)

    result = runner.invoke(
        app,
        ["torrents", "delete", "--not-hardlinked", "--with-data"]
        + ["--no-dry-run", "--instance", "all"],
        input="y\n",
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert servers.main.deleted_hashes == []
    assert servers.box.deleted_hashes == [([_SHARED[:-1] + "0"], True)]
    # What would have gone is shown, in place of a second question.
    assert "Left out, now hardlinked" in result.stdout


@pytest.mark.parametrize(
    "command", [["torrents", "list"], ["torrents", "delete", "--with-data"]]
)
def test_an_instance_whose_files_are_not_found_is_named(
    runner: CliRunner,
    servers: _Servers,
    user_file: Path,
    tmp_path: Path,
    command: list[str],
) -> None:
    settings = _a_file_per_instance(servers, tmp_path, linked="")
    user_file.write_text(_TWO + settings["box"])
    options = ["--not-hardlinked", "--instance", "all"]
    if "delete" in command:
        options += ["--no-dry-run", "--yes"]

    result = runner.invoke(app, [*command, *options])

    assert result.exit_code == ExitCode.ERROR, result.output
    assert "main:" in result.stderr
    assert "QBIT_MAIN_PATH_MAP" in result.stderr
    assert str(tmp_path) not in result.stderr
    # The other instance is served as usual.
    gone = [([_SHARED[:-1] + "0"], True)] if "delete" in command else []
    assert servers.main.deleted_hashes == []
    assert servers.box.deleted_hashes == gone


def _seeding(name: str, content: str, *, size: int = 1000) -> dict[str, Any]:
    return make_torrent(
        hash=name.encode().hex().ljust(40, "0"),
        name=name,
        content_path=f"/srv/{content}",
        save_path=f"/srv/{content.rpartition('/')[0]}",
        size=size,
        completed=size,
        state="uploading",
    )


def _video(path: Path, *, linked_to: Path | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if linked_to is None:
        path.write_bytes(b"x" * 1000)
    else:
        os.link(linked_to, path)


def _one_folder_for_both(user_file: Path, data: Path) -> None:
    user_file.write_text(
        _TWO
        + f"QBIT_MAIN_PATH_MAP=/srv={data}\n"
        + f"QBIT_BOX_PATH_MAP=/srv={data}\n"
    )


def _cross_seeded(servers: _Servers, user_file: Path, data: Path) -> None:
    """One file, a hardlink of it on each instance."""
    _video(data / "main/film.mkv")
    _video(data / "box/film.mkv", linked_to=data / "main/film.mkv")
    servers.main.torrents = [_seeding("film-main", "main/film.mkv")]
    servers.box.torrents = [_seeding("film-box", "box/film.mkv")]
    _one_folder_for_both(user_file, data)


def _folder_seeded_by_both(
    servers: _Servers, user_file: Path, data: Path
) -> None:
    """main seeds a folder, box one file of it; a linked torrent shows that
    the disk counts links."""
    _video(data / "Show/e1.mkv")
    _video(data / "Show/e2.mkv")
    _video(data / "witness.mkv")
    _video(data.parent / "outside.mkv", linked_to=data / "witness.mkv")
    servers.main.torrents = [
        _seeding("show", "Show", size=2000),
        _seeding("witness", "witness.mkv"),
    ]
    servers.box.torrents = [_seeding("episode", "Show/e1.mkv")]
    _one_folder_for_both(user_file, data)


def _over_all(runner: CliRunner, *argv: str) -> Any:
    return runner.invoke(
        app, ["torrents", *argv, "--not-hardlinked", "--instance", "all"]
    )


def _listed(runner: CliRunner) -> set[tuple[str, str]]:
    result = _over_all(runner, "list", "--format", "json")
    matched = json.loads(result.stdout)["torrents"]
    return {(one["instance"], one["name"]) for one in matched}


def test_a_cross_seed_between_instances_counts_as_inside(
    runner: CliRunner, servers: _Servers, user_file: Path, tmp_path: Path
) -> None:
    _cross_seeded(servers, user_file, tmp_path / "data")

    assert _listed(runner) == {("main", "film-main"), ("box", "film-box")}


def test_a_folder_shared_between_instances_is_not_read(
    runner: CliRunner, servers: _Servers, user_file: Path, tmp_path: Path
) -> None:
    _folder_seeded_by_both(servers, user_file, tmp_path / "data")

    result = _over_all(runner, "list", "--format", "json")

    assert result.exit_code == ExitCode.SUCCESS, result.stderr
    matched = json.loads(result.stdout)["torrents"]
    assert [one["name"] for one in matched] == ["episode"]
    assert "main: 1 of 2 torrents" in result.stderr


def test_a_delete_sends_nothing_of_a_folder_another_instance_seeds(
    runner: CliRunner, servers: _Servers, user_file: Path, tmp_path: Path
) -> None:
    _folder_seeded_by_both(servers, user_file, tmp_path / "data")

    result = _over_all(runner, "delete", "--with-data", "--no-dry-run", "--yes")

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert servers.main.deleted_hashes == []
    assert [sent[1] for sent in servers.box.deleted_hashes] == [True]


def test_the_command_takes_what_the_space_page_lights(
    runner: CliRunner, servers: _Servers, user_file: Path, tmp_path: Path
) -> None:
    data = tmp_path / "data"
    _folder_seeded_by_both(servers, user_file, data)
    _video(data / "main/film.mkv")
    _video(data / "box/film.mkv", linked_to=data / "main/film.mkv")
    _video(data / "alone.mkv")
    servers.main.torrents += [_seeding("film-main", "main/film.mkv")]
    servers.box.torrents += [
        _seeding("film-box", "box/film.mkv"),
        _seeding("alone", "alone.mkv"),
        _seeding("gone", "gone.mkv"),
    ]
    both = (("main", servers.main), ("box", servers.box))
    scan, refused, _ = space_links.read(
        [
            space_links.Source(name, name, tuple(server.torrents))
            for name, server in both
        ]
    )
    assert refused is None
    lit = {
        (name, torrent["name"])
        for name, server in both
        for torrent in server.torrents
        if is_not_hardlinked(scan, (name, torrent["hash"]))
    }

    assert _listed(runner) == lit
    assert ("main", "film-main") in lit
    assert ("main", "show") not in lit


def test_delete_figures_over_instances_add_up_to_what_goes(
    runner: CliRunner, servers: _Servers, user_file: Path, tmp_path: Path
) -> None:
    _cross_seeded(servers, user_file, tmp_path / "data")

    result = _over_all(runner, "delete", "--with-data", "--format", "json")

    assert result.exit_code == ExitCode.SUCCESS, result.stderr
    main, box = json.loads(result.stdout)["instances"]
    # The first one sent keeps the data: the other still links it.
    assert (main["freed_bytes"], main["hardlinked_bytes"]) == (0, 1000)
    assert box["freed_bytes"] == 1000


@pytest.mark.parametrize("file_gone", [True, False])
def test_what_the_first_instance_removed_holds_nothing_back(
    runner: CliRunner,
    servers: _Servers,
    user_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_gone: bool,
) -> None:
    data = tmp_path / "data"
    _cross_seeded(servers, user_file, data)
    real = servers.main.torrents_delete

    def _delete(**sent: Any) -> None:
        real(**sent)
        # qBittorrent drops the torrent at once, and the file when it can.
        servers.main.torrents = []
        if file_gone:
            (data / "main/film.mkv").unlink()

    monkeypatch.setattr(servers.main, "torrents_delete", _delete)

    result = _over_all(runner, "delete", "--with-data", "--no-dry-run", "--yes")

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert len(servers.main.deleted_hashes) == 1
    assert len(servers.box.deleted_hashes) == 1


def _after_main_removed(
    servers: _Servers,
    monkeypatch: pytest.MonkeyPatch,
    then: Callable[[], object],
) -> None:
    real = servers.main.torrents_delete

    def _delete(**sent: Any) -> None:
        real(**sent)
        then()

    monkeypatch.setattr(servers.main, "torrents_delete", _delete)


def test_a_link_gone_while_the_first_is_served_stops_the_other(
    runner: CliRunner,
    servers: _Servers,
    user_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = tmp_path / "data"
    _video(data / "box/film.mkv")
    _video(data / "main/keeper.mkv", linked_to=data / "box/film.mkv")
    _video(data / "main/other.mkv")
    servers.main.torrents = [
        _seeding("film-other", "main/other.mkv"),
        _seeding("keeper", "main/keeper.mkv"),
    ]
    servers.box.torrents = [_seeding("film-box", "box/film.mkv")]
    _one_folder_for_both(user_file, data)
    _after_main_removed(servers, monkeypatch, (data / "main/keeper.mkv").unlink)

    result = _over_all(
        runner,
        *("delete", "--name-regex", "^film", "--with-data"),
        *("--no-dry-run", "--yes"),
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    assert len(servers.main.deleted_hashes) == 1
    assert servers.box.deleted_hashes == []


@pytest.mark.parametrize(
    "fault", ["refused", "cut after the request", "not listed", "links moved"]
)
def test_an_instance_not_known_to_have_removed_anything_counts_for_nothing(
    runner: CliRunner,
    servers: _Servers,
    user_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    data = tmp_path / "data"
    _video(data / "film.mkv")
    _video(data / "other.mkv")
    _video(data / "witness.mkv")
    _video(tmp_path / "outside.mkv", linked_to=data / "witness.mkv")
    servers.main.torrents = [
        _seeding("film-main", "film.mkv"),
        _seeding("film-other", "other.mkv"),
        _seeding("witness", "witness.mkv"),
    ]
    servers.box.torrents = [_seeding("film-box", "film.mkv")]
    _one_folder_for_both(user_file, data)
    scan = link_filter.scan_hardlinks
    listing = servers.main.torrents_info
    removal = servers.main.torrents_delete
    reads: list[None] = []
    listings_to_fail: list[None] = []

    def _scan(libraries: Any) -> Any:
        reads.append(None)
        # One read per instance for the preview, then one before the sends.
        if fault == "links moved" and len(reads) == 3:
            os.link(data / "other.mkv", tmp_path / "late.mkv")
        found = scan(libraries)
        if fault == "not listed" and len(reads) == 2:
            listings_to_fail.append(None)
        return found

    def _listing(**asked: Any) -> Any:
        if listings_to_fail:
            listings_to_fail.pop()
            raise OSError("connection reset")
        return listing(**asked)

    def _cut(**sent: Any) -> None:
        removal(**sent)
        raise OSError("connection reset")

    monkeypatch.setattr(link_filter, "scan_hardlinks", _scan)
    monkeypatch.setattr(servers.main, "torrents_info", _listing)
    if fault == "refused":
        servers.main.torrents_delete_error = RuntimeError("Conflict")
    if fault == "cut after the request":
        monkeypatch.setattr(servers.main, "torrents_delete", _cut)

    result = _over_all(
        runner,
        *("delete", "--name-regex", "^film", "--with-data"),
        *("--no-dry-run", "--yes"),
    )

    assert result.exit_code == ExitCode.ERROR, result.output
    # What box was to free is no longer what was confirmed.
    assert servers.box.deleted_hashes == []


def test_a_file_the_first_instance_removed_does_not_stop_the_other(
    runner: CliRunner,
    servers: _Servers,
    user_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = tmp_path / "data"
    _video(data / "film.mkv")
    _video(data / "witness.mkv")
    _video(tmp_path / "outside.mkv", linked_to=data / "witness.mkv")
    servers.main.torrents = [
        _seeding("film-main", "film.mkv"),
        _seeding("witness", "witness.mkv"),
    ]
    servers.box.torrents = [_seeding("film-box", "film.mkv")]
    _one_folder_for_both(user_file, data)
    _after_main_removed(servers, monkeypatch, (data / "film.mkv").unlink)

    result = _over_all(
        runner,
        *("delete", "--name-regex", "^film", "--with-data"),
        *("--no-dry-run", "--yes"),
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert len(servers.box.deleted_hashes) == 1


def test_an_instance_not_listed_is_said_and_the_other_judged(
    runner: CliRunner, servers: _Servers, user_file: Path, tmp_path: Path
) -> None:
    _cross_seeded(servers, user_file, tmp_path / "data")
    _video(tmp_path / "data/alone.mkv")
    servers.main.torrents += [_seeding("alone", "alone.mkv")]
    servers.muted.add("http://box:2")

    result = _over_all(runner, "list", "--format", "json")

    assert result.exit_code == ExitCode.ERROR, result.output
    matched = json.loads(result.stdout)["torrents"]
    # The link box holds is not read: the file of main counts as linked.
    assert [one["name"] for one in matched] == ["alone"]
    assert "files of box" in result.stderr


def test_one_instance_asked_for_is_judged_alone(
    runner: CliRunner, servers: _Servers, user_file: Path, tmp_path: Path
) -> None:
    _cross_seeded(servers, user_file, tmp_path / "data")

    result = runner.invoke(
        app,
        ["torrents", "list", "--not-hardlinked", "--instance", "main"]
        + ["--format", "json"],
    )

    assert json.loads(result.stdout)["torrents"] == []

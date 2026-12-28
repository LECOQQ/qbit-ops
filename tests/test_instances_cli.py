"""Several instances in one command, against one fake server each."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.config import QbitConfig
from qbit_ops import app_services
from qbit_ops.changes_store import read_journal
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.config import _forget_project_env_history
from tests.support import FakeQbitClient, make_interactive, make_torrent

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
        return self.by_host[config.host]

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


def test_one_of_a_list_is_named_in_the_preview_and_the_result(
    runner: CliRunner, servers: _Servers
) -> None:
    result = runner.invoke(
        app,
        ["torrents", "pause", "--category", "linux", "--instance", "box"]
        + ["--format", "json"],
    )

    assert json.loads(result.stdout)["instance"] == "box"

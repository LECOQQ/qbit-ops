"""Hold each command to the HTTP requests it declares, as a server sees them.

`tests/test_api_call_budget.py` counts what qbit-ops asks of its client. The
library sends requests of its own, which only a server can count: here the
real client talks to a fake qBittorrent 5.3, with torrents in eight folders.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.config import QbitConfig
from qbit_core.features import status as status_features
from qbit_core.features.space import FREE_SPACE_SECONDS, MAX_FREE_SPACE_READS
from qbit_core.qbit import client as client_module
from qbit_core.qbit.client import create_qbit_client
from qbit_ops import app_services
from qbit_ops.cli.app import app
from qbit_ops.cli.commands.status import (
    _collect_status_snapshot_for_watch,
    _WatchClient,
)
from qbit_ops.tui.state import TuiController
from tests.fake_web_api import FakeWebApi, fake_web_api
from tests.support import make_torrent

_FOLDERS = 8
_ONE = "0a" + "0" * 38
_TWO_V2 = "02" + "0" * 62

_VERSION = "app/version"
_API_VERSION = "app/webapiVersion"
# The scheme probe, the question asked of the API over HTTP, the login.
_CONNECTION = ["/", "", "auth/login"]
# The default folder, then the free space of each one.
_DISKS = ["app/defaultSavePath", *["app/getFreeSpaceAtPath"] * (_FOLDERS + 1)]
_WATCH_CYCLE = [_VERSION, "transfer/info", "sync/maindata"]
_TUI_CYCLE = ["transfer/info", "sync/maindata"]

_REQUESTS: dict[str, list[str]] = {
    "status": [*_WATCH_CYCLE, _API_VERSION, *_DISKS],
    "status --quiet": ["torrents/info"],
    "status --format bar": ["sync/maindata"],
    "doctor": [_VERSION, _API_VERSION, "transfer/info", "sync/maindata"],
    f"torrents inspect --hash {_ONE}": ["torrents/info", "torrents/trackers"],
    # The last one as this seed sends nothing.
    f"explain torrent --hash {_ONE}": [
        "torrents/info",
        "torrents/trackers",
        "transfer/info",
    ],
    "torrents list": ["torrents/info"],
    "trackers list": ["torrents/info"],
    # Its library, what `undo` would restore, then the change.
    "torrents pause --all --no-dry-run --yes": [
        "torrents/info",
        "torrents/info",
        _API_VERSION,
        "torrents/stop",
    ],
}


@dataclass
class _Library:
    """What the fake server holds, and the torrents of each listing sent."""

    torrents: list[dict[str, Any]]
    listed: list[int] = field(default_factory=list)

    def info(self, asked: dict[str, str]) -> list[dict[str, Any]]:
        wanted = asked.get("hashes")
        # A whole v2 hash finds nothing, as on qBittorrent.
        found = [
            torrent
            for torrent in self.torrents
            if wanted is None or torrent["hash"] in wanted.split("|")
        ]
        self.listed.append(len(found))
        return found

    def maindata(self, asked: dict[str, str]) -> dict[str, Any]:
        if int(asked.get("rid", 0)):
            return {"rid": 2}
        self.listed.append(len(self.torrents))
        return {
            "rid": 1,
            "full_update": True,
            "server_state": {"dl_info_speed": 0, "up_info_speed": 0},
            "torrents": {each["hash"]: each for each in self.torrents},
        }


def _hold(web: FakeWebApi, torrents: int) -> _Library:
    library = _Library(
        [
            make_torrent(
                hash=f"{index:02x}" + "0" * 38,
                save_path=f"/folder/{index % _FOLDERS}",
                trackers=[],
            )
            for index in range(1, torrents + 1)
        ]
    )
    web.answers |= {
        "app/version": "v5.3.1",
        "app/webapiVersion": "2.16.2",
        "app/defaultSavePath": "/default",
        "app/getFreeSpaceAtPath": 1000,
        "sync/maindata": library.maindata,
        "torrents/info": library.info,
    }
    return library


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeWebApi]:
    with fake_web_api() as served:
        monkeypatch.setenv("QBIT_HOST", served.host)
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        yield served


class _Clock:
    now = 0.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    for module in (status_features, app_services, client_module):
        monkeypatch.setattr(module, "time", fake)
    return fake


def _client(web: FakeWebApi) -> Any:
    config = QbitConfig(host=web.host, username="o", password="p")
    return create_qbit_client(config)


@pytest.mark.parametrize("torrents", [10, 60])
@pytest.mark.parametrize("command", _REQUESTS)
def test_a_command_sends_the_requests_it_declares(
    web: FakeWebApi, command: str, torrents: int
) -> None:
    _hold(web, torrents)

    result = CliRunner().invoke(app, command.split())

    assert result.exit_code == 0, result.output
    assert Counter(web.asked) == Counter([*_CONNECTION, *_REQUESTS[command]])


@pytest.mark.parametrize("list_alone", [False, True])
def test_a_watch_reads_the_disks_every_five_minutes(
    web: FakeWebApi, clock: _Clock, list_alone: bool
) -> None:
    _hold(web, 60)
    watched = _WatchClient(web.host)
    each_time = (
        [_VERSION, "transfer/info", "torrents/info"]
        if list_alone
        else _WATCH_CYCLE
    )

    def cycle(now: float) -> Counter[str]:
        clock.now = now
        web.asked.clear()
        snapshot = _collect_status_snapshot_for_watch(
            watched, list_alone=list_alone
        )
        assert snapshot.connected
        assert len(snapshot.disks) == _FOLDERS + 1
        assert {disk.free_bytes for disk in snapshot.disks} == {1000}
        return Counter(web.asked)

    first = [*_CONNECTION, *each_time, _API_VERSION, *_DISKS]
    assert cycle(0.0) == Counter(first)
    assert cycle(5.0) == cycle(55.0) == Counter(each_time)
    # The version of the API is kept for a minute.
    assert cycle(60.0) == cycle(299.0) == Counter([*each_time, _API_VERSION])
    assert cycle(FREE_SPACE_SECONDS) == Counter([*each_time, *_DISKS])


def test_a_watch_does_not_take_a_folder_left_out_for_a_missing_figure(
    web: FakeWebApi, clock: _Clock
) -> None:
    library = _hold(web, 60)
    for index, torrent in enumerate(library.torrents):
        torrent["save_path"] = f"/folder/{index % (MAX_FREE_SPACE_READS + 8)}"
    watched = _WatchClient(web.host)

    def asked(now: float) -> int:
        clock.now = now
        web.asked.clear()
        _collect_status_snapshot_for_watch(watched)
        return web.asked.count("app/getFreeSpaceAtPath")

    assert asked(0.0) == MAX_FREE_SPACE_READS
    assert asked(60.0) == asked(299.0) == 0


def test_a_tui_asks_the_versions_again_every_minute(
    web: FakeWebApi, clock: _Clock
) -> None:
    """A server updated between two refreshes breaks no request."""
    _hold(web, 60)
    controller = TuiController(client_factory=lambda: _client(web))

    def cycle(now: float) -> Counter[str]:
        clock.now = now
        web.asked.clear()
        controller.refresh()
        return Counter(web.asked)

    def versions() -> tuple[str | None, str | None]:
        status = controller.state.status
        assert status is not None
        return status.qbittorrent_version, status.api_version

    whole = [*_TUI_CYCLE, "torrents/info", _VERSION, _API_VERSION]
    assert cycle(0.0) == Counter([*_CONNECTION, *whole])
    web.answers |= {"app/version": "v5.4.0", "app/webapiVersion": "2.17.0"}
    assert cycle(5.0) == cycle(59.0) == Counter(_TUI_CYCLE)
    assert versions() == ("v5.3.1", "2.16.2")
    assert cycle(60.0) == Counter(whole)
    assert versions() == ("v5.4.0", "2.17.0")


@pytest.mark.parametrize("sign", ["another application", "a minute"])
def test_the_api_version_of_an_updated_server_is_asked_again(
    web: FakeWebApi, clock: _Clock, sign: str
) -> None:
    _hold(web, 1)
    client = _client(web)
    client.app_version()
    assert client.app_web_api_version() == "2.16.2"
    web.answers["app/webapiVersion"] = "2.17.0"
    client.app_version()
    assert client.app_web_api_version() == "2.16.2"

    if sign == "a minute":
        clock.now = 60.0
    else:
        web.answers["app/version"] = "v5.4.0"
        client.app_version()

    assert client.app_web_api_version() == "2.17.0"


@pytest.mark.parametrize(
    "command", ["torrents inspect", "explain torrent", "torrents pause"]
)
@pytest.mark.parametrize(
    ("asked", "listed", "found"),
    [
        (_ONE, [1], True),
        (_ONE.upper(), [1], True),
        (_ONE[:2], [60], True),
        (_TWO_V2, [1], True),
        (_TWO_V2[:50], [60], True),
        ("f" * 40, [0, 60], False),
        (_ONE + "0" * 24, [1, 60], False),
    ],
    ids=[
        "whole",
        "upper case",
        "prefix",
        "v2",
        "v2 prefix",
        "unknown",
        "v1 and more",
    ],
)
def test_a_whole_hash_reads_its_torrent_alone(
    web: FakeWebApi, command: str, asked: str, listed: list[int], found: bool
) -> None:
    library = _hold(web, 60)
    library.torrents[1]["infohash_v2"] = _TWO_V2

    result = CliRunner().invoke(app, [*command.split(), "--hash", asked])

    assert library.listed == listed
    if command == "torrents pause":
        shown = " ".join(result.output.split())
        assert ("matched 1 " in shown) is found, result.output
    else:
        assert (result.exit_code == 0) is found, result.output


def test_a_delete_with_data_of_one_hash_judges_the_whole_library(
    web: FakeWebApi,
) -> None:
    library = _hold(web, 60)

    CliRunner().invoke(
        app, ["torrents", "delete", "--hash", _ONE, "--with-data"]
    )

    assert library.listed == [60]

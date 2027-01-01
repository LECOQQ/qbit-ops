"""Hold the plain answers of the commands to the objects of the library.

The commands, the TUI and the MCP server read the dictionaries and lists
qBittorrent sent; a program that takes its client from `qbit_core` keeps what
the client library makes of them. Both clients here are real, and ask the same
fake qBittorrent.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest

import qbit_core
from qbit_core.config import QbitConfig
from qbit_core.qbit import client as client_module
from qbit_ops import app_services
from tests.compatibility._captured_loader import (
    discover_matrix_ids,
    load_captured_fixtures,
)
from tests.fake_web_api import FakeWebApi, fake_web_api
from tests.support import make_torrent

_HASH = make_torrent()["hash"]
_TRACKER = {"url": "https://tracker.example/announce", "status": 2, "tier": 0}
_RATES = {"dl_info_speed": 1, "up_info_speed": 2}

#: Every read whose answer is a list or an object: how the commands ask for
#: it, and an answer in the shape of qBittorrent 5.3.
_READS: dict[str, tuple[Callable[[Any], Any], list[Any] | dict[str, Any]]] = {
    "app/preferences": (
        lambda client: client.app_preferences(),
        {"save_path": "/data", "dht": True, "scan_dirs": {"/watched": 1}},
    ),
    "rss/rules": (
        lambda client: client.rss_rules(),
        {"Weekly": {"enabled": True, "torrentParams": {"tags": ["new"]}}},
    ),
    "sync/maindata": (
        lambda client: client.sync_maindata(),
        {
            "rid": 1,
            "full_update": True,
            "categories": {"isos": {"name": "isos", "savePath": ""}},
            "server_state": _RATES,
            "tags": ["kept"],
            "torrents": {_HASH: make_torrent(reannounce=30)},
        },
    ),
    "sync/torrentPeers": (
        lambda client: client.sync_torrent_peers(torrent_hash=_HASH),
        {"rid": 1, "peers": {"192.0.2.1:6881": {"client": "x", "up_speed": 3}}},
    ),
    "torrents/categories": (
        lambda client: client.torrents_categories(),
        {"isos": {"name": "isos", "savePath": "/data/isos"}},
    ),
    "torrents/files": (
        lambda client: client.torrents_files(torrent_hash=_HASH),
        [{"index": 0, "name": "a.iso", "size": 1, "piece_range": [0, 1]}],
    ),
    "torrents/info": (
        lambda client: client.torrents_info(include_trackers=True),
        [
            make_torrent(reannounce=30, trackers=[_TRACKER]),
            make_torrent(hash="b" * 40, size=None, trackers=[]),
        ],
    ),
    "torrents/tags": (
        lambda client: client.torrents_tags(),
        ["kept", "new"],
    ),
    "torrents/trackers": (
        lambda client: client.torrents_trackers(_HASH),
        [_TRACKER, {**_TRACKER, "msg": None, "endpoints": [{"bt_version": 1}]}],
    ),
    "transfer/info": (lambda client: client.transfer_info(), _RATES),
}
#: The reads answered by a text or a number.
_TEXTS = {
    "app/defaultSavePath",
    "app/getFreeSpaceAtPath",
    "app/version",
    "app/webapiVersion",
    "auth/login",
    "transfer/speedLimitsMode",
}


@pytest.fixture
def web(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeWebApi]:
    with fake_web_api() as served:
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        served.answers |= {
            "app/version": "v5.3.1",
            "app/webapiVersion": "2.16.2",
        } | {path: sent for path, (_, sent) in _READS.items()}
        yield served


def _clients(web: FakeWebApi) -> tuple[Any, Any]:
    """The client of the commands, and the one a program is given."""
    config = QbitConfig(host=web.host, username="o", password="p")
    return (
        app_services.create_qbit_client(config),
        qbit_core.create_qbit_client(config),
    )


def _as_sent(path: str, answer: Any) -> Any:
    """Undo the two names the library changes."""
    rows = list(answer) if path in ("torrents/info", "torrents/files") else []
    for row in rows:
        if "reannounce_in" in row:
            row["reannounce"] = row.pop("reannounce_in")
        if path == "torrents/files":
            del row["id"]
    return rows or answer


def _given(ask: Callable[[Any], Any], client: Any) -> Any:
    """What a read gives, or how it fails."""
    try:
        answer = ask(client)
    except Exception as error:  # noqa: BLE001 - both must fail alike
        return type(error), str(error)
    return dict(answer) if isinstance(answer, dict) else list(answer)


def _plain(value: Any) -> bool:
    if isinstance(value, dict):
        return type(value) is dict and all(map(_plain, value.values()))
    if isinstance(value, list):
        return all(map(_plain, value))
    return value is None or type(value) in (str, int, float, bool)


def test_no_read_of_a_list_or_an_object_is_left_out() -> None:
    assert client_module._CHANGE_NOTHING == _READS.keys() | _TEXTS


@pytest.mark.parametrize("path", _READS)
def test_the_commands_read_what_was_sent(web: FakeWebApi, path: str) -> None:
    ask, sent = _READS[path]
    plain, objects = _clients(web)

    answer = ask(plain)

    assert answer == sent
    assert type(answer) is type(sent)
    assert _plain(answer)
    assert _as_sent(path, ask(objects)) == sent


@pytest.mark.parametrize(
    ("path", "sent"),
    [
        (path, sent)
        for path, (_, usual) in _READS.items()
        for sent in (None, False, True, 0, 5, "", "x", [], {}, [1], {"a": 1})
        if type(sent) is not type(usual)
    ],
)
def test_an_answer_of_another_shape_is_read_as_before(
    web: FakeWebApi, path: str, sent: Any
) -> None:
    web.answers[path] = sent
    plain, objects = _clients(web)
    ask, _ = _READS[path]

    assert _given(ask, plain) == _given(ask, objects)


@pytest.mark.parametrize("matrix_id", discover_matrix_ids())
def test_a_captured_torrent_is_read_as_it_was_sent(
    web: FakeWebApi, matrix_id: str
) -> None:
    (captured,) = (
        fixture.payload
        for fixture in load_captured_fixtures(matrix_id)
        if fixture.name == "torrent_complete"
    )
    web.answers["torrents/info"] = [captured]
    plain, objects = _clients(web)

    assert plain.torrents_info() == [captured]
    assert _as_sent("torrents/info", objects.torrents_info()) == [captured]


def test_a_program_keeps_the_objects_of_the_library(web: FakeWebApi) -> None:
    plain, objects = _clients(web)

    torrent = objects.torrents_info()[0]

    assert torrent.name == torrent["name"]
    assert torrent.state_enum.is_uploading
    assert torrent.reannounce_in == 30
    assert objects.transfer_info().dl_info_speed == 1
    assert not hasattr(plain.torrents_info()[0], "name")

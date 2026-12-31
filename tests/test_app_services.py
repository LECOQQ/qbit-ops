"""Tests for `classify_recoverable_qbit_failure`'s classification contract
and the `create_qbit_client()` config-loading wrapper."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

import pytest

import qbit_ops.app_services as app_services
from qbit_core.config import QbitConfig
from qbit_core.errors import QbitAuthenticationError, QbitConnectionError
from qbit_core.qbit.client import create_qbit_client
from qbit_core.shared.torrent_states import build_torrent_snapshot
from qbit_ops.app_services import (
    RecoverableFailure,
    classify_recoverable_qbit_failure,
    collect_tui_refresh,
)
from tests.support import FakeQbitClient, make_config, make_torrent


def test_create_qbit_client_loads_config_then_builds_the_core_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = make_config()
    calls: list[Any] = []

    monkeypatch.setattr(app_services, "load_qbit_config", lambda: config)
    monkeypatch.setattr(
        app_services,
        "_create_qbit_client",
        lambda passed_config: calls.append(passed_config) or "the-client",
    )

    result = app_services.create_qbit_client()

    assert result == "the-client"
    assert calls == [config]


_FIRST, _SECOND = "a" * 40, "b" * 40
_TORRENT = make_torrent(hash=_FIRST, num_complete=4)
#: Another value for each field a snapshot is read from.
_MOVES: dict[str, Any] = {
    "name": "Renamed",
    "category": "isos",
    "state": "stoppedUP",
    "size": 2_000_000,
    "progress": 0.5,
    "ratio": 2.5,
    "dlspeed": 1_000,
    "upspeed": 2_000,
    "dl_limit": 3_000,
    "up_limit": 4_000,
    "tags": "kept, old",
    "downloaded": 5_000,
    "uploaded": 6_000,
    "seeding_time": 60,
    "added_on": 1_700_000_000,
    "completion_on": 1_700_000_100,
    "last_activity": 1_700_000_200,
    "content_path": "/data/one",
    "save_path": "/data",
    "download_path": "/partial",
    "auto_tmm": True,
    "has_metadata": True,
    "num_seeds": 1,
    "num_leechs": 2,
    "num_complete": 5,
    "num_incomplete": 6,
    "trackers_count": 0,
    "priority": 3,
    "seen_complete": 1_700_000_300,
    "ratio_limit": 1.5,
    "seeding_time_limit": 10,
    "inactive_seeding_time_limit": 20,
    "max_ratio": 2.0,
    "max_seeding_time": 30,
    "max_inactive_seeding_time": 40,
    "availability": 1.25,
    "total_wasted": 7,
}


def _two_torrents() -> FakeQbitClient:
    return FakeQbitClient(torrents=[_TORRENT, make_torrent(hash=_SECOND)])


@pytest.mark.parametrize("moved", _MOVES)
def test_a_delta_of_one_field_reaches_the_snapshot_of_its_torrent(
    moved: str,
) -> None:
    client = _two_torrents()
    first = collect_tui_refresh(client)

    client.torrents = [{**_TORRENT, moved: _MOVES[moved]}, client.torrents[1]]
    second = collect_tui_refresh(client, cache=first.cache)

    # Read from the delta alone.
    assert client.torrents_info_calls == 1
    changed, same = second.snapshots
    assert changed == build_torrent_snapshot(client.torrents[0])
    assert changed != first.snapshots[0]
    assert same is first.snapshots[1]


def test_the_fields_above_move_all_of_a_snapshot() -> None:
    before = asdict(build_torrent_snapshot(_TORRENT))
    moved: set[str] = set()
    for field, value in _MOVES.items():
        after = asdict(build_torrent_snapshot({**_TORRENT, field: value}))
        moved |= {name for name in before if after[name] != before[name]}

    assert moved == set(before) - {"hash"}


def test_a_library_read_again_replaces_every_snapshot() -> None:
    client = _two_torrents()
    first = collect_tui_refresh(client)

    client.torrents = [{**_TORRENT, "name": "Renamed"}, client.torrents[1]]
    # Its answers are full ones: no delta says what changed.
    client.shared_session = True
    second = collect_tui_refresh(client, cache=first.cache)

    assert client.torrents_info_calls == 2
    assert [one.name for one in second.snapshots] == ["Renamed", "Fake Torrent"]


def test_a_torrent_which_left_leaves_no_snapshot() -> None:
    client = _two_torrents()
    first = collect_tui_refresh(client)

    del client.torrents[0]
    second = collect_tui_refresh(client, cache=first.cache)
    assert list(second.cache.snapshots) == [_SECOND]
    assert second.snapshots == (first.snapshots[1],)

    client.torrents.append({**_TORRENT, "name": "Added Again"})
    third = collect_tui_refresh(client, cache=second.cache)
    assert [one.name for one in third.snapshots] == [
        "Fake Torrent",
        "Added Again",
    ]


def test_authentication_error_is_classified_as_recoverable() -> None:
    result = classify_recoverable_qbit_failure(
        QbitAuthenticationError("bad credentials")
    )
    assert result == RecoverableFailure(
        "authentication_failed", "bad credentials"
    )


def test_connection_error_is_classified_as_recoverable() -> None:
    result = classify_recoverable_qbit_failure(
        QbitConnectionError("unreachable")
    )
    assert result == RecoverableFailure(
        "qbittorrent_unavailable", "unreachable"
    )


def test_bare_os_error_is_classified_as_recoverable() -> None:
    """`qbittorrentapi.APIConnectionError` is itself an `OSError` subclass."""
    result = classify_recoverable_qbit_failure(OSError("connection reset"))
    assert result == RecoverableFailure(
        "qbittorrent_unavailable", "connection reset"
    )


def test_a_malformed_address_is_classified_as_invalid_configuration() -> None:
    with pytest.raises(QbitConnectionError) as raised:
        create_qbit_client(QbitConfig("http://[", "someone", "other"))

    result = classify_recoverable_qbit_failure(raised.value)

    assert result is not None
    assert result.code == "configuration_invalid"


def test_unclassifiable_exception_returns_none_not_a_broad_catch() -> None:
    assert classify_recoverable_qbit_failure(RuntimeError("bug")) is None
    assert classify_recoverable_qbit_failure(TypeError("bug")) is None
    assert classify_recoverable_qbit_failure(ValueError("bug")) is None

from __future__ import annotations

import itertools
from typing import Any

import pytest
from qbittorrentapi import NotFound404Error

from qbit_core.features.peers import (
    MAX_TORRENTS_READ,
    CountryTraffic,
    PeerGroup,
    TorrentTraffic,
    merge_peer_traffic,
    read_torrent_traffic,
    torrents_worth_reading,
)
from qbit_core.shared.torrent_states import build_torrent_snapshot
from qbit_ops.tui.state import TuiController
from tests.support import FakeQbitClient, make_torrent

ADDRESS = "203.0.113.7"


def _peer(country: Any, up: Any = 0, down: Any = 0) -> dict[str, Any]:
    return {
        "ip": ADDRESS,
        "country_code": country,
        "up_speed": up,
        "dl_speed": down,
        "client": "SomeClient/1.0",
    }


def _snapshot(name: str, **fields: Any) -> Any:
    return build_torrent_snapshot(
        make_torrent(hash=name.ljust(40, "0"), **fields)
    )


def test_peers_are_gathered_by_country_and_keep_nothing_else() -> None:
    client = FakeQbitClient()
    client.peers_by_hash["a"] = [
        _peer("fr", up=100),
        _peer("fr", up=20, down=5),
        _peer("nl", down=50),
    ]

    readings = read_torrent_traffic(client, "a")

    two = PeerGroup("SomeClient", 2, 1, 120, 5)
    one = PeerGroup("SomeClient", 1, 1, 0, 50)
    assert set(readings) == {
        TorrentTraffic("a", "FR", 2, 120, 5, (two,)),
        TorrentTraffic("a", "NL", 1, 0, 50, (one,)),
    }
    assert ADDRESS not in repr(readings)


def test_a_country_counts_its_clients_over_every_torrent() -> None:
    client = FakeQbitClient()
    client.peers_by_hash["a"] = [
        _peer("fr", up=1),
        _peer("fr", up=900) | {"client": ""},
        _peer("fr", down=7) | {"client": "Other 2.0"},
    ]
    client.peers_by_hash["b"] = [_peer("fr", up=2, down=3)]

    traffic = merge_peer_traffic(
        [
            *read_torrent_traffic(client, "a"),
            *read_torrent_traffic(client, "b"),
        ]
    )

    (france,) = traffic.countries
    assert france.clients == (
        PeerGroup("Other", 1, 1, 0, 7),
        PeerGroup("SomeClient", 2, 2, 3, 3),
        PeerGroup("", 1, 1, 900, 0),
    )


@pytest.mark.parametrize("code", ["", None, "f", "fra", "1a", "é!", 7])
def test_a_peer_without_a_usable_country_is_counted_apart(code: Any) -> None:
    client = FakeQbitClient()
    client.peers_by_hash["a"] = [_peer(code, up=10), _peer("de", up=1)]

    traffic = merge_peer_traffic(read_torrent_traffic(client, "a"))

    assert traffic.unplaced_peers == 1
    assert [country.code for country in traffic.countries] == ["DE"]


def test_a_rate_the_server_garbled_never_goes_below_zero() -> None:
    client = FakeQbitClient()
    client.peers_by_hash["a"] = [_peer("fr", up=-5, down="?")]

    (reading,) = read_torrent_traffic(client, "a")

    assert (reading.upload_rate, reading.download_rate) == (0, 0)


def test_a_torrent_removed_meanwhile_has_no_traffic() -> None:
    client = FakeQbitClient()
    client.peers_error = NotFound404Error("gone")

    assert read_torrent_traffic(client, "a") == ()


def test_another_failure_is_not_taken_for_an_absence() -> None:
    client = FakeQbitClient()
    client.peers_error = ConnectionError("no answer")

    with pytest.raises(ConnectionError):
        read_torrent_traffic(client, "a")


def test_countries_and_their_torrents_are_ranked_by_traffic() -> None:
    traffic = merge_peer_traffic(
        [
            TorrentTraffic("a", "FR", 9, 10, 0),
            TorrentTraffic("b", "FR", 1, 0, 200),
            TorrentTraffic("a", "NL", 1, 500, 0),
        ]
    )

    assert traffic.countries == (
        CountryTraffic(
            "NL", 1, 500, 0, (TorrentTraffic("a", "NL", 1, 500, 0),)
        ),
        CountryTraffic(
            "FR",
            10,
            10,
            200,
            (
                TorrentTraffic("b", "FR", 1, 0, 200),
                TorrentTraffic("a", "FR", 9, 10, 0),
            ),
        ),
    )


def test_only_connected_torrents_are_read_the_fastest_first() -> None:
    snapshots = [
        _snapshot("a", num_leechs=3),
        _snapshot("b", upspeed=10),
        _snapshot("c"),
        _snapshot("d", dlspeed=900),
    ]

    chosen = torrents_worth_reading(snapshots)

    assert [torrent_hash[0] for torrent_hash in chosen] == ["d", "b", "a"]
    assert torrents_worth_reading(snapshots, limit=1) == chosen[:1]


def _connected(count: int) -> tuple[FakeQbitClient, TuiController]:
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=f"{k:040x}", upspeed=k + 1) for k in range(count)
        ]
    )
    client.peers_by_hash = {
        f"{k:040x}": [_peer("fr", up=10)] for k in range(count)
    }
    controller = TuiController(client_factory=lambda: client)
    controller.refresh()
    client.calls.clear()
    return client, controller


def test_a_cycle_reads_the_peers_of_a_bounded_number_of_torrents() -> None:
    client, controller = _connected(300)

    traffic = controller.collect_peer_traffic()

    assert [name for name, *_ in client.calls] == (
        ["sync_torrent_peers"] * MAX_TORRENTS_READ
    )
    assert client.calls[0][2] == {"torrent_hash": f"{299:040x}"}
    assert traffic.countries[0].peers == MAX_TORRENTS_READ


def test_a_slow_link_shortens_the_cycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, controller = _connected(20)
    seconds = itertools.count()
    monkeypatch.setattr("qbit_ops.tui.state.PEER_READ_SECONDS", 3.5)
    monkeypatch.setattr(
        "qbit_ops.tui.state.time.monotonic", lambda: float(next(seconds))
    )

    controller.collect_peer_traffic()

    assert len(client.calls) == 3


def test_a_torrent_that_cannot_be_read_does_not_hide_the_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, controller = _connected(3)
    read = client.sync_torrent_peers

    def fail_once(*, torrent_hash: str) -> Any:
        if torrent_hash == f"{2:040x}":
            raise ConnectionError("refused")
        return read(torrent_hash=torrent_hash)

    monkeypatch.setattr(client, "sync_torrent_peers", fail_once)

    assert controller.collect_peer_traffic().countries[0].peers == 2


def test_peers_nobody_could_read_are_a_failure_not_an_absence() -> None:
    client, controller = _connected(3)
    client.peers_error = ConnectionError("refused")

    with pytest.raises(ConnectionError):
        controller.collect_peer_traffic()


def test_no_torrent_is_read_once_nobody_wants_the_answer() -> None:
    client, controller = _connected(5)

    controller.collect_peer_traffic(lambda: len(client.calls) < 2)

    assert len(client.calls) == 2


def test_a_new_connection_forgets_the_countries_of_the_last() -> None:
    _, controller = _connected(1)
    controller.apply_peer_traffic(controller.collect_peer_traffic())
    assert controller.state.peer_traffic is not None

    controller.reset_connection("https://other.example")

    assert controller.state.peer_traffic is None

"""Where the library sends and receives right now, country by country.

A peer is reduced to its country and its rates as it is read: no address,
port or client name is kept, so none can be shown or written.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from qbit_core.qbit.client import is_missing_torrent
from qbit_core.qbit.fields import (
    get_field,
    get_field_as_int,
    get_field_as_string,
)
from qbit_core.qbit.protocols import QbitPeerReader
from qbit_core.shared.torrent_states import TorrentSnapshot

__all__ = [
    "CountryTraffic",
    "PeerTraffic",
    "TorrentTraffic",
    "merge_peer_traffic",
    "read_torrent_traffic",
    "torrents_worth_reading",
]

#: One call per torrent: a library with hundreds of connected torrents
#: must not cost hundreds of calls per cycle.
MAX_TORRENTS_READ = 24


@dataclass(frozen=True)
class TorrentTraffic:
    """What one torrent exchanges with one country, in bytes per second."""

    torrent_hash: str
    country: str
    peers: int
    upload_rate: int
    download_rate: int


@dataclass(frozen=True)
class CountryTraffic:
    """One country's share of the traffic, its busiest torrent first.

    `code` is the ISO 3166-1 alpha-2 code, in capitals.
    """

    code: str
    peers: int
    upload_rate: int
    download_rate: int
    torrents: tuple[TorrentTraffic, ...]


@dataclass(frozen=True)
class PeerTraffic:
    """Every country read in one cycle, the busiest first.

    `unplaced_peers` counts the peers without a country: all of them when
    qBittorrent does not resolve peer countries.
    """

    countries: tuple[CountryTraffic, ...] = ()
    unplaced_peers: int = 0


def torrents_worth_reading(
    snapshots: Iterable[TorrentSnapshot], *, limit: int = MAX_TORRENTS_READ
) -> tuple[str, ...]:
    """The hashes to ask peers of: those moving data first, the fastest
    first, then those merely connected. A torrent with no peer is left out.
    """
    connected = [
        snapshot
        for snapshot in snapshots
        if snapshot.download_rate
        or snapshot.upload_rate
        or snapshot.connected_seeds
        or snapshot.connected_leechers
    ]
    connected.sort(
        key=lambda snapshot: (
            snapshot.download_rate + snapshot.upload_rate,
            (snapshot.connected_seeds or 0)
            + (snapshot.connected_leechers or 0),
            snapshot.hash,
        ),
        reverse=True,
    )
    return tuple(snapshot.hash for snapshot in connected[:limit])


def read_torrent_traffic(
    client: QbitPeerReader, torrent_hash: str
) -> tuple[TorrentTraffic, ...]:
    """One torrent's traffic by country, `""` for the peers without one.

    One API call. Empty when the torrent is gone since it was listed.
    """
    try:
        answer = client.sync_torrent_peers(torrent_hash=torrent_hash)
    except Exception as error:
        if is_missing_torrent(error):
            return ()
        raise
    peers = get_field(answer, "peers", {})
    if not isinstance(peers, Mapping):
        return ()
    totals: dict[str, list[int]] = {}
    for peer in peers.values():
        total = totals.setdefault(_country_code(peer), [0, 0, 0])
        total[0] += 1
        total[1] += max(0, get_field_as_int(peer, "up_speed"))
        total[2] += max(0, get_field_as_int(peer, "dl_speed"))
    return tuple(
        TorrentTraffic(torrent_hash, country, *total)
        for country, total in totals.items()
    )


def _country_code(peer: Any) -> str:
    code = get_field_as_string(peer, "country_code").upper()
    return code if len(code) == 2 and code.isascii() and code.isalpha() else ""


def merge_peer_traffic(readings: Iterable[TorrentTraffic]) -> PeerTraffic:
    """Gather the torrents' readings by country."""
    by_country: dict[str, list[TorrentTraffic]] = {}
    for reading in readings:
        by_country.setdefault(reading.country, []).append(reading)
    unplaced = by_country.pop("", [])
    countries = [
        _country(code, torrents) for code, torrents in by_country.items()
    ]
    countries.sort(
        key=lambda country: (
            -country.upload_rate - country.download_rate,
            -country.peers,
            country.code,
        )
    )
    return PeerTraffic(
        countries=tuple(countries),
        unplaced_peers=sum(reading.peers for reading in unplaced),
    )


def _country(code: str, torrents: Sequence[TorrentTraffic]) -> CountryTraffic:
    return CountryTraffic(
        code=code,
        peers=sum(torrent.peers for torrent in torrents),
        upload_rate=sum(torrent.upload_rate for torrent in torrents),
        download_rate=sum(torrent.download_rate for torrent in torrents),
        torrents=tuple(
            sorted(
                torrents,
                key=lambda torrent: (
                    -torrent.upload_rate - torrent.download_rate,
                    -torrent.peers,
                    torrent.torrent_hash,
                ),
            )
        ),
    )

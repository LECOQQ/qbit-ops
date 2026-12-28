"""Who the library exchanges with: by country, client software or source.

A peer is reduced to its country, software name, source and rates as it is
read: no address or port is kept, so none can be shown or written.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from qbit_core.features.stats import _resolve_selection, validate_stats_request
from qbit_core.qbit.client import (
    is_connection_lost,
    is_missing_torrent,
    is_refused_login,
)
from qbit_core.qbit.fields import (
    get_field,
    get_field_as_int,
    get_field_as_string,
)
from qbit_core.qbit.protocols import QbitPeerReader
from qbit_core.shared.selection import SelectionRequest
from qbit_core.shared.torrent_states import TorrentSnapshot

__all__ = [
    "MAX_PEER_LOOKUPS",
    "CountryTraffic",
    "PeerBreakdown",
    "PeerGroup",
    "PeerGrouping",
    "PeerTraffic",
    "TorrentTraffic",
    "collect_peer_breakdown",
    "merge_peer_traffic",
    "peer_breakdown_to_dict",
    "read_torrent_traffic",
    "torrents_worth_reading",
]

#: One call per torrent: a library with hundreds of connected torrents
#: must not cost hundreds of calls per cycle.
MAX_TORRENTS_READ = 24

#: The same bound for a report asked once, where waiting is acceptable.
MAX_PEER_LOOKUPS = 500

PEER_SCHEMA_VERSION = 1

_CLIENT_NAME_LENGTH = 40


@dataclass(frozen=True)
class TorrentTraffic:
    """What one torrent exchanges with one country, in bytes per second."""

    torrent_hash: str
    country: str
    peers: int
    upload_rate: int
    download_rate: int
    clients: tuple[PeerGroup, ...] = ()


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

    @property
    def clients(self) -> tuple[PeerGroup, ...]:
        """Its peers by client software, the busiest first and those whose
        software is not known (`""`) last."""
        totals: dict[str, list[int]] = {}
        for torrent in self.torrents:
            for group in torrent.clients:
                total = totals.setdefault(group.name, [0, 0, 0, 0])
                total[0] += group.peers
                total[1] += group.torrents
                total[2] += group.upload_rate
                total[3] += group.download_rate
        groups = (PeerGroup(name, *total) for name, total in totals.items())
        return tuple(
            sorted(groups, key=lambda group: (not group.name, *_rank(group)))
        )


@dataclass(frozen=True)
class PeerTraffic:
    """Every country read in one cycle, the busiest first.

    `unplaced_peers` counts the peers without a country: all of them when
    qBittorrent does not resolve peer countries.
    """

    countries: tuple[CountryTraffic, ...] = ()
    unplaced_peers: int = 0


class PeerGrouping(StrEnum):
    country = "country"
    client = "client"
    source = "source"


@dataclass(frozen=True)
class PeerGroup:
    """The peers sharing one country code, software name or source.

    `torrents` counts the torrents these peers are on. Rates are in bytes
    per second.
    """

    name: str
    peers: int
    torrents: int
    upload_rate: int
    download_rate: int


@dataclass(frozen=True)
class PeerBreakdown:
    """The peers of the torrents exchanging data, grouped one way.

    `unknown` holds the peers whose country, software or source is not
    known: it is never part of `groups`. `countries_resolved` is `None` when
    no torrent answered. A torrent is `gone` when it left the library after
    being listed, `unread` when it is beyond the lookup bound.
    """

    by: PeerGrouping
    groups: tuple[PeerGroup, ...]
    unknown: PeerGroup | None
    countries_resolved: bool | None
    torrents_selected: int
    torrents_exchanging: int
    torrents_read: int
    torrents_gone: int
    torrents_failed: int
    torrents_unread: int
    wasted_unreported: bool = False
    unknown_figures: tuple[tuple[str, int], ...] = ()

    @property
    def peers(self) -> int:
        unknown = self.unknown.peers if self.unknown else 0
        return sum(group.peers for group in self.groups) + unknown


@dataclass(frozen=True)
class _Peer:
    country: str
    client: str
    source: str
    upload_rate: int
    download_rate: int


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
    answer = _read_peers(client, torrent_hash)
    if answer is None:
        return ()
    by_country: dict[str, list[tuple[str, _Peer]]] = {}
    for peer in answer[1]:
        by_country.setdefault(peer.country, []).append((torrent_hash, peer))
    readings = []
    for country, peers in by_country.items():
        named, unknown = _group(peers, PeerGrouping.client)
        readings.append(
            TorrentTraffic(
                torrent_hash,
                country,
                len(peers),
                sum(peer.upload_rate for _, peer in peers),
                sum(peer.download_rate for _, peer in peers),
                named if unknown is None else (*named, unknown),
            )
        )
    return tuple(readings)


def _read_peers(
    client: QbitPeerReader, torrent_hash: str
) -> tuple[bool | None, tuple[_Peer, ...]] | None:
    """Whether countries are resolved, and the peers; `None` once gone."""
    try:
        answer = client.sync_torrent_peers(torrent_hash=torrent_hash)
    except Exception as error:
        if is_missing_torrent(error):
            return None
        raise
    resolved = get_field(answer, "show_flags", None)
    peers = get_field(answer, "peers", {})
    if not isinstance(peers, Mapping):
        peers = {}
    # The keys are the peers' addresses: only the values are read.
    return (
        resolved if isinstance(resolved, bool) else None,
        tuple(
            _Peer(
                country=_country_code(peer),
                client=_client_software(peer),
                source=_source(peer),
                upload_rate=max(0, get_field_as_int(peer, "up_speed")),
                download_rate=max(0, get_field_as_int(peer, "dl_speed")),
            )
            for peer in peers.values()
        ),
    )


def _country_code(peer: Any) -> str:
    code = get_field_as_string(peer, "country_code").upper()
    return code if len(code) == 2 and code.isascii() and code.isalpha() else ""


# What follows the software name in a client string: "Name/1.2", "Name v3".
_VERSION = re.compile(r"[ /]v?\d+(?:\.| |$)")
_BLANKS = re.compile(r"[ \t\r\n]+")
# A peer writes its own client name. Only this form is admitted: a list of
# the forms an address takes would always miss the next one.
_CLIENT_NAME = re.compile(r"[A-Za-z\u00b5\u03bc][A-Za-z\u00b5\u03bc0-9 ()_-]*")


def _client_software(peer: Any) -> str:
    """The client's name without its version, `""` when it is not known.

    Letters, spaces, parentheses, `-` and `_`, starting with a letter, with
    two digits and 40 characters at most: any other name is not known.
    """
    raw = _BLANKS.sub(" ", get_field_as_string(peer, "client")).strip(" ")
    name = _VERSION.split(raw, maxsplit=1)[0].rstrip(" /")
    if (
        len(name) > _CLIENT_NAME_LENGTH
        or not _CLIENT_NAME.fullmatch(name)
        or sum(character.isdigit() for character in name) > 2
        or name.casefold() == "unknown"
    ):
        return ""
    return name


# qBittorrent's flag letters for the ways a peer is found; it has none for a
# tracker. The first that applies names the peer, so that each counts once.
_SOURCE_FLAGS = (
    ("H", "dht"),
    ("X", "peer_exchange"),
    ("L", "local_discovery"),
    ("I", "incoming"),
)


def _source(peer: Any) -> str:
    flags = get_field_as_string(peer, "flags").split()
    return next((name for flag, name in _SOURCE_FLAGS if flag in flags), "")


def collect_peer_breakdown(
    client: Any,
    request: SelectionRequest,
    by: PeerGrouping,
    *,
    max_lookups: int = MAX_PEER_LOOKUPS,
    on_progress: Callable[[int, int], None] | None = None,
) -> PeerBreakdown:
    """Group the peers of the selected torrents that exchange data now.

    Read-only: the listing, plus what the selection itself reads, then one
    call per torrent with a rate above zero, the fastest first and at most
    `max_lookups`. A request without selector takes the whole library. A
    torrent that cannot be read is counted; the error is raised only when
    none could be, or at once when the connection is lost or the login
    refused.
    `on_progress` follows the selection, not the peer reads.

    Raises `ValueError` for an unsafe selector combination.
    """
    validate_stats_request(request)
    selection = _resolve_selection(client, request, on_progress=on_progress)
    exchanging = [
        snapshot
        for snapshot in selection.matched
        if snapshot.download_rate or snapshot.upload_rate
    ]
    hashes = torrents_worth_reading(exchanging, limit=max_lookups)

    peers: list[tuple[str, _Peer]] = []
    resolved: set[bool] = set()
    read = gone = failed = 0
    failure: Exception | None = None
    for torrent_hash in hashes:
        try:
            answer = _read_peers(client, torrent_hash)
        except Exception as error:
            # The torrents left would fail too, each after its own wait.
            if is_refused_login(error) or is_connection_lost(error):
                raise
            failure = error
            failed += 1
            continue
        if answer is None:
            gone += 1
            continue
        read += 1
        if answer[0] is not None:
            resolved.add(answer[0])
        peers += ((torrent_hash, peer) for peer in answer[1])
    if failure is not None and not read and not gone:
        raise failure

    groups, unknown = _group(peers, by)
    return PeerBreakdown(
        by=by,
        groups=groups,
        unknown=unknown,
        countries_resolved=min(resolved) if resolved else None,
        torrents_selected=len(selection.matched),
        torrents_exchanging=len(exchanging),
        torrents_read=read,
        torrents_gone=gone,
        torrents_failed=failed,
        torrents_unread=len(exchanging) - len(hashes),
        wasted_unreported=selection.wasted_unreported,
        unknown_figures=selection.unknown_figures,
    )


def _group(
    peers: Iterable[tuple[str, _Peer]], by: PeerGrouping
) -> tuple[tuple[PeerGroup, ...], PeerGroup | None]:
    totals: dict[str, list[int]] = {}
    torrents: dict[str, set[str]] = {}
    for torrent_hash, peer in peers:
        name: str = getattr(peer, by.value)
        total = totals.setdefault(name, [0, 0, 0])
        total[0] += 1
        total[1] += peer.upload_rate
        total[2] += peer.download_rate
        torrents.setdefault(name, set()).add(torrent_hash)
    groups = {
        name: PeerGroup(name, count, len(torrents[name]), up, down)
        for name, (count, up, down) in totals.items()
    }
    unknown = groups.pop("", None)
    return tuple(sorted(groups.values(), key=_rank)), unknown


def _rank(group: PeerGroup) -> tuple[int, int, str]:
    """The busiest group first."""
    return (
        -group.upload_rate - group.download_rate,
        -group.peers,
        group.name,
    )


def peer_breakdown_to_dict(breakdown: PeerBreakdown) -> dict[str, Any]:
    """The document `peers --format json` and the MCP tool answer with."""
    unknown = None
    if breakdown.unknown is not None:
        unknown = asdict(breakdown.unknown)
        del unknown["name"]
    document: dict[str, Any] = {
        "schema_version": PEER_SCHEMA_VERSION,
        "generated_at": datetime.now(tz=UTC).isoformat(),
        "by": breakdown.by.value,
        "peers": breakdown.peers,
        "torrents": {
            "selected": breakdown.torrents_selected,
            "exchanging": breakdown.torrents_exchanging,
            "read": breakdown.torrents_read,
            "gone": breakdown.torrents_gone,
            "failed": breakdown.torrents_failed,
            "unread": breakdown.torrents_unread,
        },
        "countries_resolved": breakdown.countries_resolved,
        "groups": [asdict(group) for group in breakdown.groups],
        "unknown": unknown,
    }
    if breakdown.unknown_figures:
        document["unknown_values"] = dict(breakdown.unknown_figures)
    return document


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

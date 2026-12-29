from __future__ import annotations

import asyncio
import csv
import io
import json
from typing import Any

import pytest
from qbittorrentapi import (
    APIConnectionError,
    Forbidden403Error,
    InternalServerError500Error,
    NotFound404Error,
)
from typer.testing import CliRunner, Result

import qbit_ops.app_services as app_services
from qbit_core.errors import QbitAuthenticationError
from qbit_core.features import peers as peers_feature
from qbit_core.features.peers import PeerGrouping, collect_peer_breakdown
from qbit_core.shared.selection import SelectionRequest
from qbit_ops.cli import error_boundary
from qbit_ops.cli.app import app
from tests.support import FakeQbitClient, make_torrent

# Every form an address can take in a peer: the key, the fields, the name.
ADDRESS = "203.0.113.7"
ADDRESS_V6 = "2001:db8::7"
HOST_NAME = "peer.example.net"
PORT = 51413
# A piece of an address is one too.
SECRETS = (
    ADDRESS,
    "203.0.113",
    "203-0-113",
    "203%2E0",
    ADDRESS_V6,
    "2001:db",
    HOST_NAME,
    str(PORT),
)
# Client names a peer can write around an address, a port or a host name.
HOSTILE_NAMES = (
    f"Spy@{ADDRESS}:{PORT}",
    f"Spy [{ADDRESS_V6}]",
    f"[{ADDRESS_V6}]",
    "A" * 30 + ADDRESS,
    "Some Very Long Client Name Here (203.0.113.77)",
    "A" * 33 + "2001:db8:1:2:3:4:5:6",
    "203-0-113-7",
    "203%2E0%2E113%2E7",
    "203.0\u200b.113.7",
    "203\uff0e0\uff0e113\uff0e7",
    HOST_NAME,
    f"cli:{PORT}",
    "Unknown [2d5554333535]",
)


def _hash(number: int) -> str:
    return f"{number:040x}"


def _peer(
    client: str = "qBittorrent/5.0.1",
    *,
    country: str = "fr",
    flags: str = "D U H P",
    up: int = 0,
    down: int = 0,
) -> dict[str, Any]:
    return {
        "ip": ADDRESS,
        "port": PORT,
        "host_name": HOST_NAME,
        "client": client,
        "country_code": country,
        "flags": flags,
        "up_speed": up,
        "dl_speed": down,
    }


class _PeersClient(FakeQbitClient):
    """Answers as qBittorrent does: peers keyed by address, `show_flags`."""

    show_flags = True

    def sync_torrent_peers(self, torrent_hash: str) -> dict[str, Any]:
        answer = super().sync_torrent_peers(torrent_hash=torrent_hash)
        peers = {
            f"[{ADDRESS_V6}]:{PORT + index}": peer
            for index, peer in enumerate(answer["peers"].values())
        }
        return {"show_flags": self.show_flags, "peers": peers}


def _client(*peers_by_torrent: list[dict[str, Any]]) -> _PeersClient:
    client = _PeersClient(
        torrents=[
            make_torrent(
                hash=_hash(number), name=f"t{number}", upspeed=100 - number
            )
            for number in range(len(peers_by_torrent))
        ]
    )
    client.peers_by_hash = {
        _hash(number): peers for number, peers in enumerate(peers_by_torrent)
    }
    return client


def _run(
    client: FakeQbitClient, monkeypatch: pytest.MonkeyPatch, *arguments: str
) -> Result:
    monkeypatch.setattr(error_boundary, "create_qbit_client", lambda: client)
    return CliRunner().invoke(app, ["peers", *arguments])


def _document(
    client: FakeQbitClient, monkeypatch: pytest.MonkeyPatch, *arguments: str
) -> dict[str, Any]:
    result = _run(client, monkeypatch, "--format", "json", *arguments)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _mixed_client() -> _PeersClient:
    return _client(
        [
            _peer("qBittorrent/5.0.1", country="fr", flags="D H", up=10),
            _peer("qBittorrent 4.6.0", country="nl", flags="U X I", down=5),
            _peer("", country="", flags="D"),
        ],
        [_peer("Transmission 4.0.5", country="fr", flags="U I E", up=1)],
    )


@pytest.mark.parametrize(
    ("by", "groups", "unknown"),
    [
        ("country", {"FR": (2, 2), "NL": (1, 1)}, 1),
        ("client", {"qBittorrent": (2, 1), "Transmission": (1, 1)}, 1),
        (
            "source",
            {"dht": (1, 1), "peer_exchange": (1, 1), "incoming": (1, 1)},
            1,
        ),
    ],
)
def test_peers_are_grouped_and_the_unknown_kept_apart(
    monkeypatch: pytest.MonkeyPatch,
    by: str,
    groups: dict[str, tuple[int, int]],
    unknown: int,
) -> None:
    document = _document(_mixed_client(), monkeypatch, "--by", by)

    assert {
        group["name"]: (group["peers"], group["torrents"])
        for group in document["groups"]
    } == groups
    assert document["unknown"]["peers"] == unknown
    assert document["peers"] == 4


@pytest.mark.parametrize("by", list(PeerGrouping))
@pytest.mark.parametrize("output_format", ["table", "json", "jsonl", "csv"])
def test_no_output_carries_an_address(
    monkeypatch: pytest.MonkeyPatch, by: PeerGrouping, output_format: str
) -> None:
    # A client name is written by the peer itself: it can hold an address.
    # The last one is cut at what reads as a version, address included.
    names = (*HOSTILE_NAMES, f"Spy {ADDRESS}")
    client = _client([_peer(up=1), *(_peer(name) for name in names)])

    result = _run(
        client,
        monkeypatch,
        "--by",
        by.value,
        "--format",
        output_format,
    )

    assert result.exit_code == 0, result.output
    assert [secret for secret in SECRETS if secret in result.output] == []


def test_the_report_object_keeps_no_address() -> None:
    report = collect_peer_breakdown(
        _mixed_client(), SelectionRequest(), PeerGrouping.client
    )

    assert [secret for secret in SECRETS if secret in repr(report)] == []


@pytest.mark.parametrize(
    "error",
    [ConnectionError(f"{ADDRESS}:{PORT}"), RuntimeError(f"peer {ADDRESS}")],
)
def test_a_read_that_fails_is_counted_without_its_message(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    client = _client([_peer(up=1)], [_peer(up=1)], [_peer(up=1)])
    read = client.sync_torrent_peers

    def fail(*, torrent_hash: str) -> Any:
        if torrent_hash == _hash(1):
            raise error
        if torrent_hash == _hash(2):
            raise NotFound404Error("gone")
        return read(torrent_hash=torrent_hash)

    monkeypatch.setattr(client, "sync_torrent_peers", fail)

    result = _run(client, monkeypatch, "--format", "json")

    assert result.exit_code == 0, result.output
    torrents = json.loads(result.stdout)["torrents"]
    assert (torrents["read"], torrents["failed"], torrents["gone"]) == (1, 1, 1)
    assert result.stderr.count("torrent(s)") == 2
    assert [secret for secret in SECRETS if secret in result.output] == []


def _refused_login() -> Exception:
    """A refused login as the client raises it, mark included."""
    error = QbitAuthenticationError("refused")
    vars(error)["refused_login"] = True
    return error


def _failed_login() -> Exception:
    """A renewal answered 500, as the client raises it, mark included."""
    error = InternalServerError500Error("renewal")
    vars(error)["failed_login"] = True
    return error


@pytest.mark.parametrize(
    ("error", "stops"),
    [
        (APIConnectionError(f"{ADDRESS}:{PORT}"), True),
        (_refused_login(), True),
        (_failed_login(), True),
        (Forbidden403Error("refused"), False),
        (InternalServerError500Error("one torrent"), False),
    ],
)
def test_a_lost_or_refused_connection_stops_the_reading(
    monkeypatch: pytest.MonkeyPatch, error: Exception, stops: bool
) -> None:
    client = _client([_peer(up=1)], [_peer(up=1)], [_peer(up=1)])
    read = client.sync_torrent_peers
    asked: list[str] = []

    def fail(*, torrent_hash: str) -> Any:
        asked.append(torrent_hash)
        if torrent_hash == _hash(1):
            raise error
        return read(torrent_hash=torrent_hash)

    monkeypatch.setattr(client, "sync_torrent_peers", fail)

    result = _run(client, monkeypatch, "--format", "json")

    assert [secret for secret in SECRETS if secret in result.output] == []
    if stops:
        assert result.exit_code != 0
        assert result.stdout == ""
        assert asked == [_hash(0), _hash(1)]
    else:
        assert result.exit_code == 0, result.output
        torrents = json.loads(result.stdout)["torrents"]
        assert (torrents["read"], torrents["failed"]) == (2, 1)


def test_the_torrents_beyond_the_bound_are_said_on_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(*[[_peer()]] * (peers_feature.MAX_PEER_LOOKUPS + 1))
    for torrent in client.torrents:
        torrent["upspeed"] = 1

    result = _run(client, monkeypatch, "--format", "json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["torrents"]["unread"] == 1
    assert result.stderr.count("\n") == 1


def test_peers_nobody_could_read_are_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client([_peer(up=1)])
    client.peers_error = ConnectionError("refused")

    result = _run(client, monkeypatch, "--format", "json")

    assert result.exit_code != 0
    assert result.stdout == ""


@pytest.mark.parametrize(("gone", "failed"), [(1, 2), (2, 1)])
def test_a_torrent_gone_does_not_hide_that_none_was_read(
    monkeypatch: pytest.MonkeyPatch, gone: int, failed: int
) -> None:
    client = _client(*[[_peer(up=1)]] * (gone + failed))
    vanished = {_hash(number) for number in range(gone)}

    def fail(*, torrent_hash: str) -> Any:
        if torrent_hash in vanished:
            raise NotFound404Error("gone")
        raise InternalServerError500Error("one torrent")

    monkeypatch.setattr(client, "sync_torrent_peers", fail)

    result = _run(client, monkeypatch, "--format", "json")

    assert result.exit_code != 0
    assert result.stdout == ""


def test_torrents_all_gone_are_no_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client([_peer(up=1)])
    client.peers_error = NotFound404Error("gone")

    assert _document(client, monkeypatch)["torrents"]["gone"] == 1


@pytest.mark.parametrize("command", [("peers",), ("torrents", "stats")])
@pytest.mark.parametrize("output_format", ["table", "csv"])
def test_a_torrent_a_bound_cannot_judge_is_said(
    monkeypatch: pytest.MonkeyPatch,
    command: tuple[str, ...],
    output_format: str,
) -> None:
    client = _client([_peer()], [_peer()])
    monkeypatch.setattr(error_boundary, "create_qbit_client", lambda: client)
    arguments = [*command, "--ratio-max", "100", "--format", output_format]

    silent = CliRunner().invoke(app, arguments)
    client.torrents[1]["ratio"] = -1
    said = CliRunner().invoke(app, arguments)

    assert (silent.exit_code, said.exit_code) == (0, 0), said.output
    assert silent.stderr == ""
    assert said.stderr.count("\n") == 1
    assert "ratio" in said.stderr


def test_one_call_for_the_listing_and_one_per_torrent_exchanging() -> None:
    client = _client(*[[_peer()] for _ in range(5)])
    # Connected but moving nothing: not asked.
    client.torrents.append(make_torrent(hash=_hash(99), num_leechs=4))
    client.torrents.append(make_torrent(hash=_hash(98), dlspeed=1))

    report = collect_peer_breakdown(
        client, SelectionRequest(), PeerGrouping.country
    )

    assert [name for name, *_ in client.calls] == [
        "torrents_info",
        *["sync_torrent_peers"] * 6,
    ]
    assert report.torrents_selected == 7
    assert (report.torrents_exchanging, report.torrents_read) == (6, 6)


def test_the_fastest_are_read_and_the_rest_is_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client([_peer()], [_peer()], [_peer()])

    report = collect_peer_breakdown(
        client, SelectionRequest(), PeerGrouping.country, max_lookups=2
    )

    asked = [
        call[2]["torrent_hash"]
        for call in client.calls
        if call[0] == "sync_torrent_peers"
    ]
    assert asked == [_hash(0), _hash(1)]
    assert report.torrents_unread == 1

    monkeypatch.setattr(peers_feature, "MAX_PEER_LOOKUPS", 500)
    result = _run(client, monkeypatch, "--format", "json")
    assert json.loads(result.stdout)["torrents"]["unread"] == 0


@pytest.mark.parametrize(
    "arguments",
    [("--category", "films"), ("--hash", _hash(1))],
)
def test_a_selector_narrows_what_is_read(
    monkeypatch: pytest.MonkeyPatch, arguments: tuple[str, str]
) -> None:
    client = _client([_peer()], [_peer()])
    client.torrents[1]["category"] = "films"

    document = _document(client, monkeypatch, *arguments)

    assert document["torrents"]["selected"] == 1
    assert document["peers"] == 1


def test_an_unsafe_selector_is_refused_before_any_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client([_peer()])

    result = _run(client, monkeypatch, "--all", "--hash", _hash(0))

    assert result.exit_code != 0
    assert client.calls == []


@pytest.mark.parametrize("output_format", ["table", "json", "csv"])
def test_disabled_countries_are_said_once(
    monkeypatch: pytest.MonkeyPatch, output_format: str
) -> None:
    client = _client([_peer(country="")], [_peer(country="")])
    client.show_flags = False

    result = _run(client, monkeypatch, "--format", output_format)

    assert result.exit_code == 0, result.output
    assert result.stderr.count("\n") == 1


def test_resolved_countries_are_not_reported_as_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _run(_client([_peer(country="")]), monkeypatch)

    assert result.stderr == ""


@pytest.mark.parametrize(
    ("raw", "name"),
    [
        ("qBittorrent Enhanced/4.6.3.10", "qBittorrent Enhanced"),
        ("libtorrent (Rasterbar) 2.0.9", "libtorrent (Rasterbar)"),
        ("\u03bcTorrent 3.5.5", "\u03bcTorrent"),
        ("WebTorrent Desktop/0.24.0", "WebTorrent Desktop"),
        ("Free Download Manager 6.19", "Free Download Manager"),
        ("BT-Torrent 1.0", "BT-Torrent"),
        ("hk_penguin", "hk_penguin"),
        ("Spy 203.0.113.7", "Spy"),
        ("BitTorrent 7.10.5", "BitTorrent"),
        ("qBittorrent/5.0.0beta1", "qBittorrent"),
        ("qBittorrent v4.1.0", "qBittorrent"),
        ("Transmission 3.00", "Transmission"),
        ("Deluge/2.1.1 libtorrent/2.0.9", "Deluge"),
        ("libtorrent (Rakshasa) 0.13.8", "libtorrent (Rakshasa)"),
        ("µTorrent/3.5.5.46", "µTorrent"),
        ("aria2/1.36.0", "aria2"),
        ("Azureus 4", "Azureus"),
        ("  Tixati \t\n 2.89 ", "Tixati"),
        ("x" * 40, "x" * 40),
    ],
)
def test_a_client_is_named_by_its_software_bounded(raw: str, name: str) -> None:
    report = collect_peer_breakdown(
        _client([_peer(raw)]), SelectionRequest(), PeerGrouping.client
    )

    assert [group.name for group in report.groups] == [name]


@pytest.mark.parametrize(
    "raw",
    [
        *["", "   ", "Unknown", "unknown/1.0", "1.2.3.4", None, 7],
        *HOSTILE_NAMES,
        "x" * 41,
        "x" * 500,
        # Three digits, spaced or not.
        "203 0 113 7",
        "cli-51413",
        "ab1c2d3",
        # Invisible or full-width characters.
        "Trans\u200bmission",
        "Spy\u3164Spy",
        "Spy\u3000Spy",
        "Spy\u00a0Spy",
        "Spy\x1cSpy",
        "\uff33py",
        "Spy\uff12\uff10\uff13",
    ],
)
def test_a_client_name_of_another_form_is_unknown(raw: Any) -> None:
    report = collect_peer_breakdown(
        _client([_peer(raw)]), SelectionRequest(), PeerGrouping.client
    )

    assert report.groups == ()
    assert report.unknown is not None


@pytest.mark.parametrize(
    "answer",
    [{}, {"peers": None}, {"peers": []}, {"peers": {"a": "garbled"}}],
)
def test_a_garbled_answer_does_not_stop_the_report(
    monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    client = _client([_peer()])
    monkeypatch.setattr(client, "sync_torrent_peers", lambda **_: answer)

    report = collect_peer_breakdown(
        client, SelectionRequest(), PeerGrouping.source
    )

    assert report.groups == ()
    assert report.torrents_read == 1


def test_a_hostile_client_name_never_reaches_the_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client([_peer("[red]Evil\x1b]0;title\x07")])

    result = _run(client, monkeypatch, "--by", "client")

    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.stdout
    assert "Evil" not in result.stdout


def test_the_unknown_line_stands_last_in_csv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _run(
        _mixed_client(), monkeypatch, "--by", "client", "--format", "csv"
    )

    rows = list(csv.reader(io.StringIO(result.stdout)))
    assert [row[0] for row in rows] == [
        "client",
        "qBittorrent",
        "Transmission",
        "",
    ]


def test_nothing_exchanging_reads_no_peer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _PeersClient(torrents=[make_torrent(hash=_hash(0))])

    result = _run(client, monkeypatch)

    assert result.exit_code == 0, result.output
    assert [name for name, *_ in client.calls] == ["torrents_info"]


# --- The MCP tool -----------------------------------------------------------


def _mcp_server(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The server module with no client kept; the SDK is optional."""
    pytest.importorskip("mcp")
    import qbit_ops.mcp.server as module

    monkeypatch.setattr(module, "_cached_client", None)
    monkeypatch.setattr(module, "_refused_login", None)
    return module


def _ask(
    client: FakeQbitClient,
    monkeypatch: pytest.MonkeyPatch,
    arguments: dict[str, object],
) -> tuple[bool, str, Any]:
    """One call as an MCP client makes it, protocol included."""
    server = _mcp_server(monkeypatch).server
    monkeypatch.setattr(app_services, "create_qbit_client", lambda: client)
    from mcp import Client

    async def call() -> Any:
        async with Client(server) as session:
            return await session.call_tool("aggregate_peers", arguments)

    result = asyncio.run(call())
    text = " ".join(getattr(part, "text", "") for part in result.content)
    return result.is_error, text, result.structured_content


@pytest.mark.parametrize("by", list(PeerGrouping))
def test_the_mcp_tool_answers_with_the_command_report(
    monkeypatch: pytest.MonkeyPatch, by: PeerGrouping
) -> None:
    command = _document(_mixed_client(), monkeypatch, "--by", by.value)

    is_error, text, answer = _ask(_mixed_client(), monkeypatch, {"by": by})

    assert not is_error, text
    for name in ("by", "peers", "torrents", "groups", "unknown"):
        assert answer[name] == command[name]
    assert answer["groups_total"] == len(command["groups"])


@pytest.mark.parametrize("by", list(PeerGrouping))
def test_the_mcp_answer_carries_no_address(
    monkeypatch: pytest.MonkeyPatch, by: PeerGrouping
) -> None:
    client = _client([_peer(up=1), *(_peer(name) for name in HOSTILE_NAMES)])

    is_error, text, answer = _ask(client, monkeypatch, {"by": by})

    assert not is_error, text
    said = text + json.dumps(answer)
    assert [secret for secret in SECRETS if secret in said] == []


@pytest.mark.parametrize(("limit", "shown"), [(None, 20), (5, 5), (999, 50)])
def test_the_mcp_tool_caps_the_groups_and_counts_them_all(
    monkeypatch: pytest.MonkeyPatch, limit: int | None, shown: int
) -> None:
    client = _client([_peer(f"client-{chr(65 + n)}x") for n in range(26)])
    client.peers_by_hash[_hash(0)] += [
        _peer(f"other-{chr(65 + n)}x") for n in range(26)
    ]

    _, _, answer = _ask(client, monkeypatch, {"by": "client", "limit": limit})

    assert len(answer["groups"]) == shown
    assert answer["groups_total"] == 52
    assert answer["peers"] == 52


def test_the_mcp_tool_takes_the_filters_of_the_totals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _mcp_server(monkeypatch).server
    schemas = {
        tool.name: tool.input_schema["properties"]
        for tool in asyncio.run(server.list_tools())
    }
    own = dict(schemas["aggregate_peers"])
    del own["by"], own["limit"]

    assert own == schemas["aggregate_stats"]


def test_the_mcp_tool_narrows_to_its_filters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client([_peer()], [_peer()])
    client.torrents[1]["category"] = "films"

    _, _, answer = _ask(client, monkeypatch, {"category": "films"})

    assert answer["peers"] == 1


@pytest.mark.parametrize(
    "arguments", [{"by": ADDRESS}, {"state_group": "paused"}]
)
def test_the_mcp_tool_refuses_before_any_login(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, object]
) -> None:
    client = _client([_peer()])

    is_error, text, _ = _ask(client, monkeypatch, arguments)

    assert is_error
    assert ADDRESS not in text
    assert client.calls == []
    from qbit_ops.mcp import server

    assert server._cached_client is None, "refused before any login"

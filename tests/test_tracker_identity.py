"""The identity an announced address has, and typing it back.

A selection that deletes must never aim wider because the tool stopped
recognizing an address, or refused the identity it printed itself.
"""

import json

import pytest
from typer.testing import CliRunner

from qbit_core.features.trackers import (
    describe_tracker_url,
    tracker_host_or_none,
)
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from tests.support import FakeQbitClient, make_torrent

KEY = "UNMISTAKABLE-key"

#: The identity each authority has, written out: `None` when unreadable.
AUTHORITIES: dict[str, str | None] = {
    "host.example": "host.example",
    "host.example:": "host.example",
    "HOST.Example:8080": "host.example:8080",
    "host.example:443": "host.example:443",
    "host.example:0": "host.example:0",
    "host.example.": "host.example.",
    "tracker": "tracker",
    "bücher.example": "bücher.example",
    "xn--bcher-kva.example:": "xn--bcher-kva.example",
    "user@host.example": "host.example",
    "user:pw@host.example:": "host.example",
    "@host.example:6969": "host.example:6969",
    "192.0.2.1": "192.0.2.1",
    "192.0.2.1:": "192.0.2.1",
    "192.0.2.1:80": "192.0.2.1:80",
    "[::1]": "::1",
    "[::1]:": "::1",
    "[::1]:8080": "::1:8080",
    "user@[::1]:": "::1",
    "[2001:db8::5]": "2001:db8::5",
    "[2001:DB8::5]:8080": "2001:db8::5:8080",
    "[::ffff:192.0.2.1]": "::ffff:192.0.2.1",
    "[::ffff:192.0.2.1]:80": "::ffff:192.0.2.1:80",
    "[fe80::1%25eth0]": "fe80::1%25eth0",
    "host.example:abc": None,
    "host.example:99999": None,
    "[::1": None,
    "[::1]:abc": None,
    "2001:db8::5": None,
}
SCHEMES = ("http://", "https://", "udp://", "")
TAILS = ("", "/", "/announce", f"/announce?passkey={KEY}", f"?passkey={KEY}")

#: Addresses the parser reads no host in, which still write one.
WRITTEN_HOSTS = {
    "::1": "::1",
    "::1:8080": "::1:8080",
    "::1:": "::1:",
    "::ffff:192.0.2.1": "::ffff:192.0.2.1",
    "::1/announce": "::1",
    "http:/host.example/announce": "http",
    "host.example/announce?to=http://other.example": "host.example",
    "host.example:80/announce?to=http://other.example": "host.example:80",
    "host.example:/announce?to=http://other.example": "host.example:",
    # A double slash after the host is a path, not a scheme.
    "::1//announce": "::1",
    "::1//a?to=http://other.example": "::1",
    "::1:8080//announce": "::1:8080",
    "::ffff:192.0.2.1//announce": "::ffff:192.0.2.1",
    "fe80:://announce": "fe80::",
    # A first group that is not empty reads as a host and a port.
    "fe80::/announce": "fe80::",
    "2001:db8::5": "2001:db8::5",
    "2001:db8::5/announce": "2001:db8::5",
    "2001:db8::5:8080": "2001:db8::5:8080",
    "host.example//announce?to=http://other.example": "host.example",
    "HOST.Example:2710//announce#http://other.example": "host.example:2710",
    "192.0.2.1///announce/http://other.example": "192.0.2.1",
    "tracker//a?to=http://other.example": "tracker",
    "[::1]//announce?to=http://other.example": "[::1]",
}

#: No host to name: the text before the first `/` is not one.
NO_HOST = (
    f"?passkey={KEY}",
    f"#{KEY}",
    f"{KEY}@",
    f"http:///announce/{KEY}",
    f"HTTP:///announce/{KEY}",
    ":80",
    "http://:80/announce",
    "http://::1/announce",
    "udp://::1:8080",
    f"{KEY}@::1",
    f"::1?passkey={KEY}",
    "::1:99999",
    "/announce",
    "//host.example/announce",
)


def _assert_identity(url: str, identity: str | None) -> None:
    assert tracker_host_or_none(url) == identity, url
    assert describe_tracker_url(url).identity == (identity or "unknown"), url


@pytest.mark.parametrize("authority", AUTHORITIES)
def test_an_announced_address_keeps_its_identity(authority: str) -> None:
    for scheme in SCHEMES:
        for tail in TAILS:
            expected = AUTHORITIES[authority]
            # Alone, an unbracketed IPv6 address reads as it is written.
            alone = not scheme and not tail.startswith("?")
            if authority == "2001:db8::5" and alone:
                expected = authority
            _assert_identity(f"{scheme}{authority}{tail}", expected)


@pytest.mark.parametrize("url", WRITTEN_HOSTS)
def test_an_address_the_parser_misses_keeps_its_identity(url: str) -> None:
    _assert_identity(url, WRITTEN_HOSTS[url])


@pytest.mark.parametrize("url", NO_HOST)
def test_an_address_with_no_host_is_unknown(url: str) -> None:
    _assert_identity(url, None)


#: Announced addresses, one per shape of identity the tool prints.
ROUND_TRIPS = [
    *(
        f"http://{authority}/announce"
        for authority, identity in AUTHORITIES.items()
        if identity is not None
    ),
    "::1",
    "::1:8080",
    "::ffff:192.0.2.1",
    "host.example/announce?to=http://other.example",
    "::1//announce",
    "::ffff:192.0.2.1//announce",
    "fe80:://announce",
    "fe80::/announce",
    "2001:db8::5",
    "2001:db8::5/announce",
    "[::1]/announce",
    "host.example//announce?to=http://other.example",
    "host.example:2710//announce?to=http://other.example",
]

ANNOUNCING = "a" * 40
BYSTANDER = "b" * 40


def _library(url: str) -> FakeQbitClient:
    return FakeQbitClient(
        torrents=[
            make_torrent(hash=ANNOUNCING, name="announcing", category="c"),
            make_torrent(hash=BYSTANDER, name="bystander", category="c"),
        ],
        trackers_by_hash={
            ANNOUNCING: [{"url": url, "status": 2, "msg": ""}],
            BYSTANDER: [
                {
                    "url": "http://other.example/announce",
                    "status": 2,
                    "msg": "",
                }
            ],
        },
    )


def _spellings(identity: str, url: str) -> list[str]:
    """The identity as printed, and in brackets when it is IPv6."""
    if identity.count(":") < 2:
        return [identity]
    address, _, port = identity.rpartition(":")
    with_port = f"]:{port}" in url or url == "::1:8080"
    return [identity, f"[{address}]:{port}" if with_port else f"[{identity}]"]


@pytest.mark.parametrize("url", ROUND_TRIPS)
def test_a_printed_identity_typed_back_aims_at_its_torrent(
    runner: CliRunner, configure_qbit_backend, url: str
) -> None:
    def run(*argv: str) -> tuple[FakeQbitClient, dict]:
        client = _library(url)
        configure_qbit_backend(client=client)
        result = runner.invoke(app, [*argv, "--format", "json"])
        assert result.exit_code == ExitCode.SUCCESS, (argv, result.output)
        return client, json.loads(result.stdout)

    _, inventory = run("trackers", "list")
    (identity,) = {row["identity"] for row in inventory["trackers"]} - {
        "other.example"
    }
    _, inspected = run("torrents", "inspect", "--hash", ANNOUNCING)
    assert identity in json.dumps(inspected, ensure_ascii=False)

    for typed in _spellings(identity, url):
        _, listed = run("torrents", "list", "--tracker", typed)
        assert [row["hash"] for row in listed["torrents"]] == [ANNOUNCING]

        _, usage = run("trackers", "inspect", "--tracker", typed)
        assert [row["hash"] for row in usage["torrents"]] == [ANNOUNCING]

        client, _ = run(
            "torrents",
            "delete",
            "--category",
            "c",
            "--exclude-tracker",
            typed,
            "--no-dry-run",
            "--yes",
        )
        assert client.deleted_hashes == [([BYSTANDER], False)], typed

        client, _ = run(
            "torrents",
            "delete",
            "--category",
            "c",
            "--tracker",
            typed,
            "--no-dry-run",
            "--yes",
        )
        assert client.deleted_hashes == [([ANNOUNCING], False)], typed

        client = _library(url)
        configure_qbit_backend(client=client)
        removed = runner.invoke(
            app,
            [
                "trackers",
                "remove",
                "--tracker",
                typed,
                "--no-dry-run",
                "--yes",
            ],
        )
        assert removed.exit_code == ExitCode.SUCCESS, removed.output
        assert client.removed_trackers == [(ANNOUNCING, [url])], typed


@pytest.mark.parametrize(
    ("url", "typed"),
    [
        ("::1//announce", "::1"),
        ("host.example//announce?to=http://other.example", "host.example"),
    ],
)
def test_a_double_slash_after_the_host_still_spares_its_torrent(
    runner: CliRunner, configure_qbit_backend, url: str, typed: str
) -> None:
    client = _library(url)
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        [
            "torrents",
            "delete",
            "--category",
            "c",
            "--exclude-tracker",
            typed,
            "--no-dry-run",
            "--yes",
        ],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert client.deleted_hashes == [([BYSTANDER], False)]


@pytest.mark.parametrize("source", ["2001:db8::5", "::1:8080", "[::1]:8080"])
def test_the_confirmation_names_an_ipv6_source(
    runner: CliRunner,
    configure_qbit_backend,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    address = "2001:db8::5" if "db8" in source else "::1]:8080"
    url = f"http://[{address}]/a" if "db8" in source else f"http://[{address}/a"
    client = _library(url)
    configure_qbit_backend(client=client)
    monkeypatch.setattr(
        "qbit_ops.cli.rendering.is_interactive_terminal", lambda: True
    )

    result = runner.invoke(
        app,
        ["trackers", "remove", "--tracker", source, "--no-dry-run"],
        input="n\n",
    )

    assert "Remove tracker" in result.output, result.output
    assert client.removed_trackers == []


def test_inspect_still_takes_a_peer_discovery_marker(
    runner: CliRunner, configure_qbit_backend
) -> None:
    configure_qbit_backend(client=_library("** [DHT] **"))

    result = runner.invoke(
        app,
        [
            "trackers",
            "inspect",
            "--tracker",
            "** [DHT] **",
            "--format",
            "json",
        ],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    usage = json.loads(result.stdout)
    assert [row["hash"] for row in usage["torrents"]] == [ANNOUNCING]

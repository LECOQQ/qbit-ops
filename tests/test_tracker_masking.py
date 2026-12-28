"""Hide more forms of a tracker key."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.features.torrents import build_torrent_filter, select_torrents
from qbit_core.features.trackers import (
    describe_tracker_url,
    export_tracker_state,
    has_tracker_host,
    inspect_tracker,
    normalize_tracker_host,
    plan_tracker_replacement,
    sanitize_tracker_text,
    tracker_host_or_none,
)
from qbit_core.shared.inspection import select_and_inspect
from qbit_core.shared.selection import SelectionRequest
from qbit_ops.cli.app import app
from qbit_ops.mcp import tracker_change
from tests.support import FakeQbitClient, make_torrent

FAKE_KEY = "UNMISTAKABLE-FAKE-KEY-0000"


@pytest.mark.parametrize(
    "address",
    [
        "{k}",
        "{k}/announce",
        "{k}/announce.php?x=1",
        "{k}:",
        "{k}./announce",
        "{k}/a://b",
        "host.example;{k}",
        "host.example;{k}/announce",
        "host.example\\{k}",
        "host.example;{k}:80",
        "host.example,{k}",
        "host.example|{k}",
        "host.example {k}",
        "passkey={k}",
        "https://host.example;{k}/announce",
        "https://host.example\\{k}",
        "udp://host.example&{k}:80",
        "host.example\t{k}",
        "host.example\n{k}/announce",
        "host.example\r{k}",
        "https://host.example\t{k}/announce",
        "https://host.example\n{k}",
        "ht\ttps://host.example\t{k}",
        ".{k}/announce",
        "..{k}",
        "host.example%2F{k}",
        "host.example%3B{k}",
        "host.example\u200b{k}",
        "host.example\u3000{k}",
        "host.example\uff1b{k}",
        "".join(f"%{ord(character):02X}" for character in FAKE_KEY),
    ],
)
def test_shown_addresses_hide_more_forms_of_a_tracker_key(
    address: str,
) -> None:
    url = address.format(k=FAKE_KEY)
    described = describe_tracker_url(url)

    assert tracker_host_or_none(url) is None
    assert (described.identity, described.host, described.port) == (
        "unknown",
        None,
        None,
    )
    assert FAKE_KEY.lower() not in repr(described).lower()


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("https://tracker.example/announce", "tracker.example"),
        ("HTTPS://Tracker.Example:443/x", "tracker.example:443"),
        ("udp://tracker.example:6969", "tracker.example:6969"),
        ("tracker.example", "tracker.example"),
        ("tracker.example./announce", "tracker.example."),
        ("tracker.example/announce", "tracker.example"),
        ("opentracker:6969/announce", "opentracker:6969"),
        ("http://opentracker/announce", "opentracker"),
        ("http://localhost:9000/announce", "localhost:9000"),
        ("http://my_tracker-2.example", "my_tracker-2.example"),
        ("192.0.2.1/announce", "192.0.2.1"),
        ("http://[::1]:80/announce", "::1:80"),
        ("[::1]/announce", "::1"),
        ("http://[fe80::1%25eth0]:80", "fe80::1%25eth0:80"),
        ("https://xn--e1afmkfd.example", "xn--e1afmkfd.example"),
        ("https://münchen.example", "münchen.example"),
        ("https://उदाहरण.example", "उदाहरण.example"),
        ("tracker", "tracker"),
        ("lantracker/announce", "lantracker"),
        ("[::1]//announce?to=http://other.example", "[::1]"),
        ("::1:", "::1:"),
        ("http:/host.example/announce", "http"),
        ("https://m%C3%BCnchen.example", "m%c3%bcnchen.example"),
        ("https://例え。jp", "例え。jp"),
        ("https://نامه\u200cای.example", "نامه\u200cای.example"),
        ("https://$(id)/announce", "$(id)"),
        ("host.example;x/announce", "host.example;x"),
    ],
)
def test_ordinary_addresses_stay_readable(url: str, shown: str) -> None:
    assert tracker_host_or_none(url) == shown
    assert describe_tracker_url(url).identity == shown


@pytest.mark.parametrize(
    ("word", "shown"),
    [
        ("unmistake01", True),
        ("unmistaken01", False),
        ("unmis-take_01", True),
        ("unmistakablyunmistakabl", True),
        ("unmistakablyunmistakable", False),
    ],
)
def test_only_what_is_shaped_like_a_key_is_hidden(
    word: str, shown: bool
) -> None:
    for host in (word, f"host.example;{word}"):
        assert tracker_host_or_none(f"{host}/announce") == (
            host if shown else None
        )
    assert tracker_host_or_none(f"https://{word}/announce") == word


@pytest.mark.parametrize(
    "url",
    [
        "{k}:/a://b",
        "{k}://host.example/announce",
    ],
)
def test_the_shown_scheme_hides_a_tracker_key(url: str) -> None:
    described = describe_tracker_url(url.format(k=FAKE_KEY))

    assert described.scheme is None
    assert FAKE_KEY.lower() not in repr(described).lower()


def _unregistered(url: str) -> list[dict[str, Any]]:
    return [{"url": url, "status": 4, "msg": "Unregistered torrent"}]


def _client(url: str) -> Any:
    return FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, name="One")],
        trackers_by_hash={"a" * 40: _unregistered(url)},
    )


def _report(
    runner: CliRunner, *command: str, output: str = "json"
) -> tuple[int, str]:
    result = runner.invoke(app, [*command, "--format", output])
    return result.exit_code, result.stdout


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("https://tracker.example/announce", "tracker.example"),
        ("lantracker/announce", "lantracker"),
        ("host.example;x/announce", "host.example;x"),
        ("https://host.example;x/announce", "host.example;x"),
        ("https://m%C3%BCnchen.example/announce", "m%c3%bcnchen.example"),
        ("{k}/announce", "unknown"),
        ("host.example;{k}/announce", "unknown"),
        ("https://host.example;{k}/announce", "unknown"),
        ("host.example\t{k}/announce", "unknown"),
    ],
)
def test_selections_keep_their_matches(
    url: str,
    shown: str,
    runner: CliRunner,
    configure_qbit_backend: Callable[..., None],
) -> None:
    url = url.format(k=FAKE_KEY)
    host = normalize_tracker_host(url)
    client = _client(url)

    assert has_tracker_host([url], host)
    for unregistered in (False, True):
        chosen, _ = select_torrents(
            client,
            build_torrent_filter(trackers=[host], unregistered=unregistered),
        )
        assert [torrent.name for torrent in chosen.matched] == ["One"]
    left, _ = select_torrents(
        client, build_torrent_filter(trackers_excluded=[host])
    )
    assert list(left.matched) == []
    assert inspect_tracker(client, host)["matched_tracker"] == 1
    plan = plan_tracker_replacement(
        select_and_inspect(client, SelectionRequest()),
        host,
        "https://new.example/announce",
    )
    assert len(plan.changes) == 1
    assert tracker_change.prepare(client, host)["torrents"] == 1

    configure_qbit_backend(client=client)
    code, out = _report(runner, "trackers", "status", "--tracker", host)
    assert code == 2
    (row,) = json.loads(out)["trackers"]
    assert (row["identity"], row["unregistered_count"]) == (shown, 1)

    _, out = _report(runner, "trackers", "list", "--tracker", host)
    assert [row["identity"] for row in json.loads(out)["trackers"]] == [shown]

    code, out = _report(runner, "explain", "tracker", "--tracker", host)
    explained = json.loads(out)
    assert (code, explained["target_identity"]) == (2, shown)
    commands = [
        command
        for finding in explained["findings"]
        for command in finding["next_commands"]
    ]
    assert not any("unknown" in command for command in commands)

    exported = export_tracker_state(client)
    assert exported["summary"]["unique_trackers"] == 1
    assert exported["torrents"][0]["normalized_trackers"] == [shown]


def test_hidden_trackers_keep_a_row_each(
    runner: CliRunner, configure_qbit_backend: Callable[..., None]
) -> None:
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[
                make_torrent(hash="a" * 40, name="One"),
                make_torrent(hash="b" * 40, name="Two"),
            ],
            trackers_by_hash={
                "a" * 40: _unregistered(f"{FAKE_KEY}1/announce"),
                "b" * 40: _unregistered(f"{FAKE_KEY}2/announce"),
            },
        )
    )

    _, out = _report(runner, "trackers", "status")
    rows = json.loads(out)["trackers"]
    assert [
        (row["identity"], row["torrent_count"], row["unregistered_count"])
        for row in rows
    ] == [("unknown", 1, 1)] * 2
    assert FAKE_KEY.lower() not in out.lower()

    _, out = _report(runner, "trackers", "list")
    rows = json.loads(out)["trackers"]
    assert [(row["identity"], row["torrent_count"]) for row in rows] == [
        ("unknown", 1)
    ] * 2
    assert FAKE_KEY.lower() not in out.lower()

    _, out = _report(runner, "trackers", "export")
    assert json.loads(out)["summary"]["unique_trackers"] == 2
    assert FAKE_KEY.lower() not in out.lower()


@pytest.mark.parametrize(
    "written",
    [
        "rsskey={k}",
        "RSSKey: {k}",
        "rss_key is {k}",
        '"rsskey": "{k}"',
        "Movie rsskey = {k}",
        "see &rsskey={k}",
        "rss-key={k}",
        "RSS-Key: {k}",
        "rsskey%3D{k}",
        "rsskey%3d{k}",
    ],
)
def test_hides_more_forms_of_a_tracker_key(written: str) -> None:
    assert FAKE_KEY not in sanitize_tracker_text(written.format(k=FAKE_KEY))


@pytest.mark.parametrize(
    "text",
    [
        "rsskey is invalid",
        "Invalid rsskey: expired",
        "rsskey=1",
        "press key: F1234567890",
        "Missrsskey notes",
        "rss-key is invalid",
        "rsskey%3D1",
    ],
)
def test_ordinary_text_stays_readable(text: str) -> None:
    assert sanitize_tracker_text(text) == text

"""Hide more forms of a tracker key."""

from __future__ import annotations

from typing import Any

import pytest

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
    ],
)
def test_ordinary_addresses_stay_readable(url: str, shown: str) -> None:
    assert tracker_host_or_none(url) == shown
    assert describe_tracker_url(url).identity == shown


ODD_ADDRESSES = ["lantracker/announce", "host.example;x/announce"]


def _client(url: str) -> Any:
    return FakeQbitClient(
        torrents=[make_torrent(hash="a" * 40, name="One")],
        trackers_by_hash={
            "a" * 40: [{"url": url, "status": 4, "msg": "Unregistered torrent"}]
        },
    )


@pytest.mark.parametrize("url", ODD_ADDRESSES)
def test_selections_keep_their_matches(url: str) -> None:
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
    assert export_tracker_state(client)["summary"]["unique_trackers"] == 0


@pytest.mark.parametrize(
    "written",
    [
        "rsskey={k}",
        "RSSKey: {k}",
        "rss_key is {k}",
        '"rsskey": "{k}"',
        "Movie rsskey = {k}",
        "see &rsskey={k}",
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
    ],
)
def test_ordinary_text_stays_readable(text: str) -> None:
    assert sanitize_tracker_text(text) == text

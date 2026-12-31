"""Hide more forms of a tracker key."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.features.backup import (
    BackupRestoreCategoryChange,
    BackupRestoreFailure,
    BackupRestorePlan,
    BackupRestoreResult,
    BackupRestoreTagChange,
    diff_backup_exports,
    redact_backup_diff,
)
from qbit_core.features.history import HistoryEvent
from qbit_core.features.torrent_import import parse_add_source
from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
    BulkTorrentChange,
    build_torrent_filter,
    select_torrents,
)
from qbit_core.features.trackers import (
    describe_tracker_url,
    export_tracker_state,
    has_tracker_host,
    inspect_tracker,
    normalize_tracker_host,
    plan_tracker_replacement,
    sanitize_tracker_text,
    shown_name,
    tracker_host_or_none,
    without_keys,
)
from qbit_core.features.undo import is_recordable_tracker
from qbit_core.shared.inspection import select_and_inspect
from qbit_core.shared.selection import SelectionRequest
from qbit_ops.cli import rendering
from qbit_ops.cli.app import app
from qbit_ops.mcp import tracker_change
from tests.support import FakeQbitClient, make_interactive, make_torrent

FAKE_KEY = "UNMISTAKABLE-FAKE-KEY-0000"
OTHER_KEY = "UNMISTAKABLE-FAKE-KEY-1111"
PLAIN = "https://tracker.example/announce"
HIDDEN = f"https://host.example;{FAKE_KEY}/announce"
OTHER_HIDDEN = f"https://other.example;{OTHER_KEY}/announce"
SHOWN = "https://host.example/announce"
OTHER_SHOWN = "https://other.example/announce"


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


def _explained(
    runner: CliRunner,
    configure_qbit_backend: Callable[..., None],
    urls: list[str],
    state: str,
) -> tuple[int, list[str], list[str]]:
    down = [{"url": url, "status": 4, "msg": "down"} for url in urls]
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash="a" * 40, name="One", state=state)],
            trackers_by_hash={"a" * 40: down},
        )
    )
    _, inspected = _report(runner, "torrents", "inspect", "--hash", "a" * 40)
    code, out = _report(runner, "explain", "torrent", "--hash", "a" * 40)
    assert "unmistakable" not in (inspected + out).lower()
    findings = json.loads(out)["findings"]
    return (
        code,
        [finding["explanation"] for finding in findings],
        [
            command
            for finding in findings
            for command in finding["next_commands"]
        ],
    )


@pytest.mark.parametrize("state", ["stalledUP", "stalledDL", "metaDL"])
@pytest.mark.parametrize(
    ("urls", "plain", "unnamed"),
    [
        ([HIDDEN], [SHOWN], ["host.example"]),
        (
            [HIDDEN, OTHER_HIDDEN],
            [SHOWN, OTHER_SHOWN],
            ["host.example", "other.example"],
        ),
        (
            [HIDDEN, OTHER_HIDDEN, PLAIN],
            [SHOWN, OTHER_SHOWN, PLAIN],
            ["host.example", "other.example"],
        ),
        ([HIDDEN, f"{HIDDEN}2"], [SHOWN, f"{SHOWN}2"], ["host.example"]),
        ([f"{FAKE_KEY}://host.example/a"], [SHOWN], []),
        ([f"{FAKE_KEY}://host.example/a", PLAIN], [SHOWN, PLAIN], []),
    ],
)
def test_explain_reads_a_hidden_tracker_like_any_other(
    urls: list[str],
    plain: list[str],
    unnamed: list[str],
    state: str,
    runner: CliRunner,
    configure_qbit_backend: Callable[..., None],
) -> None:
    code, explanations, commands = _explained(
        runner, configure_qbit_backend, plain, state
    )
    for host in unnamed:
        explanations = [text.replace(host, "unknown") for text in explanations]
        commands = [command for command in commands if host not in command]

    assert _explained(runner, configure_qbit_backend, urls, state) == (
        code,
        explanations,
        commands,
    )


def test_the_redacted_diff_keeps_an_entry_per_hidden_tracker() -> None:
    def export(urls: list[str], usage: dict[str, int]) -> dict[str, Any]:
        torrent = {"hash": "a", "name": "One", "normalized_trackers": urls}
        return {"torrents": [torrent], "tracker_usage": usage}

    report = diff_backup_exports(
        export([PLAIN], {HIDDEN: 2, OTHER_HIDDEN: 3}),
        export([PLAIN, HIDDEN, OTHER_HIDDEN], {HIDDEN: 3, OTHER_HIDDEN: 2}),
    )
    redacted = redact_backup_diff(report)

    (changed,) = redacted["changed_torrents"]
    assert changed["normalized_trackers"]["added"] == ["unknown"] * 2
    assert redacted["tracker_usage"]["changed"] == [
        {"tracker": "unknown", "baseline": 2, "target": 3},
        {"tracker": "unknown", "baseline": 3, "target": 2},
    ]
    assert "unmistakable" not in json.dumps(redacted).lower()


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
        "apikey={k}",
        "API_KEY: {k}",
        "api-key is {k}",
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
        "The API key is invalid2",
        "api_key is missing",
        "apikey=1",
    ],
)
def test_ordinary_text_stays_readable(text: str) -> None:
    assert sanitize_tracker_text(text) == text


#: Shaped like the key of an ordinary tracker: letters and digits mixed.
HEX_KEY = "0a1b2c3d" * 4
KEYED_HOST = f"{HEX_KEY}.alpha.example"
NAMES = Path(__file__).parent / "fixtures" / "ordinary_torrent_names.txt"


@pytest.mark.parametrize(
    "host",
    [
        f"{'a2b3c4d5' * 6}qrst.b32.i2p",
        f"{'a2b3c4d5' * 7}.onion:80",
        "news-tracker.example:6969",
    ],
)
def test_a_host_without_a_key_stays_whole(host: str) -> None:
    assert without_keys(host) == host
    assert without_keys(f"{HEX_KEY}.{host}") == f"<key>.{host}"


def _shown_by_each_reader(host: str) -> tuple[bool, bool, bool, bool]:
    """Whether a page, `torrents add`, an MCP argument and the journal each
    take `host` for the name of a host."""
    source = parse_add_source(f"https://{host}/a.torrent")
    try:
        taken = tracker_change.check_host(host, "tracker") == host
    except ValueError:
        taken = False
    return (
        without_keys(host) == host,
        source.host == host,
        taken,
        is_recordable_tracker(f"https://{host}/announce"),
    )


@pytest.mark.parametrize(
    "host",
    [
        "torrent-archive-2024.example",
        "open-tracker-01.example",
        "the-old-tracker-of-free-software-images.example",
        "tracker2.example",
    ],
)
def test_every_reader_takes_an_ordinary_host_for_one(host: str) -> None:
    assert _shown_by_each_reader(host) == (True, True, True, True)


@pytest.mark.parametrize(
    "label",
    [
        HEX_KEY,
        "0a1b2c3d4e5f6a7b",
        "0a1b2c3d-4e5f-6a7b-8c9d-0e1f2a3b4c5d",
        "abcdefgh" * 4,
    ],
)
def test_every_reader_takes_a_key_in_a_host_for_one(label: str) -> None:
    host = f"{label}.tracker.example"

    assert _shown_by_each_reader(host) == (False, False, False, False)


@pytest.mark.parametrize("label", ["a1b2c3d4e5f6", "a1b2-c3d4-e5f6"])
def test_an_address_hides_a_shorter_key_than_a_page_does(
    label: str,
) -> None:
    host = f"{label}.tracker.example"

    assert _shown_by_each_reader(host) == (True, False, True, False)


@pytest.mark.parametrize(
    "said", ["Filter: tracker=", "Remove tracker ", "Replace "]
)
def test_no_question_nor_filter_shows_an_announce_key(
    said: str,
    runner: CliRunner,
    configure_qbit_backend: Callable[..., None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_interactive(monkeypatch)
    url = f"https://{KEYED_HOST}/announce"
    configure_qbit_backend(
        client=FakeQbitClient(
            torrents=[make_torrent(hash="a" * 40, tracker=url)],
            trackers_by_hash={"a" * 40: [{"url": url, "status": 2}]},
        )
    )
    command = {
        "Filter": ["torrents", "list", "--tracker", KEYED_HOST],
        "Remove": ["trackers", "remove", "--tracker", KEYED_HOST],
        "Replace": [
            "trackers",
            "replace",
            "--source",
            KEYED_HOST,
            "--target",
            PLAIN,
        ],
    }[said.split()[0].strip(":")]
    if said.startswith("R"):
        command.append("--no-dry-run")

    result = runner.invoke(app, command, input="n\n")

    assert f"{said}<key>.alpha.example" in " ".join(result.output.split())
    assert HEX_KEY not in result.output


def test_no_ordinary_torrent_name_is_hidden() -> None:
    names = NAMES.read_text(encoding="utf-8").splitlines()

    assert len(names) > 150
    assert [name for name in names if shown_name(name) != name] == []


@pytest.mark.parametrize(
    "name",
    [
        "https://tracker.example/{k}/announce",
        "https://tracker.example/announce?passkey={k}",
        "https://tracker.example/announce.php?pid={s}",
        "https://tracker.example/{s}",
        "udp://tracker.example:6969/{k}",
        "https://{k}.tracker.example/announce",
        "https://{k}.tracker.example",
        "https://user:{s}@tracker.example/announce",
        "https%3A%2F%2Ftracker.example%2F{s}%2Fannounce",
        "tracker.example/{k}/announce",
        "tracker.example:2710/{k}/announce",
        "tracker.example/announce?key={s}",
        "tracker.example/{k}",
        "lantracker/{s}/announce",
        "[2001:db8::1]:80/{k}/announce",
        "https://[2001:db8::1]:80/{k}/announce",
        "user:{s}@tracker.example/announce",
        "Example [https://tracker.example/{k}/announce]",
        "[https://site.example]tracker.example/{k}/announce",
        "Example passkey={s}",
        "Example [passkey:{s}]",
        "Example.passkey={k}.mkv",
        "Example passkey: {k}",
        "Example passkey {k}",
        "Example passkey is {k}",
        "Example passkey: {u}",
        "Example passkey: {s}-e5f6a7b8_c9d0e1f2",
        "Example passkey: {s}f6",
        "Example passkey: 01234567890123456789012345678901",
        "https://site.example/title/{s}",
        "https://site.example|https://tracker.example/{s}/announce",
        "Example authkey={s}",
        "Example torrent_pass={k}",
        "Example rss-key: {k}",
        "Example apikey={s}",
        'Example "api_key": "{k}"',
        "Example apikey%3D{k}",
    ],
)
def test_a_name_that_holds_an_announce_key_is_hidden(name: str) -> None:
    uuid = "5f2b51ca-2dd9-4b9e-8f0a-3c0f5e1d2a77"
    name = name.format(k=HEX_KEY, s="a1b2c3d4e5", u=uuid)

    assert shown_name(name) == "<redacted>"


def _keyed_client(name: str, url: str) -> Any:
    hashes = ("a" * 40, "a" * 39 + "c", "b" * 40)
    return FakeQbitClient(
        torrents=[
            make_torrent(
                hash=each,
                name=name,
                category=name,
                tags=name,
                state="stalledUP",
                tracker=url,
                save_path="/data",
                content_path="/data/one",
            )
            for each in hashes
        ],
        trackers_by_hash={each: _unregistered(url) for each in hashes},
    )


@pytest.mark.parametrize(
    "command",
    [
        ["torrents", "list"],
        ["torrents", "list", "--format", "lines"],
        ["torrents", "search", "one"],
        ["torrents", "categories"],
        ["torrents", "inspect", "--hash", "a" * 40],
        ["torrents", "inspect", "--hash", "a" * 12],
        ["torrents", "pause", "--all", "--verbose"],
        ["torrents", "delete", "--all"],
        ["torrents", "delete", "--hash", "b" * 40, "--with-data"],
        ["explain", "torrent", "--hash", "a" * 40],
        ["explain", "tracker", "--tracker", KEYED_HOST],
        ["trackers", "list"],
        ["trackers", "status", "--verbose"],
        ["trackers", "inspect", "--tracker", KEYED_HOST],
        ["trackers", "remove", "--tracker", KEYED_HOST, "--verbose"],
    ],
    ids=" ".join,
)
def test_no_table_shows_an_announce_key(
    command: list[str],
    runner: CliRunner,
    configure_qbit_backend: Callable[..., None],
) -> None:
    name = f"One passkey={HEX_KEY}"
    configure_qbit_backend(
        client=_keyed_client(name, f"https://{KEYED_HOST}/announce")
    )

    result = runner.invoke(app, command, env={"COLUMNS": "250"})

    assert HEX_KEY[:8] not in result.output
    assert "<redacted>" in result.output or "<key>.alpha" in result.output


@pytest.mark.parametrize("output", ["json", "csv"])
def test_the_machine_formats_keep_names_and_hosts(
    output: str,
    runner: CliRunner,
    configure_qbit_backend: Callable[..., None],
) -> None:
    name = f"One passkey={HEX_KEY}"
    configure_qbit_backend(
        client=_keyed_client(name, f"https://{KEYED_HOST}/announce")
    )

    _, torrents = _report(runner, "torrents", "list", output=output)
    _, trackers = _report(runner, "trackers", "list", output=output)

    assert name in torrents
    assert KEYED_HOST in trackers


def test_a_failed_restore_names_no_announce_key(
    capsys: pytest.CaptureFixture[str],
) -> None:
    failure = BackupRestoreFailure(
        "a" * 40, f"One passkey={HEX_KEY}", "set_category", "refused"
    )

    rendering.print_backup_restore_failures(
        BackupRestoreResult((), 0, 0, 0, failures=(failure,))
    )

    said = capsys.readouterr().err
    assert HEX_KEY[:8] not in said
    assert "set_category <redacted> aaaa" in said


def test_no_line_nor_cell_of_a_report_holds_an_announce_key(
    capsys: pytest.CaptureFixture[str],
) -> None:
    name = f"One passkey={HEX_KEY}"
    plan = BulkTorrentActionPlan(
        action="delete",
        torrent_hash=None,
        select_all=True,
        filters=build_torrent_filter(),
        scanned=1,
        matched=1,
        changes=(),
        skipped=(),
        left_out_by_links=(BulkTorrentChange(hash="a" * 40, name=name),),
    )

    rendering._print_left_out_by_links(plan)
    columns = ["Trackers Added", "Trackers Removed"]
    rendering.print_table("Diff", columns, [[[KEYED_HOST], [KEYED_HOST]]])
    rendering.print_table("Diff", ["Baseline", "Target"], [[name, name]])
    columns = ["Tags Added", "Tags Removed"]
    rendering.print_table("Diff", columns, [[[name], [name]]])
    restored = BackupRestorePlan(
        matched=1,
        unmatched_hashes=(),
        categories_to_create=(),
        category_changes=(BackupRestoreCategoryChange("a" * 40, "One", name),),
        tag_changes=(BackupRestoreTagChange("a" * 40, "One", (name,)),),
        tracker_changes=(),
    )
    rendering.print_backup_restore_details(restored, applied=False)
    said = capsys.readouterr().out
    for kind, subject in (("arrived", name), ("tracker_silent", KEYED_HOST)):
        event = HistoryEvent(at=0, kind=kind, subject=subject)
        said += rendering._describe_history_event(event)

    assert HEX_KEY[:8] not in said
    assert said.count("<redacted>") == 8
    assert said.count("<key>.alpha") == 3


def test_explain_gives_no_command_with_an_announce_key(
    runner: CliRunner, configure_qbit_backend: Callable[..., None]
) -> None:
    for host, shown in ((KEYED_HOST, False), ("alpha.example", True)):
        configure_qbit_backend(
            client=_keyed_client("One", f"https://{host}/announce")
        )
        result = runner.invoke(app, ["explain", "tracker", "--tracker", host])
        assert ("--tracker" in result.output) is shown

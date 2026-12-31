"""Test the warning `trackers replace` gives before a tracker key is lost."""

import pytest
from typer.testing import CliRunner

from qbit_core.features.trackers import (
    TrackerMatchMode,
    TrackerReplacementPlan,
    plan_tracker_replacement,
)
from qbit_core.shared.inspection import select_and_inspect
from qbit_core.shared.selection import SelectionRequest
from qbit_ops.cli.app import app
from tests.support import FakeQbitClient, make_interactive, make_torrent

KEY = "UNMISTAKABLEKEY0000000000000001"
# Hyphens cut it into words too short to read as a key on their own.
UUID = "deadbeef-0000-4000-8000-000000000001"
OLD = "https://old.example"
NEW = "https://new.example"
KEYED = f"{OLD}/announce/{KEY}"


def _client(*tracker_lists: list[str]) -> FakeQbitClient:
    hashes = [f"{index:040x}" for index in range(1, len(tracker_lists) + 1)]
    return FakeQbitClient(
        torrents=[make_torrent(hash=h, name=h[-4:]) for h in hashes],
        trackers_by_hash={
            torrent_hash: [{"url": url, "status": "2"} for url in urls]
            for torrent_hash, urls in zip(hashes, tracker_lists, strict=True)
        },
    )


def _plan(
    *tracker_lists: list[str],
    source: str = "old.example",
    target: str = f"{NEW}/announce",
    match: TrackerMatchMode = "exact",
    source_index: int | None = None,
) -> TrackerReplacementPlan:
    inspection = select_and_inspect(_client(*tracker_lists), SelectionRequest())
    return plan_tracker_replacement(
        inspection,
        source_tracker=source,
        target_tracker=target,
        match_mode=match,
        source_index=source_index,
    )


@pytest.mark.parametrize(
    "address",
    [
        f"{OLD}/announce/{KEY}",
        f"{OLD}/{KEY}/announce",
        f"{OLD}/announce?passkey={KEY}",
        f"{OLD}/announce.php?passkey={KEY}",
        f"{OLD}/announce?{KEY}",
        f"{OLD}/announce.php?uid=12&passkey=short1",
        f"{OLD}/announce?authkey=abc",
        f"udp://old.example/{KEY}/announce",
        f"old.example/announce/{KEY}",
        f"{OLD}/announce/{UUID}",
        f"{OLD}/{UUID}/announce",
        f"{OLD}/announce?{UUID}",
        f"{OLD}/announce?pid={UUID}",
        f"{OLD}/announce/{UUID.upper()}",
        f"{OLD}/announce/u-{UUID}",
    ],
)
def test_a_source_holding_a_key_is_counted(address: str) -> None:
    plan = _plan([address])

    assert plan.key_lost_count == 1
    assert KEY not in repr(plan)
    assert UUID not in repr(plan).lower()


@pytest.mark.parametrize(
    "address",
    [
        f"{OLD}/announce",
        f"{OLD}/announce/",
        f"{OLD}/announce.php",
        OLD,
        "udp://old.example:1337/announce",
        "https://old.example:6969/announce",
        f"{OLD}/tracker/announce",
        f"{OLD}/tracker-v2/announce.php",
        f"{OLD}/announce?compact=1",
        f"{OLD}/announce?passkey=",
        f"{OLD}/announce#{KEY}",
        "https://opentrackerannounce2.old.example/announce",
        # One character past the UUID shape: not one.
        f"{OLD}/announce/{UUID}0",
    ],
)
def test_a_source_holding_no_key_is_not_counted(address: str) -> None:
    host = "old.example"
    if "opentracker" in address:
        host = "opentrackerannounce2.old.example"
    elif ":1337" in address or ":6969" in address:
        host = address.split("//")[1].split("/")[0]

    plan = _plan([address], source=host)

    assert plan.matched_source == 1
    assert plan.key_lost_count == 0


@pytest.mark.parametrize(
    "target",
    [
        f"{NEW}/announce/{KEY}",
        f"{NEW}/announce?passkey={KEY}",
        f"{NEW}/announce/{UUID}",
        f"{NEW}/announce?pid={UUID}",
    ],
)
def test_a_target_holding_a_key_loses_none(target: str) -> None:
    assert _plan([KEYED], target=target).key_lost_count == 0


@pytest.mark.parametrize(
    ("present", "target", "match", "lost"),
    [
        (f"{NEW}/announce", f"{NEW}/announce", "exact", 1),
        (f"{NEW}/announce/{KEY}", f"{NEW}/announce/{KEY}", "exact", 0),
        (f"{NEW}/a?passkey={KEY}", f"{NEW}/a", "without-query", 0),
        # The keyed target is not written: the keyless address is what stays.
        (f"{NEW}/a", f"{NEW}/a?passkey={KEY}", "without-query", 1),
    ],
)
def test_a_target_already_there_decides_what_stays(
    present: str, target: str, match: TrackerMatchMode, lost: int
) -> None:
    plan = _plan([KEYED, present], target=target, match=match)

    assert plan.changes[0].already_had_target
    assert plan.key_lost_count == lost


@pytest.mark.parametrize("match", ["exact", "without-query"])
def test_a_source_that_reads_like_the_target_is_no_address_left_in_place(
    match: TrackerMatchMode,
) -> None:
    keyed = f"{OLD}/announce?passkey={KEY}"

    plan = _plan(
        [keyed],
        [f"{OLD}/other"],
        target=f"{OLD}/announce",
        match=match,
        source_index=1,
    )

    assert plan.changes[0].replace_url == keyed
    assert plan.key_lost_count == 1


def test_only_the_torrents_left_without_a_key_are_counted() -> None:
    plan = _plan(
        [KEYED],
        [KEYED, f"{NEW}/announce?passkey={KEY}"],
        ["https://other.example/announce"],
        match="without-query",
    )

    assert plan.matched_source == 2
    assert plan.key_lost_count == 1


def test_a_torrent_listing_its_source_twice_counts_once() -> None:
    assert _plan([KEYED, KEYED]).key_lost_count == 1


def _replace(
    client: FakeQbitClient,
    monkeypatch: pytest.MonkeyPatch,
    *options: str,
    target: str = f"{NEW}/announce",
    answer: str | None = None,
):
    monkeypatch.setattr(
        "qbit_ops.cli.error_boundary.create_qbit_client", lambda: client
    )
    argv = ["trackers", "replace", "--source", "old.example"]
    argv += ["--target", target, *options]
    return CliRunner().invoke(app, argv, input=answer)


def _mixed_client() -> FakeQbitClient:
    return _client([KEYED], [f"{OLD}/announce"], [KEYED])


def test_the_preview_says_how_many_torrents_lose_their_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # One source address per identity would be ambiguous: one keyed address.
    client = _client([KEYED], [KEYED])

    result = _replace(client, monkeypatch, "--dry-run")

    assert result.exit_code == 0, result.output
    assert "2 torrent(s) would lose their tracker key" in result.stderr
    assert "{passkey}" in result.stderr
    assert KEY not in result.output + result.stderr
    assert client.edited_trackers == []


def test_the_confirmation_says_how_many_torrents_lose_their_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client([KEYED], [KEYED])
    make_interactive(monkeypatch)

    result = _replace(client, monkeypatch, "--no-dry-run", answer="n\n")

    question = result.stderr.split("Replace ", 1)[1]
    assert "2 of them would lose their tracker key" in question
    assert "{passkey}" in question
    assert KEY not in result.output + result.stderr
    assert client.edited_trackers == []


@pytest.mark.parametrize("answer", [None, "y\n"])
def test_the_warning_stays_once_applied(
    monkeypatch: pytest.MonkeyPatch, answer: str | None
) -> None:
    client = _client([KEYED], [KEYED])
    options = ["--no-dry-run"]
    if answer is None:
        options.append("--yes")
    else:
        make_interactive(monkeypatch)

    result = _replace(client, monkeypatch, *options, answer=answer)

    assert result.exit_code == 0, result.output
    assert len(client.edited_trackers) == 2
    assert "2 torrent(s) lost their tracker key" in result.stderr
    # Once before the change: the preview, or `--yes` where none ran.
    assert result.stderr.count("2 torrent(s) would lose their tracker key") == 1
    assert KEY not in result.output + result.stderr


def test_an_unnamed_uuid_key_is_warned_about(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client([f"{OLD}/announce/{UUID}"])

    result = _replace(client, monkeypatch, "--no-dry-run", "--yes")

    assert result.exit_code == 0, result.output
    assert "1 torrent(s) lost their tracker key" in result.stderr
    assert UUID not in result.output + result.stderr


def test_a_keyless_address_kept_in_place_of_a_keyed_target_warns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # `without-query` keeps the address already there, not the one written.
    client = _client([KEYED, f"{NEW}/a"])

    result = _replace(
        client,
        monkeypatch,
        "--match",
        "without-query",
        "--passkey-stdin",
        target=f"{NEW}/a?passkey={{passkey}}",
        answer="short1\n",
    )

    assert result.exit_code == 0, result.output
    assert "1 torrent(s) would lose their tracker key" in result.stderr


def test_yes_warns_before_a_change_that_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client([KEYED], [KEYED])

    def refuse(**_: str) -> None:
        raise RuntimeError("refused")

    monkeypatch.setattr(client, "torrents_edit_tracker", refuse)

    result = _replace(client, monkeypatch, "--no-dry-run", "--yes")

    assert result.exit_code != 0
    assert "2 torrent(s) would lose their tracker key" in result.stderr
    assert "{passkey}" in result.stderr
    assert KEY not in result.output + result.stderr


def test_a_short_key_typed_into_the_placeholder_loses_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client([KEYED])

    result = _replace(
        client,
        monkeypatch,
        "--passkey-stdin",
        "--no-dry-run",
        "--yes",
        target=f"{NEW}/announce/{{passkey}}",
        answer="short1\n",
    )

    assert result.exit_code == 0, result.output
    assert len(client.edited_trackers) == 1
    # One warning only: what `undo` cannot put back, and no lost key.
    assert result.stderr.count("⚠") == 1
    assert "undo will leave" in " ".join(result.stderr.split())
    assert "tracker key" not in result.stderr


def test_a_public_tracker_reads_exactly_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client([f"{OLD}/announce"])
    make_interactive(monkeypatch)

    result = _replace(client, monkeypatch, "--no-dry-run", answer="n\n")

    assert result.stderr == (
        "\nReplace old.example with https://new.example on 1 torrent(s) "
        "(1 replaced, 0 removed)? Private torrents relying solely on the "
        "source tracker will lose their announce until the target tracker "
        "takes over. [y/n] (n): "
    )
    assert "key" not in result.output

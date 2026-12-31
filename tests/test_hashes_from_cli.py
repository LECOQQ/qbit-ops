"""`torrents list --format lines` and `--hashes-from` at the CLI."""

import json
import os
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from qbit_ops.cli.app import app
from tests.support import FakeQbitClient, make_torrent

runner = CliRunner()

FIRST = "a" * 40
SECOND = "b" * 40
THIRD = "c" * 40
HOSTILE_NAME = "Alpha\n" + FIRST + "\x1b]0;title\x07\u2028end\u2029tail\u202e"

MUTATORS = {
    "torrents_pause",
    "torrents_resume",
    "torrents_start",
    "torrents_reannounce",
    "torrents_delete",
    "torrents_set_category",
    "torrents_create_category",
    "torrents_add_tags",
    "torrents_remove_tags",
    "torrents_set_download_limit",
    "torrents_set_upload_limit",
}

# Command, the state its torrents start in, and the options it needs.
TORRENT_MUTATIONS = [
    pytest.param(["pause"], "uploading", [], id="pause"),
    pytest.param(["resume"], "stoppedUP", [], id="resume"),
    pytest.param(["start"], "stoppedUP", [], id="start"),
    pytest.param(["reannounce"], "uploading", [], id="reannounce"),
    pytest.param(["delete"], "uploading", ["--yes"], id="delete"),
    pytest.param(["category", "set", "new"], "uploading", [], id="set"),
    pytest.param(["category", "clear"], "uploading", [], id="clear"),
    pytest.param(["tag", "add", "fresh"], "uploading", [], id="tag-add"),
    pytest.param(["tag", "remove", "gone"], "uploading", [], id="tag-remove"),
    pytest.param(["throttle", "--down", "1MiB"], "uploading", [], id="limit"),
]


def _client(state: str = "uploading") -> FakeQbitClient:
    return FakeQbitClient(
        torrents=[
            {
                "hash": torrent_hash,
                "name": name,
                "state": state,
                "category": "old",
                "tags": "gone",
            }
            for torrent_hash, name in (
                (FIRST, "Alpha"),
                (SECOND, "Beta"),
                (THIRD, "Gamma"),
            )
        ],
        trackers_by_hash={},
        categories={"old": {}, "new": {}},
    )


def _mutations(client: FakeQbitClient) -> str:
    return repr([call for call in client.calls if call[0] in MUTATORS])


def _list_file(tmp_path: Path, text: str) -> str:
    path = tmp_path / "hashes.txt"
    path.write_text(text, encoding="utf-8")
    return str(path)


def _run(command: list[str], *options: str, text: str | None = None) -> Result:
    return runner.invoke(app, ["torrents", *command, *options], input=text)


def _use_client(monkeypatch: pytest.MonkeyPatch, client: object) -> None:
    monkeypatch.setattr(
        "qbit_ops.cli.error_boundary.create_qbit_client", lambda **_: client
    )


def test_lines_print_one_line_per_torrent_hash_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeQbitClient(
        torrents=[
            {"hash": SECOND, "name": HOSTILE_NAME, "state": "uploading"},
            {"hash": FIRST, "name": "Beta", "state": "stoppedUP"},
        ],
        trackers_by_hash={},
    )
    _use_client(monkeypatch, client)

    result = runner.invoke(app, ["torrents", "list", "--format", "lines"])

    assert result.exit_code == 0, result.output
    lines = result.stdout.removesuffix("\n").split("\n")
    assert result.stdout.splitlines() == lines
    assert [line.split()[0] for line in lines] == [SECOND, FIRST]
    assert "Alpha" in lines[0] and "tail" in lines[0]
    assert not set("\x1b\x07\u202e") & set(result.stdout)


def test_lines_limit_and_sort(monkeypatch: pytest.MonkeyPatch) -> None:
    client = FakeQbitClient(
        torrents=[
            {"hash": FIRST, "name": "Beta"},
            {"hash": SECOND, "name": "Alpha"},
        ],
        trackers_by_hash={},
    )
    _use_client(monkeypatch, client)

    limited = runner.invoke(
        app, ["torrents", "list", "--format", "lines", "--limit", "1"]
    )
    sorted_lines = runner.invoke(
        app, ["torrents", "list", "--format", "lines", "--sort", "size"]
    )

    assert [line.split()[0] for line in limited.stdout.splitlines()] == [SECOND]
    assert sorted_lines.exit_code == 1
    assert "--sort is not supported with --format lines" in sorted_lines.output


@pytest.mark.parametrize(("command", "state", "needed"), TORRENT_MUTATIONS)
def test_a_list_changes_exactly_the_listed_torrents(
    command: list[str],
    state: str,
    needed: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(state)
    _use_client(monkeypatch, client)
    source = _list_file(tmp_path, f"aaaa some text\n\n{SECOND}\naaaa\n")

    result = _run(command, "--hashes-from", source, "--no-dry-run", *needed)

    assert result.exit_code == 0, result.output
    changed = _mutations(client)
    assert FIRST in changed and SECOND in changed
    assert THIRD not in changed


@pytest.mark.parametrize(("command", "state", "needed"), TORRENT_MUTATIONS)
@pytest.mark.parametrize(
    "others",
    [[], ["--all"], ["--hash", "cccc"], ["--category", "old"]],
    ids=["alone", "all", "hash", "filter"],
)
def test_an_empty_list_changes_nothing(
    command: list[str],
    state: str,
    needed: list[str],
    others: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(state)
    _use_client(monkeypatch, client)
    source = _list_file(tmp_path, "\n  \n")

    result = _run(
        command, "--hashes-from", source, *others, "--no-dry-run", *needed
    )

    assert result.exit_code == 1, result.output
    assert "The list holds no torrent hash." in result.stderr
    assert client.calls == []


@pytest.mark.parametrize(("command", "state", "needed"), TORRENT_MUTATIONS)
@pytest.mark.parametrize(
    "others",
    [["--all"], ["--hash", "cccc"], ["--category", "old"]],
    ids=["all", "hash", "filter"],
)
def test_a_list_is_refused_beside_another_selector(
    command: list[str],
    state: str,
    needed: list[str],
    others: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(state)
    _use_client(monkeypatch, client)
    source = _list_file(tmp_path, "aaaa\n")

    result = _run(
        command, "--hashes-from", source, *others, "--no-dry-run", *needed
    )

    assert result.exit_code == 1, result.output
    assert "Use --hashes-from alone" in result.stderr
    assert client.calls == []


@pytest.mark.parametrize(("command", "state", "needed"), TORRENT_MUTATIONS)
@pytest.mark.parametrize(
    ("line", "exit_code", "message"),
    [
        ("dddd", 2, "Line 2 of the list matches no torrent."),
        (
            "UNMISTAKABLE-NOT-A-HASH",
            1,
            "Line 2 of the list does not start with a torrent hash.",
        ),
    ],
    ids=["unknown", "malformed"],
)
def test_one_bad_line_stops_the_whole_run(
    command: list[str],
    state: str,
    needed: list[str],
    line: str,
    exit_code: int,
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(state)
    _use_client(monkeypatch, client)
    source = _list_file(tmp_path, f"aaaa\n{line}\n")

    result = _run(command, "--hashes-from", source, "--no-dry-run", *needed)

    assert result.exit_code == exit_code, result.output
    assert message in result.stderr
    assert "UNMISTAKABLE" not in result.output
    assert _mutations(client) == "[]"


@pytest.mark.parametrize(("command", "state", "needed"), TORRENT_MUTATIONS)
def test_every_hash_named_is_changed(
    command: list[str],
    state: str,
    needed: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(state)
    _use_client(monkeypatch, client)

    result = _run(
        command, "--hash", "aaaa", "--hash", SECOND, "--no-dry-run", *needed
    )

    assert result.exit_code == 0, result.output
    changed = _mutations(client)
    assert FIRST in changed and SECOND in changed
    assert THIRD not in changed


@pytest.mark.parametrize(("command", "state", "needed"), TORRENT_MUTATIONS)
def test_one_wrong_hash_changes_nothing_and_is_named(
    command: list[str],
    state: str,
    needed: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(state)
    _use_client(monkeypatch, client)

    result = _run(
        command, "--hash", "aaaa", "--hash", "ffff", "--no-dry-run", *needed
    )

    assert result.exit_code == 2, result.output
    assert "Hash 'ffff' matches no torrent." in result.stderr
    assert _mutations(client) == "[]"


@pytest.mark.parametrize(
    ("other", "message"),
    [
        (["--all"], "Use --hash alone"),
        (["--category", "old"], "Use --hash alone"),
        (["--hash", " "], "--hash must not be empty"),
    ],
    ids=["all", "filter", "blank"],
)
def test_several_hashes_stand_alone(
    other: list[str], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client()
    _use_client(monkeypatch, client)

    result = _run(["pause"], "--hash", "aaaa", "--hash", "bbbb", *other)

    assert result.exit_code == 1, result.output
    assert message in result.stderr
    assert client.calls == []


def test_an_unknown_hash_is_named_in_the_preview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_client(monkeypatch, _client())

    result = _run(["pause"], "--hash", "ffff", "--format", "json")

    assert result.exit_code == 2, result.output
    summary = json.loads(result.stdout)
    assert (summary["selector"], summary["value"]) == ("hash", "ffff")


@pytest.mark.parametrize(
    ("command", "section", "count"),
    [
        (["torrents", "stats"], "library", "torrents"),
        (["peers"], "torrents", "exchanging"),
    ],
)
def test_a_report_covers_every_hash_named(
    command: list[str],
    section: str,
    count: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client()
    for torrent in client.torrents:
        torrent["upspeed"] = 1
    _use_client(monkeypatch, client)
    named = ["--hash", "aaaa", "--hash", "bbbb"]

    found = runner.invoke(app, [*command, *named, "--format", "json"])
    refused = runner.invoke(app, [*command, *named, "--hash", "ffff"])

    assert found.exit_code == 0, found.output
    assert json.loads(found.stdout)[section][count] == 2
    assert refused.exit_code == 2, refused.output
    assert "Hash 'ffff' matches no torrent." in refused.stderr


@pytest.mark.parametrize(
    "command", [["torrents", "inspect"], ["explain", "torrent"]]
)
def test_a_command_about_one_torrent_refuses_a_second_hash(
    command: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client()
    _use_client(monkeypatch, client)

    result = runner.invoke(app, [*command, "--hash", "aaaa", "--hash", "bbbb"])

    assert result.exit_code == 1, result.output
    assert "give --hash once" in result.stderr
    assert client.calls == []


def test_an_ambiguous_line_stops_the_whole_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = FakeQbitClient(
        torrents=[
            {"hash": "ab" + "0" * 38, "name": "Alpha", "state": "uploading"},
            {"hash": "ab" + "1" * 38, "name": "Beta", "state": "uploading"},
        ],
        trackers_by_hash={},
    )
    _use_client(monkeypatch, client)
    source = _list_file(tmp_path, "ab\n")

    result = _run(["pause"], "--hashes-from", source, "--no-dry-run")

    assert result.exit_code == 1
    assert "Line 1 of the list matches 2 torrents." in result.stderr
    assert _mutations(client) == "[]"


@pytest.mark.parametrize(("command", "state", "needed"), TORRENT_MUTATIONS)
@pytest.mark.parametrize("source", ["-", "/dev/stdin"])
def test_applying_a_list_from_standard_input_needs_yes(
    command: list[str],
    state: str,
    needed: list[str],
    source: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(state)
    _use_client(monkeypatch, client)

    refused = _run(
        command, "--hashes-from", source, "--no-dry-run", text="aaaa\n"
    )

    assert refused.exit_code == 1, refused.output
    assert "needs --yes" in refused.stderr
    assert client.calls == []


@pytest.mark.parametrize(("command", "state", "needed"), TORRENT_MUTATIONS)
def test_standard_input_previews_and_then_applies(
    command: list[str],
    state: str,
    needed: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client(state)
    _use_client(monkeypatch, client)

    preview = _run(command, "--hashes-from", "-", text="bbbb\n")
    assert preview.exit_code == 0, preview.output
    assert _mutations(client) == "[]"

    applied = _run(
        command,
        "--hashes-from",
        "-",
        "--no-dry-run",
        "--yes",
        text="bbbb\n",
    )
    assert applied.exit_code == 0, applied.output
    changed = _mutations(client)
    assert SECOND in changed
    assert FIRST not in changed and THIRD not in changed


def test_a_terminal_on_standard_input_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client()
    _use_client(monkeypatch, client)
    monkeypatch.setattr(
        "qbit_ops.cli.rendering.input_is_a_terminal", lambda: True
    )

    result = _run(["pause"], "--hashes-from", "-", text="aaaa\n")

    assert result.exit_code == 4, result.output
    assert "terminal" in result.stderr
    assert client.calls == []


def test_a_list_cut_by_a_non_blocking_pipe_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client()
    _use_client(monkeypatch, client)
    read_end, write_end = os.pipe()
    os.set_blocking(read_end, False)
    # The first part only: the second would arrive later.
    os.write(write_end, f"{FIRST}\n".encode())

    with open(read_end, "rb") as stream:
        # The runner only takes text: hand it the pipe itself.
        monkeypatch.setattr(
            "typer.testing.make_input_stream", lambda *_: stream
        )
        result = _run(["pause"], "--hashes-from", "-", "--no-dry-run", "--yes")
    os.close(write_end)

    assert result.exit_code == 4, result.output
    assert "non-blocking" in result.stderr
    assert client.calls == []


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "Cannot read the list of hashes"),
        (b"aaaa \xff\n", "not UTF-8"),
        (b"aaaa\n" * 3, "larger than"),
    ],
    ids=["missing", "not-utf8", "oversized"],
)
def test_an_unreadable_list_is_a_usage_error(
    content: bytes | None,
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client()
    _use_client(monkeypatch, client)
    monkeypatch.setattr("qbit_ops.cli.validation.MAX_HASH_LIST_BYTES", 12)
    path = tmp_path / "hashes.txt"
    if content is not None:
        path.write_bytes(content)

    result = _run(["pause"], "--hashes-from", str(path))

    assert result.exit_code == 4, result.output
    assert message in result.stderr
    assert client.calls == []


def test_a_list_saved_with_a_byte_order_mark_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _client()
    _use_client(monkeypatch, client)
    path = tmp_path / "hashes.txt"
    path.write_bytes(b"\xef\xbb\xbfaaaa\r\n")

    result = _run(["pause"], "--hashes-from", str(path), "--no-dry-run")

    assert result.exit_code == 0, result.output
    assert FIRST in _mutations(client)


@pytest.mark.parametrize("line_end", ["\r", "\r\n", "\n"])
def test_every_line_of_a_list_counts_whatever_ends_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line_end: str
) -> None:
    client = _client()
    _use_client(monkeypatch, client)
    path = tmp_path / "hashes.txt"
    path.write_bytes(line_end.join([FIRST, SECOND, THIRD]).encode())

    result = _run(["pause"], "--hashes-from", str(path), "--no-dry-run")

    assert result.exit_code == 0, result.output
    changed = _mutations(client)
    assert all(value in changed for value in (FIRST, SECOND, THIRD))


def test_the_pipe_from_list_to_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeQbitClient(
        torrents=[
            {"hash": FIRST, "name": "Alpha", "state": "uploading"},
            {"hash": SECOND, "name": HOSTILE_NAME, "state": "uploading"},
            {"hash": THIRD, "name": "Gamma", "state": "uploading"},
        ],
        trackers_by_hash={},
    )
    _use_client(monkeypatch, client)
    listed = _run(["list", "--format", "lines"])
    picked = "".join(
        line
        for line in listed.stdout.splitlines(keepends=True)
        if "tail" in line or "Gamma" in line
    )

    result = _run(
        ["pause"], "--hashes-from", "-", "--no-dry-run", "--yes", text=picked
    )

    assert result.exit_code == 0, result.output
    changed = _mutations(client)
    assert SECOND in changed and THIRD in changed
    assert FIRST not in changed


def test_a_listed_torrent_keeps_the_files_an_unlisted_one_uses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = FakeQbitClient(
        torrents=[
            make_torrent(
                hash=torrent_hash,
                save_path="/data",
                content_path=path,
                completed=1000,
            )
            for torrent_hash, path in (
                (FIRST, "/data/film"),
                (SECOND, "/data/film"),
                (THIRD, "/data/own"),
            )
        ],
    )
    _use_client(monkeypatch, client)
    listed = _list_file(tmp_path, f"{FIRST}\n{THIRD}\n")

    result = _run(
        ["delete"],
        "--with-data",
        "--hashes-from",
        listed,
        "--no-dry-run",
        "--yes",
    )

    assert result.exit_code == 0, result.output
    assert {
        torrent_hash: with_data
        for hashes, with_data in client.deleted_hashes
        for torrent_hash in hashes
    } == {FIRST: False, THIRD: True}


@pytest.mark.parametrize("options", [[], ["--no-dry-run", "--yes"]])
def test_the_calls_do_not_grow_with_the_list(
    options: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    hashes = [f"{number:040x}" for number in range(300)]
    names: list[list[str]] = []
    for length in (2, 200):
        client = FakeQbitClient(
            torrents=[
                {"hash": one, "name": one, "state": "uploading"}
                for one in hashes
            ],
            trackers_by_hash={},
        )
        _use_client(monkeypatch, client)
        result = _run(
            ["delete"],
            "--with-data",
            "--hashes-from",
            "-",
            *options,
            text="\n".join(hashes[:length]),
        )
        assert result.exit_code == 0, result.output
        calls: list[Any] = client.calls
        names.append([call[0] for call in calls if call[0] != "torrents_files"])

    assert names[0] == names[1]


OLD_PASSKEY = "UNMISTAKABLE-OLD-PASSKEY"
NEW_PASSKEY = "UNMISTAKABLE-NEW-PASSKEY"
OLD_URL = f"https://old.example/announce?passkey={OLD_PASSKEY}"
NEW_URL = "https://new.example/announce"
TEMPLATE = "https://old.example/announce?passkey={passkey}"

TRACKER_MUTATORS = {
    "torrents_add_trackers",
    "torrents_remove_trackers",
    "torrents_edit_tracker",
}

# Command and what it reads from standard input besides the list.
TRACKER_MUTATIONS = [
    pytest.param(
        ["add-if-present", "--source", "old.example", "--target", NEW_URL],
        None,
        id="add",
    ),
    pytest.param(
        ["replace", "--source", "old.example", "--target", NEW_URL],
        None,
        id="replace",
    ),
    pytest.param(
        ["replace-passkey", "--tracker", TEMPLATE, "--passkey-stdin"],
        f"{NEW_PASSKEY}\n",
        id="passkey",
    ),
    pytest.param(["remove", "--tracker", "old.example"], None, id="remove"),
]


def _tracker_client() -> FakeQbitClient:
    hashes = (FIRST, SECOND, THIRD)
    return FakeQbitClient(
        torrents=[
            {"hash": one, "name": one[:4], "category": "old"} for one in hashes
        ],
        trackers_by_hash={one: [{"url": OLD_URL}] for one in hashes},
    )


def _trackers(
    command: list[str], *options: str, text: str | None = None
) -> Result:
    return runner.invoke(app, ["trackers", *command, *options], input=text)


def _changed_torrents(client: FakeQbitClient) -> set[str]:
    return {call[1][0] for call in client.calls if call[0] in TRACKER_MUTATORS}


@pytest.mark.parametrize(("command", "text"), TRACKER_MUTATIONS)
def test_a_list_changes_the_trackers_of_the_listed_torrents_only(
    command: list[str],
    text: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _tracker_client()
    _use_client(monkeypatch, client)
    source = _list_file(tmp_path, f"aaaa some text\n{SECOND}\naaaa\n")

    result = _trackers(
        command,
        "--hashes-from",
        source,
        "--no-dry-run",
        "--yes",
        text=text,
    )

    assert result.exit_code == 0, result.output
    assert _changed_torrents(client) == {FIRST, SECOND}
    assert "UNMISTAKABLE" not in result.output


@pytest.mark.parametrize(("command", "text"), TRACKER_MUTATIONS)
@pytest.mark.parametrize(
    ("content", "others", "exit_code", "message"),
    [
        ("\n \n", [], 1, "The list holds no torrent hash."),
        ("\n \n", ["--category", "old"], 1, "The list holds no torrent hash."),
        ("aaaa\n", ["--category", "old"], 1, "Use --hashes-from alone"),
        ("aaaa\ndddd\n", [], 2, "Line 2 of the list matches no torrent."),
        ("aaaa\nUNMISTAKABLE-NOT-A-HASH\n", [], 1, "Line 2 of the list"),
    ],
    ids=["empty", "empty-filter", "filter", "unknown", "malformed"],
)
def test_a_bad_list_changes_no_tracker(
    command: list[str],
    text: str | None,
    content: str,
    others: list[str],
    exit_code: int,
    message: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _tracker_client()
    _use_client(monkeypatch, client)
    source = _list_file(tmp_path, content)

    result = _trackers(
        command,
        "--hashes-from",
        source,
        *others,
        "--no-dry-run",
        "--yes",
        text=text,
    )

    assert result.exit_code == exit_code, result.output
    assert message in result.stderr
    assert "UNMISTAKABLE" not in result.output
    assert _changed_torrents(client) == set()


@pytest.mark.parametrize(
    "command",
    [
        ["add-if-present", "--source", "old.example", "--target", NEW_URL],
        ["replace", "--source", "old.example", "--target", NEW_URL],
        ["remove", "--tracker", "old.example"],
    ],
    ids=["add", "replace", "remove"],
)
def test_a_list_from_standard_input_narrows_a_tracker_change(
    command: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _tracker_client()
    _use_client(monkeypatch, client)
    options = ["--hashes-from", "-", "--no-dry-run"]

    refused = _trackers(command, *options, text=f"{SECOND}\n")

    assert refused.exit_code == 1, refused.output
    assert "needs --yes" in refused.stderr
    assert client.calls == []

    applied = _trackers(command, *options, "--yes", text=f"{SECOND}\n")

    assert applied.exit_code == 0, applied.output
    assert _changed_torrents(client) == {SECOND}


@pytest.mark.parametrize("source", ["-", "/dev/stdin"])
@pytest.mark.parametrize(
    "command",
    [
        [
            "add-if-present",
            "--source",
            "old.example",
            "--target",
            NEW_URL + "?passkey={passkey}",
            "--passkey-stdin",
        ],
        [
            "replace",
            "--source",
            "old.example",
            "--target",
            NEW_URL + "?passkey={passkey}",
            "--passkey-stdin",
        ],
        ["replace-passkey", "--tracker", TEMPLATE, "--passkey-stdin"],
        ["replace-passkey", "--tracker", TEMPLATE],
    ],
    ids=["add", "replace", "passkey-piped", "passkey-prompted"],
)
def test_the_list_and_a_passkey_cannot_share_standard_input(
    command: list[str], source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _tracker_client()
    _use_client(monkeypatch, client)

    result = _trackers(
        command,
        "--hashes-from",
        source,
        "--no-dry-run",
        "--yes",
        text=f"{SECOND}\n",
    )

    assert result.exit_code == 1, result.output
    assert "cannot read standard input here" in result.stderr
    assert SECOND not in result.output
    assert client.calls == []

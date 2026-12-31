"""`torrents add` at the command line: preview, refusal, secrecy, outcome."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.features.torrent_import import MAX_TORRENT_FILE_SIZE
from qbit_ops.cli import rendering
from qbit_ops.cli.app import app
from tests.integration._bencode import bencode
from tests.support import FakeQbitClient, make_torrent

PASSKEY = "UNMISTAKABLE-PASSKEY-0123456789"
PASSWORD = "UNMISTAKABLE-PASSWORD"
HASH = "aa" * 20
BASE32 = "VKVKVKVKVKVKVKVKVKVKVKVKVKVKVKVK"  # the same twenty bytes
HASH_V2 = "bb" * 32
MAGNET = (
    f"magnet:?xt=urn:btih:{HASH}&dn=Linux+ISO"
    f"&tr=https%3A%2F%2Ftracker.example%2F{PASSKEY}%2Fannounce"
    f"&ws=https://seed.example/file?token={PASSKEY}"
)
URL = (
    f"https://user:{PASSWORD}@dl.example:8443/{PASSKEY}/a.torrent"
    f"?passkey={PASSKEY}#{PASSKEY}"
)


def _torrent(name: str, *, version: str = "v1") -> bytes:
    info: dict[str, Any] = {"name": name, "piece length": 16384}
    if version in ("v1", "hybrid"):
        info["pieces"] = hashlib.sha1(
            name.encode(), usedforsecurity=False
        ).digest()
        info["length"] = 5
    if version in ("v2", "hybrid"):
        info["meta version"] = 2
        info["file tree"] = {name: {"": {"length": 5}}}
    return bencode(
        {
            "announce": f"https://tracker.example/{PASSKEY}/announce",
            "info": info,
        }
    )


def _file(tmp_path: Path, name: str, data: bytes) -> str:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path)


def _adds(client: FakeQbitClient) -> list[dict[str, Any]]:
    return [
        kwargs for name, _, kwargs in client.calls if name == "torrents_add"
    ]


@pytest.fixture
def client(configure_qbit_backend) -> FakeQbitClient:
    fake = FakeQbitClient(torrents=[])
    configure_qbit_backend(client=fake)
    return fake


def _run(runner: CliRunner, *args: str) -> Any:
    return runner.invoke(app, ["torrents", "add", *args])


def _run_json(runner: CliRunner, *args: str) -> tuple[Any, dict[str, Any]]:
    result = _run(runner, *args, "--format", "json")
    return result, json.loads(result.stdout)


APPLY = ("--no-dry-run", "--yes")


def test_preview_is_the_default_and_adds_nothing(
    runner: CliRunner, client: FakeQbitClient, tmp_path: Path
) -> None:
    path = _file(tmp_path, "a.torrent", _torrent("a"))

    result, payload = _run_json(runner, MAGNET, URL, path)

    assert result.exit_code == 0
    assert _adds(client) == []
    assert payload["dry_run"] is True
    assert payload["to_add"] == 3
    assert [
        (s["type"], s["name"], s["host"], s["size"], s["status"])
        for s in payload["sources"]
    ] == [
        ("magnet", "Linux ISO", None, None, "to_add"),
        ("url", None, "dl.example", None, "to_add"),
        ("file", "a", None, 5, "to_add"),
    ]


def test_an_apply_without_yes_outside_a_terminal_adds_nothing(
    runner: CliRunner, client: FakeQbitClient
) -> None:
    result = _run(runner, MAGNET, "--no-dry-run")

    assert result.exit_code != 0
    assert _adds(client) == []


BAD_SOURCES = {
    "magnet without hash": f"magnet:?dn=x&tr=https://t.example/{PASSKEY}",
    "magnet short hash": f"magnet:?xt=urn:btih:abc&tr={PASSKEY}",
    "magnet bad multihash": f"magnet:?xt=urn:btmh:1114{HASH_V2}",
    "magnet two hashes": f"magnet:?xt=urn:btih:{HASH}&xt.1=urn:btih:{'cc'*20}",
    "magnet with a line break": f"{MAGNET}\nhttps://other.example/a",
    "scheme": f"ftp://dl.example/a.torrent?passkey={PASSKEY}",
    "file scheme": "file:///etc/hostname",
    "no host": f"https:///a.torrent?passkey={PASSKEY}",
    "port": f"https://user:{PASSWORD}@dl.example:{PASSKEY}/a",
    "bracket": f"https://[{PASSKEY}/a",
    "slash in password": f"https://user:{PASSKEY}/x@dl.example/a",
    "mistyped URL": f"https:/dl.example/a.torrent?passkey={PASSKEY}",
    "missing file": f"/nowhere/{PASSKEY}.torrent",
    "too long a name": "a" * 5000,
    "upper case magnet": f"MAGNET:?xt=urn:btih:{HASH}&tr={PASSKEY}",
    "upper case urn": f"magnet:?xt=URN:BTIH:{HASH}&tr={PASSKEY}",
    "upper case btmh": f"magnet:?xt=urn:BTMH:1220{HASH_V2}",
    "urn encoded twice": f"magnet:?xt=urn%253Abtih%253A{HASH}&tr={PASSKEY}",
    "IPv6 zone": f"https://[fe80::1%25{PASSKEY}]/a.torrent",
}


@pytest.mark.parametrize("bad", BAD_SOURCES.values(), ids=BAD_SOURCES)
def test_one_bad_source_stops_everything_before_any_call(
    runner: CliRunner,
    client: FakeQbitClient,
    configure_qbit_backend,
    bad: str,
) -> None:
    logins = configure_qbit_backend(client=client)

    result = _run(runner, MAGNET.replace(HASH, "dd" * 20), bad, *APPLY)

    assert result.exit_code == 1
    assert logins == []
    assert client.calls == []
    assert "argument 2" in result.stderr
    assert "UNMISTAKABLE" not in result.output + result.stderr
    # A message the redaction rewrote would no longer say what to type.
    assert "redacted" not in result.stderr


@pytest.mark.parametrize(
    "bad",
    [
        f"MAGNET:?xt=urn:btih:{HASH}",
        f"magnet:?xt=URN:BTIH:{HASH}",
    ],
    ids=["scheme", "urn"],
)
def test_an_upper_case_magnet_is_told_to_use_lower_case(
    runner: CliRunner, client: FakeQbitClient, bad: str
) -> None:
    result = _run(runner, bad)

    assert result.exit_code == 1
    assert "lower case" in result.stderr


@pytest.mark.parametrize(
    "option",
    [
        ("--save-path", f"https://tracker.example/{PASSKEY}/announce"),
        ("--save-path", f"MAGNET:?xt=urn:btih:{HASH}&tr={PASSKEY}"),
        ("--category", URL),
        ("--category", f" magnet:?tr={PASSKEY}"),
        ("--tag", URL),
        ("--tag", f"iso, Magnet:?tr={PASSKEY}"),
        ("--save-path", f"/data/passkey={PASSKEY}"),
        ("--category", f"user:{PASSKEY}@tracker.example"),
        ("--tag", f"tracker.example/announce?passkey={PASSKEY}"),
    ],
    ids=[
        "save path URL",
        "save path magnet",
        "category URL",
        "category magnet",
        "tag URL",
        "second tag of a list",
        "save path with a named key",
        "category with a userinfo",
        "tag with an address without a scheme",
    ],
)
@pytest.mark.parametrize(
    "shape",
    [(), APPLY, ("--format", "json")],
    ids=["preview", "apply", "json"],
)
def test_a_link_given_to_an_option_is_refused_unquoted(
    runner: CliRunner,
    client: FakeQbitClient,
    configure_qbit_backend,
    option: tuple[str, str],
    shape: tuple[str, ...],
) -> None:
    logins = configure_qbit_backend(client=client)

    result = _run(runner, MAGNET, *option, *shape)

    assert result.exit_code == 1
    assert logins == []
    assert "UNMISTAKABLE" not in result.output + result.stderr


@pytest.mark.parametrize(
    "path",
    ["", "  ", "iso", "data/iso", "./iso", "~/iso", "C:iso", "\\iso"],
)
def test_a_relative_save_path_is_refused(
    runner: CliRunner,
    client: FakeQbitClient,
    configure_qbit_backend,
    path: str,
) -> None:
    logins = configure_qbit_backend(client=client)

    result = _run(runner, MAGNET, "--save-path", path, *APPLY)

    assert result.exit_code == 1
    assert logins == []
    assert "absolute" in result.stderr


@pytest.mark.parametrize(
    "path", ["/data/iso", "C:\\data", "C:/data", "\\\\server\\share\\iso"]
)
def test_an_absolute_save_path_of_either_system_is_taken(
    runner: CliRunner, client: FakeQbitClient, path: str
) -> None:
    result, payload = _run_json(runner, MAGNET, "--save-path", path)

    assert result.exit_code == 0
    assert payload["save_path"] == path


@pytest.mark.parametrize("category", ["a//b", "a\\b", "/a", "a/", "a/b/", "/"])
def test_a_category_name_qbittorrent_refuses_is_refused(
    runner: CliRunner,
    client: FakeQbitClient,
    configure_qbit_backend,
    category: str,
) -> None:
    logins = configure_qbit_backend(client=client)

    result = _run(runner, MAGNET, "--category", category, *APPLY)

    assert result.exit_code == 1
    assert logins == []


def test_a_subcategory_name_is_taken(
    runner: CliRunner, client: FakeQbitClient
) -> None:
    result = _run(runner, MAGNET, "--category", "a/b/c", *APPLY)

    assert result.exit_code == 0
    assert [call["category"] for call in _adds(client)] == ["a/b/c"]


@pytest.mark.parametrize("width", [80, 100, 160])
@pytest.mark.parametrize("options", [(), APPLY], ids=["preview", "apply"])
def test_the_table_fits_a_terminal(
    runner: CliRunner,
    client: FakeQbitClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    width: int,
    options: tuple[str, ...],
) -> None:
    monkeypatch.setattr(rendering.console, "width", width)
    name = "n" * 200
    data = _torrent(name)
    info = data[data.index(b"4:info") + 6 : -1]
    magnet = f"magnet:?xt=urn:btih:{HASH}&dn={name}"
    path = _file(tmp_path, "a.torrent", data)

    result = _run(runner, magnet, path, *options)

    assert result.exit_code == 0, result.output
    assert HASH in result.output
    assert hashlib.sha1(info, usedforsecurity=False).hexdigest() in (
        result.output
    )


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("a.txt", _torrent("a")),
        ("broken.torrent", b"d4:infod6:pieces" + PASSKEY.encode()),
        ("no-info.torrent", b"de"),
        ("integer.torrent", b"d4:infoi" + PASSKEY.encode() + b"ee"),
        ("big.torrent", b"0" * (MAX_TORRENT_FILE_SIZE + 1)),
        ("twice.torrent", b"d4:infod6:lengthi1e6:lengthi2eee"),
    ],
    ids=[
        "suffix",
        "truncated",
        "no info",
        "bad integer",
        "too big",
        "repeated key",
    ],
)
def test_a_bad_file_stops_everything_before_any_call(
    runner: CliRunner,
    client: FakeQbitClient,
    configure_qbit_backend,
    tmp_path: Path,
    name: str,
    data: bytes,
) -> None:
    logins = configure_qbit_backend(client=client)

    result = _run(runner, MAGNET, _file(tmp_path, name, data), *APPLY)

    assert result.exit_code == 1
    assert logins == []
    assert client.calls == []
    assert "UNMISTAKABLE" not in result.output + result.stderr


def test_a_directory_is_not_a_torrent_file(
    runner: CliRunner, client: FakeQbitClient, tmp_path: Path
) -> None:
    folder = tmp_path / "d.torrent"
    folder.mkdir()

    result = _run(runner, str(folder), *APPLY)

    assert result.exit_code == 1
    assert client.calls == []


@pytest.mark.parametrize(
    "second",
    [
        MAGNET,
        f"magnet:?xt=urn:btih:{BASE32}",
        f"magnet:?xt=urn:btih:{HASH.upper()}",
    ],
    ids=["same text", "base32", "upper case"],
)
def test_the_same_torrent_twice_in_a_command_is_refused(
    runner: CliRunner, client: FakeQbitClient, second: str
) -> None:
    result = _run(runner, MAGNET, second, *APPLY)

    assert result.exit_code == 1
    assert client.calls == []


@pytest.mark.parametrize(
    "listed",
    [
        {"hash": HASH},
        {"hash": "ee" * 20, "infohash_v1": HASH},
        {"hash": HASH_V2[:40]},
        {"hash": "ee" * 20, "infohash_v2": HASH_V2},
    ],
    ids=["hash", "infohash_v1", "truncated v2", "infohash_v2"],
)
def test_a_torrent_already_there_is_not_sent_again(
    runner: CliRunner, configure_qbit_backend, listed: dict[str, str]
) -> None:
    client = FakeQbitClient(torrents=[make_torrent(**listed)])
    configure_qbit_backend(client=client)
    xt = (
        f"urn:btmh:1220{HASH_V2}"
        if HASH not in listed.values()
        else f"urn:btih:{BASE32}"
    )

    result, payload = _run_json(runner, f"magnet:?xt={xt}", *APPLY)

    assert result.exit_code == 2
    assert _adds(client) == []
    assert payload["sources"][0]["status"] == "already_present"


@pytest.mark.parametrize("listed_under", ["hash", "infohash_v1"])
def test_a_v1_file_already_there_is_not_sent_again(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    listed_under: str,
) -> None:
    data = _torrent("a")
    info = data[data.index(b"4:info") + 6 : -1]
    digest = hashlib.sha1(info, usedforsecurity=False).hexdigest()
    listed = {"hash": "ee" * 20} | {listed_under: digest}
    client = FakeQbitClient(torrents=[make_torrent(**listed)])
    configure_qbit_backend(client=client)

    result = _run(runner, _file(tmp_path, "a.torrent", data), *APPLY)

    assert result.exit_code == 2
    assert _adds(client) == []


def test_a_file_and_a_magnet_of_the_same_torrent_are_refused(
    runner: CliRunner, client: FakeQbitClient, tmp_path: Path
) -> None:
    data = _torrent("a")
    info = data[data.index(b"4:info") + 6 : -1]
    digest = hashlib.sha1(info, usedforsecurity=False).hexdigest()
    path = _file(tmp_path, "a.torrent", data)

    result = _run(runner, path, f"magnet:?xt=urn:btih:{digest}", *APPLY)

    assert result.exit_code == 1
    assert client.calls == []


def test_the_same_url_twice_in_a_command_is_refused(
    runner: CliRunner, client: FakeQbitClient
) -> None:
    result = _run(runner, URL, URL, *APPLY)

    assert result.exit_code == 1
    assert client.calls == []


@pytest.mark.parametrize("version", ["v2", "hybrid"])
def test_a_file_is_found_by_its_v2_hash(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    version: str,
) -> None:
    data = _torrent("a", version=version)
    info = data[data.index(b"4:info") + 6 : -1]
    client = FakeQbitClient(
        torrents=[make_torrent(hash=hashlib.sha256(info).hexdigest()[:40])]
    )
    configure_qbit_backend(client=client)

    result = _run(runner, _file(tmp_path, "a.torrent", data), *APPLY)

    assert result.exit_code == 2
    assert _adds(client) == []


def test_sources_are_sent_as_given_one_call_each(
    runner: CliRunner, client: FakeQbitClient, tmp_path: Path
) -> None:
    data = _torrent("a")
    path = _file(tmp_path, "a.torrent", data)

    result = _run(
        runner,
        MAGNET,
        URL,
        path,
        *APPLY,
        "--category",
        "linux",
        "--tag",
        "iso",
        "--stopped",
    )

    assert result.exit_code == 0
    common = {
        "save_path": None,
        "category": "linux",
        "tags": ["iso"],
        "is_stopped": True,
        "use_auto_torrent_management": None,
    }
    assert _adds(client) == [
        {"urls": [MAGNET], **common},
        {"urls": [URL], **common},
        {"torrent_files": [data], **common},
    ]


def test_an_explicit_save_path_turns_automatic_management_off(
    runner: CliRunner, client: FakeQbitClient, tmp_path: Path
) -> None:
    path = _file(tmp_path, "a.torrent", _torrent("a"))

    result = _run(runner, MAGNET, path, *APPLY, "--save-path", "/data/iso")

    assert result.exit_code == 0
    assert [
        (call["save_path"], call["use_auto_torrent_management"])
        for call in _adds(client)
    ] == [("/data/iso", False)] * 2
    assert all(call["is_stopped"] is False for call in _adds(client))
    assert "app_preferences" not in [name for name, _, _ in client.calls]


AUTO = {"auto_tmm_enabled": True, "save_path": "/downloads"}
MANUAL = {"auto_tmm_enabled": False, "save_path": "/downloads"}
CATEGORIES = {
    "own": {"name": "own", "savePath": "/data/own"},
    "relative": {"name": "relative", "savePath": "sub"},
    "plain": {"name": "plain", "savePath": ""},
    "own/child": {"name": "own/child", "savePath": ""},
}


@pytest.mark.parametrize(
    ("preferences", "category", "expected"),
    [
        (AUTO, "own", ("/data/own", "category")),
        (AUTO, "relative", ("/downloads/sub", "category")),
        (AUTO, "plain", ("/downloads/plain", "category")),
        (AUTO, "own/child", ("/data/own/child", "category")),
        (
            AUTO | {"use_subcategories": True},
            "own/child",
            (None, "unknown"),
        ),
        (AUTO, "Sci: Fi", (None, "unknown")),
        (AUTO, None, ("/downloads", "automatic management")),
        (MANUAL, "own", ("/downloads", "default folder")),
        (
            MANUAL | {"use_category_paths_in_manual_mode": True},
            "own",
            ("/data/own", "category"),
        ),
        ({}, "own", (None, "unknown")),
    ],
    ids=[
        "category path",
        "relative category path",
        "category without path",
        "inherited path",
        "path that depends on the version",
        "rewritten name",
        "no category",
        "manual ignores the category",
        "manual with category paths",
        "preferences silent",
    ],
)
def test_the_preview_tells_where_the_data_will_go(
    runner: CliRunner,
    client: FakeQbitClient,
    preferences: dict[str, Any],
    category: str | None,
    expected: tuple[str | None, str],
) -> None:
    client.preferences = dict(preferences)
    client.categories = dict(CATEGORIES)
    options = ("--category", category) if category else ()

    result, payload = _run_json(runner, MAGNET, *options)

    assert result.exit_code == 0
    assert (payload["save_path"], payload["save_path_from"]) == expected


@pytest.mark.parametrize(
    ("category", "exists"), [("own", True), ("absent", False), (None, None)]
)
def test_the_preview_tells_whether_the_category_exists(
    runner: CliRunner,
    client: FakeQbitClient,
    category: str | None,
    exists: bool | None,
) -> None:
    client.categories = dict(CATEGORIES)
    options = ("--category", category) if category else ()

    _, payload = _run_json(runner, MAGNET, *options)

    assert payload["category_exists"] is exists


def _counts(success: int, pending: int, failure: int) -> dict[str, Any]:
    return {
        "success_count": success,
        "pending_count": pending,
        "failure_count": failure,
        "added_torrent_ids": [],
    }


@pytest.mark.parametrize(
    ("source", "answer", "status", "code"),
    [
        (MAGNET, "Ok.", "added", 0),
        (URL, "Ok.", "sent", 0),
        (MAGNET, "Fails.", "failed", 1),
        (MAGNET, _counts(1, 0, 0), "added", 0),
        (MAGNET, _counts(0, 1, 0), "pending", 1),
        (URL, _counts(0, 1, 0), "sent", 0),
        (URL, _counts(0, 0, 1), "failed", 1),
        (MAGNET, {}, "failed", 1),
        (MAGNET, "<html>", "failed", 1),
    ],
)
def test_the_answer_of_the_add_is_read(
    runner: CliRunner,
    client: FakeQbitClient,
    source: str,
    answer: Any,
    status: str,
    code: int,
) -> None:
    client.torrents_add_answer = answer

    result, payload = _run_json(runner, source, *APPLY)

    assert result.exit_code == code
    assert payload["sources"][0]["status"] == status


def _refusal(status: int) -> Exception:
    error = RuntimeError(f"refused {MAGNET} {URL}")
    error.http_status_code = status  # type: ignore[attr-defined]
    return error


@pytest.mark.parametrize(
    ("error", "told"),
    [
        (_refusal(409), "409"),
        (_refusal(403), "403"),
        (ConnectionError(f"cut while sending {URL}"), "ConnectionError"),
        (RuntimeError(f"bad link {MAGNET}"), "RuntimeError"),
    ],
    ids=["conflict", "forbidden", "cut", "other"],
)
def test_a_failed_add_never_repeats_what_the_server_said(
    runner: CliRunner,
    client: FakeQbitClient,
    error: Exception,
    told: str,
) -> None:
    client.torrents_add_error = error

    result, payload = _run_json(runner, MAGNET, URL, *APPLY)

    assert result.exit_code == 1
    assert len(_adds(client)) == 2  # one failure does not hide the next
    assert [s["status"] for s in payload["sources"]] == ["failed"] * 2
    assert told in payload["sources"][0]["message"]
    assert "UNMISTAKABLE" not in result.output + result.stderr


@pytest.mark.parametrize("error", [RuntimeError("cut"), None])
def test_a_failed_add_says_where_to_look(
    runner: CliRunner, client: FakeQbitClient, error: Exception | None
) -> None:
    client.torrents_add_error = error
    client.torrents_add_answer = "Fails."

    result = _run(runner, MAGNET, *APPLY)

    assert result.exit_code == 1
    assert "torrents list" in result.stderr


def test_a_refused_file_never_shows_its_announce_address(
    runner: CliRunner, client: FakeQbitClient, tmp_path: Path
) -> None:
    announce = f"https://tracker.example/{PASSKEY}/announce"
    client.torrents_add_error = RuntimeError(f"refused {announce}")
    path = _file(tmp_path, "a.torrent", _torrent("a"))

    result, payload = _run_json(runner, path, *APPLY)

    assert result.exit_code == 1
    assert payload["sources"][0]["status"] == "failed"
    assert "UNMISTAKABLE" not in result.output + result.stderr


def _server_refusal() -> Exception:
    error = RuntimeError(f"invalid key {PASSKEY} in this batch")
    error.http_status_code = 400  # type: ignore[attr-defined]
    return error


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (f"Rejected key {PASSKEY}", None),
        ("Fails.", None),
        ({}, None),
        ("Ok.", _refusal(409)),
        ("Ok.", _server_refusal()),
    ],
    ids=["free text", "fails", "unreadable", "conflict", "bad request"],
)
@pytest.mark.parametrize("kind", ["file", "magnet"])
def test_a_failed_add_speaks_for_itself(
    runner: CliRunner,
    client: FakeQbitClient,
    tmp_path: Path,
    answer: Any,
    error: Exception | None,
    kind: str,
) -> None:
    client.torrents_add_answer = answer
    client.torrents_add_error = error
    source = (
        _file(tmp_path, "a.torrent", _torrent("a"))
        if kind == "file"
        else MAGNET
    )

    result, payload = _run_json(runner, source, *APPLY)

    assert result.exit_code == 1
    message = payload["sources"][0]["message"]
    shown = result.output + result.stderr
    assert "UNMISTAKABLE" not in shown
    # The wording of an import: one source is added, not a batch imported.
    assert "batch" not in message
    assert "imported" not in message


@pytest.mark.parametrize(
    "options",
    [(), APPLY, ("--format", "json"), (*APPLY, "--format", "json")],
    ids=["preview", "apply", "json preview", "json apply"],
)
@pytest.mark.parametrize("answer", ["Ok.", "Fails."])
def test_no_link_secret_reaches_the_output(
    runner: CliRunner,
    client: FakeQbitClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    options: tuple[str, ...],
    answer: str,
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    client.torrents_add_answer = answer
    named = (
        f"magnet:?xt=urn:btih:{'cc'*20}"
        f"&dn=https%3A%2F%2Ft.example%2Fannounce%3Fpasskey%3D{PASSKEY}"
    )
    keyed_host = f"https://{PASSKEY}.dl.example/a.torrent"
    path = _file(tmp_path, "a.torrent", _torrent("a"))

    result = _run(runner, MAGNET, URL, named, keyed_host, path, *options)

    shown = result.output + result.stderr
    assert "UNMISTAKABLE" not in shown
    for part in ("tr=", "passkey", "token", "announce", "user:", ":8443"):
        assert part not in shown
    assert "dl.example" in shown


def test_a_third_party_name_is_shown_as_text(
    runner: CliRunner,
    client: FakeQbitClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    client.preferences = dict(MANUAL, save_path="/data/\x1b[2J[red]")
    magnet = f"magnet:?xt=urn:btih:{HASH}&dn=%5Bbold%5Dx%1B%5D0%3By"

    result = _run(runner, magnet)

    assert "[bold]x" in result.output
    assert "[red]" in result.output
    assert "\x1b" not in result.output

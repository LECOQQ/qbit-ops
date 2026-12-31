"""What `torrents add` and `torrents import` refuse and recognise alike."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from qbit_ops.cli.app import app
from tests.integration._bencode import bencode
from tests.support import FakeQbitClient, make_torrent

PASSKEY = "-".join(("UNMISTAKABLE", "PASSKEY", "0123456789"))
URL = f"https://user:{PASSKEY}@dl.example:8443/a.torrent?passkey={PASSKEY}"
APPLY = ("--no-dry-run", "--yes")

both_commands = pytest.mark.parametrize("command", ["add", "import"])


def _info(version: str) -> bytes:
    info: dict[str, Any] = {"name": "a", "piece length": 16384}
    if version in ("v1", "hybrid"):
        info |= {"pieces": b"p" * 20, "length": 5}
    if version in ("v2", "hybrid"):
        info |= {"meta version": 2, "file tree": {"a": {"": {"length": 5}}}}
    return bencode(info)


def _run(
    runner: CliRunner,
    folder: Path,
    command: str,
    *options: str,
    version: str = "v1",
) -> Result:
    path = folder / f"{version}.torrent"
    path.write_bytes(b"d4:info" + _info(version) + b"e")
    return runner.invoke(app, ["torrents", command, str(path), *options])


def _adds(client: FakeQbitClient) -> list[dict[str, Any]]:
    return [
        kwargs for name, _, kwargs in client.calls if name == "torrents_add"
    ]


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("--save-path", f"https://tracker.example/{PASSKEY}/announce"),
        ("--save-path", f"MAGNET:?xt=urn:btih:{'aa' * 20}&tr={PASSKEY}"),
        ("--save-path", f"/data/passkey={PASSKEY}"),
        ("--category", URL),
        ("--category", f" magnet:?tr={PASSKEY}"),
        ("--category", f"user:{PASSKEY}@tracker.example"),
        ("--tag", URL),
        ("--tag", f"iso, Magnet:?tr={PASSKEY}"),
        ("--tag", f"tracker.example/announce?passkey={PASSKEY}"),
    ],
    ids=[
        "save path URL",
        "save path magnet",
        "save path with a named key",
        "category URL",
        "category magnet",
        "category with a userinfo",
        "tag URL",
        "second tag of a list",
        "tag with an address without a scheme",
    ],
)
@pytest.mark.parametrize(
    "shape",
    [(), APPLY, ("--format", "json")],
    ids=["preview", "apply", "json"],
)
@both_commands
def test_a_link_given_to_an_option_is_refused_unquoted(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    command: str,
    shape: tuple[str, ...],
    option: str,
    value: str,
) -> None:
    logins = configure_qbit_backend(client=FakeQbitClient())

    result = _run(runner, tmp_path, command, option, value, *shape)

    assert result.exit_code == 1
    assert logins == []
    assert "UNMISTAKABLE" not in result.output + result.stderr


@pytest.mark.parametrize(
    "path",
    ["", "  ", "iso", "data/iso", "./iso", "~/iso", "C:iso", "\\iso"],
)
@both_commands
def test_a_relative_save_path_is_refused(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    command: str,
    path: str,
) -> None:
    logins = configure_qbit_backend(client=FakeQbitClient())

    result = _run(runner, tmp_path, command, "--save-path", path, *APPLY)

    assert result.exit_code == 1
    assert logins == []
    assert "absolute" in result.stderr


@pytest.mark.parametrize(
    "category", ["a//b", "a\\b", "/a", "a/", "a/b/", "/", "", "  "]
)
@both_commands
def test_a_category_name_qbittorrent_refuses_is_refused(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    command: str,
    category: str,
) -> None:
    logins = configure_qbit_backend(client=FakeQbitClient())

    result = _run(runner, tmp_path, command, "--category", category, *APPLY)

    assert result.exit_code == 1
    assert logins == []


@both_commands
def test_values_qbittorrent_takes_are_sent_alike(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path, command: str
) -> None:
    client = FakeQbitClient()
    configure_qbit_backend(client=client)

    result = _run(
        runner,
        tmp_path,
        command,
        *("--save-path", "C:\\data", "--category", " a/b "),
        *("--tag", " iso ", "--tag", "iso", *APPLY),
    )

    assert result.exit_code == 0, result.output
    (sent,) = _adds(client)
    assert (sent["save_path"], sent["category"], sent["tags"]) == (
        "C:\\data",
        "a/b",
        ["iso"],
    )


@both_commands
def test_a_comma_separates_the_tags_sent(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path, command: str
) -> None:
    client = FakeQbitClient()
    configure_qbit_backend(client=client)
    tags = ("--tag", "keep, linux", "--tag", "linux,iso")

    result = _run(runner, tmp_path, command, *tags, *APPLY)

    assert result.exit_code == 0, result.output
    assert [sent["tags"] for sent in _adds(client)] == [
        ["keep", "linux", "iso"]
    ]


def _listed(version: str, form: str) -> dict[str, str]:
    """How qBittorrent lists the torrent: `hash` is its v2 hash cut to
    forty characters, or its v1 hash when it knows no other."""
    v1 = hashlib.sha1(_info(version), usedforsecurity=False).hexdigest()
    v2 = hashlib.sha256(_info(version)).hexdigest()
    return {
        "v1 hash": {"hash": v1},
        "upper case": {"hash": v1.upper()},
        "cut v2 hash": {"hash": v2[:40]},
        "infohash_v1": {"hash": "ee" * 20, "infohash_v1": v1},
        "infohash_v2": {"hash": "ee" * 20, "infohash_v2": v2},
    }[form]


@pytest.mark.parametrize(
    ("version", "form"),
    [
        ("v1", "v1 hash"),
        ("v1", "upper case"),
        ("v1", "infohash_v1"),
        ("v2", "cut v2 hash"),
        ("v2", "infohash_v2"),
        ("hybrid", "v1 hash"),
        ("hybrid", "cut v2 hash"),
        ("hybrid", "infohash_v1"),
        ("hybrid", "infohash_v2"),
    ],
)
@both_commands
def test_a_torrent_already_there_is_not_sent_again(
    runner: CliRunner,
    configure_qbit_backend,
    tmp_path: Path,
    command: str,
    version: str,
    form: str,
) -> None:
    client = FakeQbitClient(torrents=[make_torrent(**_listed(version, form))])
    configure_qbit_backend(client=client)

    result = _run(runner, tmp_path, command, *APPLY, version=version)

    assert result.exit_code == 2
    assert _adds(client) == []


@pytest.mark.parametrize("version", ["v1", "v2", "hybrid"])
def test_an_import_names_a_torrent_as_add_does(
    runner: CliRunner, configure_qbit_backend, tmp_path: Path, version: str
) -> None:
    configure_qbit_backend(client=FakeQbitClient())
    options = (*APPLY, "--format", "json")

    added = _run(runner, tmp_path, "add", *options, version=version)
    imported = _run(runner, tmp_path, "import", *options, version=version)

    assert [each["hash"] for each in json.loads(added.stdout)["sources"]] == [
        each["hash"] for each in json.loads(imported.stdout)["results"]
    ]

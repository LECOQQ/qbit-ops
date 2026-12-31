"""Tests of the command an agent hands over for a tracker's key or host."""

from __future__ import annotations

import asyncio
import json
import logging
import shlex
from collections.abc import Callable, Iterator
from typing import Any

import pytest

pytest.importorskip(
    "mcp", reason="the MCP SDK is an optional extra (qbit-ops[mcp])"
)

from mcp import Client  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from qbit_ops import app_services  # noqa: E402
from qbit_ops.cli.app import app as cli_app  # noqa: E402
from qbit_ops.mcp import server, tracker_change  # noqa: E402
from tests.support import FakeQbitClient, make_torrent  # noqa: E402

# Fake keys with the shape of a real one, put together so that the secret
# scan does not take the source for a key.
_MARK = "UNMISTAKABLE"
_KEY = f"{_MARK}passkey0001"
_OTHER_KEY = f"{_MARK}passkey0002"
_NEW_KEY = f"{_MARK}passkey9999"
_A, _B, _C = "a" * 40, "b" * 40, "c" * 40


@pytest.fixture(autouse=True)
def fresh_client() -> Iterator[None]:
    server._cached_client = server._refused_login = None
    yield
    server._cached_client = server._refused_login = None


def _library(announces: dict[str, str]) -> FakeQbitClient:
    """Torrents by hash and announce address, plus one of another tracker."""
    announces = {
        **announces,
        _C: f"https://other.example/{'UNMISTAKABLEelsewhere01'}/announce",
    }
    return FakeQbitClient(
        torrents=[
            make_torrent(hash=value, name=f"Torrent {value[0]}")
            for value in announces
        ],
        trackers_by_hash={
            value: [{"url": url, "status": 2}]
            for value, url in announces.items()
        },
    )


def _serve(monkeypatch: pytest.MonkeyPatch, client: FakeQbitClient) -> None:
    monkeypatch.setattr(app_services, "create_qbit_client", lambda: client)


def _ask(arguments: dict[str, Any]) -> tuple[bool, str, Any]:
    """One call to the server as it starts without `--allow-changes`."""

    async def session() -> Any:
        async with Client(server.build_server()) as client:
            return await client.call_tool("prepare_tracker_change", arguments)

    result = asyncio.run(session())
    text = " ".join(getattr(item, "text", "") for item in result.content)
    return bool(result.is_error), text, result.structured_content


def _touched(fake: FakeQbitClient) -> set[str]:
    return {
        change[0]
        for changes in (
            fake.edited_trackers,
            fake.added_trackers,
            fake.removed_trackers,
        )
        for change in changes
    }


def _type_into_the_command(
    runner: CliRunner,
    configure_qbit_backend: Callable[..., Any],
    command: str,
    announces: dict[str, str],
    extra: tuple[str, ...] = (),
) -> set[str]:
    """Preview then apply the command as its user would; the torrents it
    changed."""
    words = shlex.split(command)
    assert words[0] == "qbit-ops"
    # cmd.exe keeps single quotes as part of the value.
    assert "'" not in command
    assert not {"--no-dry-run", "--yes", "--passkey-stdin"} & set(words)

    typed: str | None = None
    hidden: list[str] = []
    if words[2] == "replace-passkey" or any("{passkey}" in w for w in words):
        keys = [] if "--tracker" in words or words[2] == "replace" else [_KEY]
        typed = "".join(f"{key}\n" for key in [*keys, _NEW_KEY])
        hidden = ["--passkey-stdin"]

    def run(*flags: str) -> FakeQbitClient:
        fake = _library(announces)
        configure_qbit_backend(client=fake)
        ran = runner.invoke(
            cli_app, [*words[1:], *extra, *hidden, *flags], input=typed
        )
        assert ran.exit_code == 0, ran.output
        return fake

    assert _touched(run()) == set()
    return _touched(run("--yes", "--no-dry-run"))


_PATH = f"https://tracker.example/{_KEY}/announce"
_QUERY = f"https://tracker.example/announce.php?passkey={_KEY}&x=1"
_KEY_CASES: dict[str, tuple[dict[str, str], int, set[str]]] = {
    "a key in the path": (
        {_A: _PATH, _B: f"https://tracker.example/{_OTHER_KEY}/announce"},
        1,
        {_A, _B},
    ),
    "a key cut by dashes": (
        {
            _A: "https://tracker.example/0a1b2c3d-4e5f-6a7b-8c9d-0e1f2a3b4c5d",
            _B: "https://tracker.example/0a1b2c3d-4e5f-6a7b-8c9d-ffffffffffff",
        },
        1,
        {_A, _B},
    ),
    "a key in a parameter": ({_A: _QUERY, _B: _QUERY}, 1, {_A, _B}),
    "two forms": (
        {_A: _PATH, _B: f"http://tracker.example/announce/{_KEY}"},
        2,
        {_A, _B},
    ),
    "no single shape": (
        {_A: _PATH, _B: f"https://tracker.example/rss/{_KEY}/announce"},
        1,
        {_A, _B},
    ),
    "one address with no key": (
        {_A: _PATH, _B: "https://tracker.example/announce"},
        1,
        {_A},
    ),
}


@pytest.mark.parametrize("case", _KEY_CASES)
def test_a_new_passkey_command_changes_the_torrents_it_announced(
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    configure_qbit_backend: Callable[..., Any],
    case: str,
) -> None:
    announces, commands, expected = _KEY_CASES[case]
    fake = _library(announces)
    _serve(monkeypatch, fake)

    is_error, text, answer = _ask({"tracker": "Tracker.Example"})

    assert not is_error, text
    assert _touched(fake) == set()
    assert answer["torrents"] == 2
    assert answer["names"] == ["Torrent a", "Torrent b"]
    reaches_more = tracker_change._MAY_REACH_MORE in answer["notes"]
    assert reaches_more is (case == "no single shape")
    assert len(answer["commands"]) == commands
    assert "UNMISTAKABLE" not in text + json.dumps(answer)
    changed: set[str] = set()
    for offered in answer["commands"]:
        touched = _type_into_the_command(
            runner, configure_qbit_backend, offered["command"], announces
        )
        if "torrents" in offered:
            assert len(touched) == offered["torrents"]
        changed |= touched
    assert changed == expected


def test_a_command_that_reaches_further_than_the_count_says_so(
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    configure_qbit_backend: Callable[..., Any],
) -> None:
    announces = {
        _A: f"https://tracker.example/rss/{_KEY}/announce",
        _B: f"https://mirror.example/{_KEY}/announce",
    }
    _serve(monkeypatch, _library(announces))

    is_error, text, answer = _ask({"tracker": "tracker.example"})

    assert not is_error, text
    assert answer["torrents"] == 1
    assert tracker_change._MAY_REACH_MORE in answer["notes"]
    (offered,) = answer["commands"]
    touched = _type_into_the_command(
        runner, configure_qbit_backend, offered["command"], announces
    )
    assert touched == {_A, _B}


def test_addresses_with_no_key_give_no_passkey_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    address = "https://tracker.example/announce"
    _serve(monkeypatch, _library({_A: address, _B: address}))

    is_error, text, answer = _ask({"tracker": "tracker.example"})

    assert not is_error, text
    assert (answer["torrents"], answer["commands"]) == (2, [])


_MOVED_CASES: dict[str, tuple[dict[str, str], tuple[str, ...]]] = {
    "with a key": ({_A: _PATH, _B: _PATH}, ()),
    "with no key": (
        {
            _A: "https://tracker.example/announce",
            _B: "https://tracker.example/announce",
        },
        (),
    ),
    # The command asks which address: one run for each.
    "two addresses": (
        {_A: _PATH, _B: f"https://tracker.example/{_OTHER_KEY}/announce"},
        ("--source-index", "1"),
    ),
}


@pytest.mark.parametrize("case", _MOVED_CASES)
def test_a_new_host_command_is_read_by_the_command_line(
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    configure_qbit_backend: Callable[..., Any],
    case: str,
) -> None:
    announces, extra = _MOVED_CASES[case]
    _serve(monkeypatch, _library(announces))

    is_error, text, answer = _ask(
        {"tracker": "tracker.example", "new_host": "new.example:8443"}
    )

    assert not is_error, text
    assert "UNMISTAKABLE" not in text + json.dumps(answer)
    # Where the key goes is said before the command that takes it there.
    assert list(answer)[-2:] == ["notes", "commands"]
    assert "new.example:8443" in answer["notes"][0]
    prompted = tracker_change._HIDDEN_PROMPT in answer["notes"]
    assert prompted is (case != "with no key")
    (offered,) = answer["commands"]
    words = shlex.split(offered["command"])
    assert words[words.index("--source") + 1] == "tracker.example"
    target = words[words.index("--target") + 1]
    assert target.startswith("https://new.example:8443/announce")
    assert ("{passkey}" in target) == (case != "with no key")
    touched = _type_into_the_command(
        runner, configure_qbit_backend, offered["command"], announces, extra
    )
    assert offered["torrents"] == 2
    assert touched == ({_A, _B} if not extra else {min(touched)})


def test_an_unknown_host_is_said_without_a_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve(monkeypatch, _library({_A: _PATH}))

    is_error, text, answer = _ask(
        {"tracker": "gone.example", "new_host": "new.example"}
    )

    assert not is_error, text
    assert (answer["torrents"], answer["commands"]) == (0, [])


_NOT_A_HOST = {
    "an announce address": _PATH,
    "a bare key": _KEY,
    "a hex key": "0123abcd" * 4,
    "a host and a path": f"tracker.example/{_KEY}",
    "a host and a parameter": f"tracker.example?passkey={_KEY}",
    "a key before the host": f"user:{_KEY}@tracker.example",
    "a key in a label": f"{_KEY}.tracker.example",
    "two words": f"tracker.example {_KEY}",
    "nothing": "",
    "a number": 1234567890123456789,
    "a list": [_KEY],
    "an object": {"passkey": _KEY},
    "a list written as text": f'["{_KEY}"]',
    "a letter of another alphabet": "tr\u0430cker.example",
    "a letter that folds to another": "tracker.\u017fample",
    "a port in other digits": "tracker.example:\u0668\u0660",
}


@pytest.mark.parametrize("parameter", ["tracker", "new_host"])
@pytest.mark.parametrize("value", _NOT_A_HOST.values(), ids=_NOT_A_HOST.keys())
def test_what_is_not_a_bare_host_is_refused_and_not_repeated(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    parameter: str,
    value: object,
) -> None:
    logins: list[bool] = []
    monkeypatch.setattr(
        app_services, "create_qbit_client", lambda: logins.append(True)
    )
    caplog.set_level(logging.DEBUG)

    is_error, text, _ = _ask({"tracker": "tracker.example", parameter: value})

    assert is_error and logins == []
    if value != "":
        printed = capsys.readouterr()
        said = text + caplog.text + printed.out + printed.err
        assert str(value) not in said
        assert _KEY not in said


@pytest.mark.parametrize("parameter", ["tracker", "new_host"])
def test_an_internationalized_name_is_taken_in_its_ascii_form(
    monkeypatch: pytest.MonkeyPatch, parameter: str
) -> None:
    _serve(monkeypatch, _library({_A: _PATH}))
    name = "торрентыфильмы.example"
    written = name.encode("idna").decode()
    arguments = {"tracker": "tracker.example", parameter: name}

    is_error, refusal, _ = _ask(arguments)
    assert is_error and "xn--" in refusal

    is_error, text, _ = _ask({**arguments, parameter: written})
    assert not is_error, text


def test_the_current_host_is_not_a_new_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _library({_A: _PATH})
    _serve(monkeypatch, fake)

    is_error, _, _ = _ask(
        {"tracker": "tracker.example", "new_host": "TRACKER.example"}
    )

    assert is_error and fake.calls == []


def test_a_key_taken_for_a_path_word_is_never_repeated() -> None:
    """A short key, or one of letters alone, is no certain key: the command
    then names no address."""
    for segment in ("abc123", "abcdefghijklmnopqrstuvwx", "a-1" * 8):
        fake = _library({_A: f"https://tracker.example/{segment}/announce"})

        answer = tracker_change.prepare(fake, "tracker.example")

        assert segment not in json.dumps(answer)


@pytest.mark.parametrize("new_host", [None, "moved.example"])
@pytest.mark.parametrize("case", ["a key in the path", "no single shape"])
def test_each_tracker_command_names_the_instance(
    monkeypatch: pytest.MonkeyPatch, case: str, new_host: str | None
) -> None:
    monkeypatch.setenv("QBIT_INSTANCES", "default,box")
    monkeypatch.setenv("QBIT_DEFAULT_INSTANCE", "box")

    answer = tracker_change.prepare(
        _library(_KEY_CASES[case][0]), "tracker.example", new_host
    )

    assert answer["commands"]
    for offered in answer["commands"]:
        assert shlex.split(offered["command"])[3:5] == ["--instance", "box"]

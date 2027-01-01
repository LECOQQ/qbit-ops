"""Tests of the changes an MCP client can prepare and the user approves."""

from __future__ import annotations

import asyncio
import json
import logging
import shlex
import sys
import threading
import unicodedata
from collections.abc import Awaitable, Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip(
    "mcp", reason="the MCP SDK is an optional extra (qbit-ops[mcp])"
)

from mcp import Client  # noqa: E402
from mcp.types import (  # noqa: E402
    ElicitationCapability,
    ElicitResult,
    InputRequiredResult,
    UrlElicitationCapability,
)
from typer.testing import CliRunner  # noqa: E402

from qbit_core.config import QbitConfig  # noqa: E402
from qbit_core.errors import QbitConnectionError  # noqa: E402
from qbit_core.qbit.client import (  # noqa: E402
    create_qbit_client,
    send_once,
)
from qbit_ops import app_services, changes_store  # noqa: E402
from qbit_ops.cli.app import app as cli_app  # noqa: E402
from qbit_ops.mcp import actions, server  # noqa: E402
from tests.support import (  # noqa: E402
    FakeQbitClient,
    make_torrent,
    mutating_client_methods,
)

# The handshake revisions ask in the middle of the call; 2026-07-28 answers
# with the question and takes the answer in a second call.
_MODES = ("legacy", "auto")
_SECRET = "UNMISTAKABLE-mcp-secret"
_FIRST, _SECOND, _STOPPED, _OTHER = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)
_APPROVE = ElicitResult(action="accept", content={"apply": True})


class _User:
    """What the client shows and what comes back."""

    def __init__(
        self,
        answer: ElicitResult = _APPROVE,
        meanwhile: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.answer = answer
        self.meanwhile = meanwhile
        self.asked: list[str] = []

    async def __call__(self, context: Any, params: Any) -> ElicitResult:
        self.asked.append(params.message)
        if self.meanwhile is not None:
            await self.meanwhile()
        return self.answer


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def own_journal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Clock]:
    ticking = _Clock()
    monkeypatch.setattr(server, "_plans", actions.PlanStore(ticking))
    server._cached_client = server._refused_login = None
    yield ticking
    server._cached_client = server._refused_login = None


def _torrents() -> list[dict[str, Any]]:
    common = {"category": "movies", "dl_limit": 0, "up_limit": 0}
    return [
        make_torrent(hash=_FIRST, name="First", tags="old", **common),
        make_torrent(hash=_SECOND, name="Second", tags="old", **common),
        make_torrent(
            hash=_STOPPED, name="Third", state="pausedUP", tags="", **common
        ),
        make_torrent(hash=_OTHER, name="Elsewhere", category="music"),
    ]


def _serve(
    monkeypatch: pytest.MonkeyPatch, client: FakeQbitClient | None = None
) -> FakeQbitClient:
    fake = client or FakeQbitClient(torrents=_torrents())
    monkeypatch.setattr(app_services, "create_qbit_client", lambda: fake)
    return fake


def _library_named(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> FakeQbitClient:
    """One torrent called `name`, announcing to `tracker.example`."""
    return _serve(
        monkeypatch,
        FakeQbitClient(
            torrents=[make_torrent(hash=_FIRST, name=name)],
            trackers_by_hash={
                _FIRST: [{"url": "https://tracker.example/announce"}]
            },
        ),
    )


def _mutations(fake: FakeQbitClient) -> list[tuple[str, Any]]:
    names = mutating_client_methods()
    return [
        (name, (args, kwargs))
        for name, args, kwargs in fake.calls
        if name in names
    ]


def _run[T](
    use: Callable[[Client], Awaitable[T]],
    *,
    user: _User | None = None,
    mode: str = "auto",
    changes: bool = True,
    **options: Any,
) -> T:
    offered = server.build_server(allow_changes=changes)

    async def session() -> T:
        async with Client(
            offered, mode=mode, elicitation_callback=user, **options
        ) as client:
            return await use(client)

    return asyncio.run(session())


def _text(result: Any) -> str:
    return " ".join(getattr(item, "text", "") for item in result.content)


async def _preview(client: Client, **arguments: Any) -> dict[str, Any]:
    result = await client.call_tool("preview_action", arguments)
    assert not result.is_error, _text(result)
    return result.structured_content


async def _apply(client: Client, plan_id: str) -> Any:
    return await client.call_tool("apply_action", {"plan_id": plan_id})


_PAUSE = {"action": "pause", "category": "movies"}

# arguments, the hashes a change goes to, the calls it makes
_CHANGES: dict[str, tuple[dict[str, Any], list[str], list[str]]] = {
    "pause": (_PAUSE, [_FIRST, _SECOND], ["torrents_pause"]),
    "start": (
        {"action": "start", "category": "movies"},
        [_STOPPED],
        ["torrents_start"],
    ),
    "reannounce": (
        {"action": "reannounce", "category": "movies"},
        [_FIRST, _SECOND, _STOPPED],
        ["torrents_reannounce"],
    ),
    "tag_add": (
        {"action": "tag_add", "category": "movies", "tags": ["new"]},
        [_FIRST, _SECOND, _STOPPED],
        ["torrents_add_tags"],
    ),
    "tag_remove": (
        {"action": "tag_remove", "category": "movies", "tags": ["old"]},
        [_FIRST, _SECOND],
        ["torrents_remove_tags"],
    ),
    "throttle": (
        {
            "action": "throttle",
            "category": "movies",
            "upload_limit": "500KB",
        },
        [_FIRST, _SECOND, _STOPPED],
        ["torrents_set_upload_limit"],
    ),
}


def _sent_hashes(call: tuple[tuple[Any, ...], dict[str, Any]]) -> list[str]:
    args, kwargs = call
    return list(kwargs.get("torrent_hashes", args[0] if args else []))


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("change", _CHANGES.values(), ids=_CHANGES)
def test_an_approved_change_goes_to_the_previewed_torrents(
    monkeypatch: pytest.MonkeyPatch,
    change: tuple[dict[str, Any], list[str], list[str]],
    mode: str,
) -> None:
    arguments, hashes, methods = change
    fake = _serve(monkeypatch)
    user = _User()

    async def use(client: Client) -> tuple[Any, Any, str]:
        previewed = await _preview(client, **arguments)
        assert _mutations(fake) == [] and user.asked == []
        # The library moves between the preview and the approval.
        fake.torrents.append(
            make_torrent(
                hash="e" * 40, name="Late", category="movies", tags="old"
            )
        )
        fake.torrents.remove(
            next(t for t in fake.torrents if t["hash"] == hashes[0])
        )
        result = await _apply(client, previewed["plan_id"])
        return previewed, result.structured_content, client.protocol_version

    previewed, applied, version = _run(use, user=user, mode=mode)

    assert (version >= "2026-07-28") is (mode == "auto")
    assert previewed["will_change"] == len(hashes)
    assert len(user.asked) == 1
    assert applied["status"] == "sent"
    assert applied["gone"] == 1
    made = _mutations(fake)
    assert [name for name, _ in made] == methods
    assert [sorted(_sent_hashes(call)) for _, call in made] == [hashes]


@pytest.mark.parametrize("during", ["torrents_info", "torrents_pause"])
def test_a_tool_call_waits_for_the_one_that_uses_the_client(
    monkeypatch: pytest.MonkeyPatch, during: str
) -> None:
    fake = _serve(monkeypatch)
    others: list[threading.Thread] = []
    waited: list[bool] = []
    answer = getattr(fake, during)

    def asked_meanwhile(*args: Any, **kwargs: Any) -> Any:
        entered = threading.Event()
        use = {"target": server._answer, "args": (lambda _: entered.set(),)}
        others.append(threading.Thread(**use))
        others[-1].start()
        waited.append(not entered.wait(0.2))
        return answer(*args, **kwargs)

    async def use(client: Client) -> Any:
        previewed = await _preview(client, **_PAUSE)
        setattr(fake, during, asked_meanwhile)
        return await _apply(client, previewed["plan_id"])

    result = _run(use, user=_User())

    for other in others:
        other.join(5)
    assert result.structured_content["status"] == "sent"
    assert waited and all(waited)
    assert not any(other.is_alive() for other in others)


@pytest.mark.parametrize("tool", ["library_summary", "apply_action"])
def test_a_call_cancelled_while_it_waits_asks_nothing(
    monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    fake = _serve(monkeypatch)

    async def use(client: Client) -> None:
        plan_id = (await _preview(client, **_PAUSE))["plan_id"]
        fake.calls.clear()
        with server._client_in_use:
            given = {"plan_id": plan_id} if tool == "apply_action" else {}
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(client.call_tool(tool, given), 0.3)
            # Answered once the cancellation, sent before, has been read.
            await client.list_tools()

    # As over stdio: the other mode calls the server with no message sent.
    _run(use, user=_User(), mode="legacy")

    assert fake.calls == []


_REFUSING = {
    "declined": ElicitResult(action="decline"),
    "cancelled": ElicitResult(action="cancel"),
    "left unchecked": ElicitResult(action="accept", content={"apply": False}),
    "empty form": ElicitResult(action="accept", content={}),
    "a word": ElicitResult(action="accept", content={"apply": "yes"}),
    "a number": ElicitResult(action="accept", content={"apply": 1}),
    "another field": ElicitResult(action="accept", content={"confirm": True}),
    "no content": ElicitResult(action="accept"),
}


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("answer", _REFUSING.values(), ids=_REFUSING)
def test_nothing_is_applied_without_the_users_yes(
    monkeypatch: pytest.MonkeyPatch, answer: ElicitResult, mode: str
) -> None:
    fake = _serve(monkeypatch)
    user = _User(answer)

    async def use(client: Client) -> None:
        plan_id = (await _preview(client, **_PAUSE))["plan_id"]
        first = await _apply(client, plan_id)
        assert first.is_error or (
            first.structured_content["status"] == "not_applied"
        )
        # The same plan is not put to the user a second time.
        user.answer = _APPROVE
        assert (await _apply(client, plan_id)).is_error

    _run(use, user=user, mode=mode)

    assert len(user.asked) == 1
    assert _mutations(fake) == []
    assert changes_store.read_journal() == []


_DEAF = {
    "no elicitation": {},
    "links only": {
        "user": _User(),
        "elicitation_capabilities": ElicitationCapability(
            url=UrlElicitationCapability()
        ),
    },
}


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("client_has", _DEAF.values(), ids=_DEAF)
def test_a_client_that_cannot_ask_gets_the_command(
    monkeypatch: pytest.MonkeyPatch,
    client_has: dict[str, Any],
    mode: str,
) -> None:
    fake = _serve(monkeypatch)

    async def use(client: Client) -> Any:
        plan_id = (await _preview(client, **_PAUSE))["plan_id"]
        result = await _apply(client, plan_id)
        assert (await _apply(client, plan_id)).is_error
        return result.structured_content

    answer = _run(use, mode=mode, **client_has)

    assert answer["status"] == "not_applied"
    assert answer["command"] == "qbit-ops torrents pause --category movies"
    assert _mutations(fake) == []
    assert changes_store.read_journal() == []


@pytest.mark.parametrize("mode", _MODES)
def test_an_unknown_used_or_expired_plan_applies_nothing(
    monkeypatch: pytest.MonkeyPatch, clock: _Clock, mode: str
) -> None:
    fake = _serve(monkeypatch)
    user = _User()

    async def use(client: Client) -> None:
        assert (await _apply(client, "never-made")).is_error
        used = (await _preview(client, **_PAUSE))["plan_id"]
        assert not (await _apply(client, used)).is_error
        again = await _apply(client, used)
        # A cancelled call used its plan too: look before preparing again.
        assert again.is_error and "find_torrents" in _text(again)
        late = (await _preview(client, **_PAUSE))["plan_id"]
        clock.now += actions.PLAN_SECONDS
        assert (await _apply(client, late)).is_error

    _run(use, user=user, mode=mode)

    assert len(user.asked) == 1
    assert len(_mutations(fake)) == 1


@pytest.mark.parametrize("mode", _MODES)
def test_a_plan_that_expires_while_the_user_decides_applies_nothing(
    monkeypatch: pytest.MonkeyPatch, clock: _Clock, mode: str
) -> None:
    fake = _serve(monkeypatch)

    async def wait() -> None:
        clock.now += actions.PLAN_SECONDS

    async def use(client: Client) -> None:
        plan_id = (await _preview(client, **_PAUSE))["plan_id"]
        assert (await _apply(client, plan_id)).is_error

    _run(use, user=_User(meanwhile=wait), mode=mode)

    assert _mutations(fake) == []


@pytest.mark.parametrize("mode", _MODES)
def test_two_calls_at_once_ask_and_apply_once(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    fake = _serve(monkeypatch)

    async def think() -> None:
        await asyncio.sleep(0.2)

    user = _User(meanwhile=think)

    async def use(client: Client) -> list[Any]:
        plan_id = (await _preview(client, **_PAUSE))["plan_id"]
        both = await asyncio.gather(
            _apply(client, plan_id), _apply(client, plan_id)
        )
        return list(both)

    results = _run(use, user=user, mode=mode)

    assert sorted(result.is_error for result in results) == [False, True]
    assert len(user.asked) == 1
    assert len(_mutations(fake)) == 1


def test_an_answer_sent_twice_applies_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _serve(monkeypatch)

    async def use(client: Client) -> tuple[Any, Any]:
        plan_id = (await _preview(client, **_PAUSE))["plan_id"]
        call = ("apply_action", {"plan_id": plan_id})
        asked = await client.session.call_tool(*call, allow_input_required=True)
        assert isinstance(asked, InputRequiredResult) and asked.input_requests
        answered: dict[str, Any] = {
            "input_responses": dict.fromkeys(asked.input_requests, _APPROVE),
            "request_state": asked.request_state,
        }
        first = await client.session.call_tool(*call, **answered)
        return first, await client.session.call_tool(*call, **answered)

    first, again = _run(use, user=_User())

    assert not first.is_error and again.is_error
    assert len(_mutations(fake)) == 1


_NO_ANSWERS = ("declined", "cancelled", "left unchecked")


@pytest.mark.parametrize("answer", _NO_ANSWERS)
def test_a_yes_replayed_after_a_refusal_applies_nothing(
    monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    fake = _serve(monkeypatch)

    async def use(client: Client) -> Any:
        plan_id = (await _preview(client, **_PAUSE))["plan_id"]
        call = ("apply_action", {"plan_id": plan_id})
        asked = await client.session.call_tool(*call, allow_input_required=True)
        assert isinstance(asked, InputRequiredResult) and asked.input_requests
        for said in (_REFUSING[answer], _APPROVE):
            replayed = await client.session.call_tool(
                *call,
                input_responses=dict.fromkeys(asked.input_requests, said),
                request_state=asked.request_state,
            )
        return replayed

    assert _run(use, user=_User()).is_error
    assert _mutations(fake) == []


class _Addressed(FakeQbitClient):
    """A client that says which qBittorrent it talks to."""

    def __init__(self, host: str) -> None:
        super().__init__(torrents=_torrents())
        self.host = host


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("moved", [True, False], ids=["moved", "reconnected"])
def test_a_plan_applies_only_to_the_qbittorrent_it_was_made_on(
    monkeypatch: pytest.MonkeyPatch, moved: bool, mode: str
) -> None:
    address = "http://first.invalid:8080"
    first = _Addressed(address)
    second = _Addressed("http://second.invalid:8080" if moved else address)
    current = [first]
    monkeypatch.setattr(app_services, "create_qbit_client", lambda: current[0])
    said: list[str] = []

    async def reconnect() -> None:
        current[0] = second
        server._drop_client()
        said.append(repr(list(server._plans._plans.values())))

    async def use(client: Client) -> Any:
        previewed = await _preview(client, **_PAUSE)
        said.append(json.dumps(previewed))
        result = await _apply(client, previewed["plan_id"])
        said.append(_text(result))
        return result.structured_content

    answer = _run(use, user=_User(meanwhile=reconnect), mode=mode)

    assert answer["status"] == ("not_applied" if moved else "sent")
    assert _mutations(first) == []
    assert len(_mutations(second)) == (0 if moved else 1)
    assert "invalid:8080" not in " ".join(said)


def test_a_connection_lost_before_the_send_says_nothing_was_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _serve(monkeypatch)
    count = actions.count_listed

    def refused() -> Any:
        raise QbitConnectionError("Connection refused.")

    def lose(client: Any, planned: Any) -> int:
        listed = count(client, planned)
        server._drop_client()
        monkeypatch.setattr(app_services, "create_qbit_client", refused)
        return listed

    monkeypatch.setattr(actions, "count_listed", lose)

    async def use(client: Client) -> Any:
        plan_id = (await _preview(client, **_PAUSE))["plan_id"]
        return await _apply(client, plan_id)

    result = _run(use, user=_User())

    assert result.is_error and "Nothing was sent." in _text(result)
    assert _mutations(fake) == []


def test_an_answer_to_one_plan_never_applies_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _serve(monkeypatch)

    async def use(client: Client) -> None:
        one = (await _preview(client, **_PAUSE))["plan_id"]
        other = (
            await _preview(client, action="reannounce", category="movies")
        )["plan_id"]
        asked = await client.session.call_tool(
            "apply_action", {"plan_id": one}, allow_input_required=True
        )
        assert isinstance(asked, InputRequiredResult) and asked.input_requests
        approval: dict[str, Any] = dict.fromkeys(asked.input_requests, _APPROVE)
        # Unasked: an answer the client volunteers is not taken.
        volunteered = await client.session.call_tool(
            "apply_action",
            {"plan_id": other},
            input_responses=approval,
            allow_input_required=True,
        )
        assert isinstance(volunteered, InputRequiredResult)
        for state in (asked.request_state, "forged"):
            with pytest.raises(Exception, match="requestState"):
                await client.session.call_tool(
                    "apply_action",
                    {"plan_id": other},
                    input_responses=approval,
                    request_state=state,
                )

    _run(use, user=_User())

    assert _mutations(fake) == []


_UNBOUNDED_OR_FOREIGN: dict[str, dict[str, Any]] = {
    "no filter": {"action": "pause"},
    "a false switch": {"action": "pause", "stalled": False},
    "a null filter": {"action": "pause", "category": None},
    "an empty text": {"action": "pause", "category": ""},
    "a blank tracker": {"action": "pause", "tracker": "  "},
    "all": {"action": "pause", "all": True},
    "hashes": {"action": "pause", "hashes": [_FIRST]},
    "a confirmation": {**_PAUSE, "confirm": True},
    "delete": {"action": "delete", "category": "movies"},
    "category": {"action": "category_set", "category": "movies"},
    "another name": {"action": "resume", "category": "movies"},
    "no tags": {"action": "tag_add", "category": "movies"},
    "an empty list": {"action": "tag_remove", "name_contains": "a", "tags": []},
    "blank tags": {"action": "tag_remove", "name_contains": "a", "tags": [" "]},
    "a comma alone": {"action": "tag_add", "category": "movies", "tags": [","]},
    "a line break": {
        "action": "tag_add",
        "category": "movies",
        "tags": ["a\nb"],
    },
    "a long tag": {
        "action": "tag_add",
        "category": "movies",
        "tags": ["a" * 65],
    },
    "many tags": {
        "action": "tag_add",
        "category": "movies",
        "tags": [str(number) for number in range(11)],
    },
    # A tag the question could not show as it would be written.
    **{
        f"a tag shown as {what}": {
            "action": "tag_add",
            "category": "movies",
            "tags": [tag],
        }
        for what, tag in {
            "an address": "https://tracker.example/x",
            "a magnet link": f"magnet:?xt=urn:btih:{_FIRST}",
            "a key": f"passkey={_SECRET}-0001",
            "a login": "user:pw@host",
            "a filler": "old\u3164",
            "a blank": "old\u2800",
            "a joiner": "old\u034f",
            "a selector": "old\ufe0f",
            "a space": "two\u00a0words",
        }.items()
    },
    "tags to pause": {**_PAUSE, "tags": []},
    "no limit": {"action": "throttle", "category": "movies"},
    "a zero limit": {
        "action": "throttle",
        "category": "movies",
        "upload_limit": "0",
    },
    "no unit": {
        "action": "throttle",
        "category": "movies",
        "download_limit": "500",
    },
    "a limit to pause": {**_PAUSE, "upload_limit": "1MB"},
}


@pytest.mark.parametrize(
    "arguments", _UNBOUNDED_OR_FOREIGN.values(), ids=_UNBOUNDED_OR_FOREIGN
)
def test_a_request_without_a_bounded_change_calls_nothing(
    monkeypatch: pytest.MonkeyPatch, arguments: dict[str, Any]
) -> None:
    fake = _serve(monkeypatch)
    logins: list[bool] = []
    monkeypatch.setattr(
        app_services,
        "create_qbit_client",
        lambda: logins.append(True) or fake,
    )

    async def use(client: Client) -> Any:
        return await client.call_tool("preview_action", arguments)

    assert _run(use).is_error
    assert logins == [] and fake.calls == []


@pytest.mark.parametrize(
    "extra", [{"confirm": True}, {"hashes": [_OTHER]}, {"category": "music"}]
)
def test_apply_takes_the_plan_id_alone(
    monkeypatch: pytest.MonkeyPatch, extra: dict[str, Any]
) -> None:
    fake = _serve(monkeypatch)

    async def use(client: Client) -> Any:
        plan_id = (await _preview(client, **_PAUSE))["plan_id"]
        return await client.call_tool(
            "apply_action", {"plan_id": plan_id, **extra}
        )

    assert _run(use, user=_User()).is_error
    assert _mutations(fake) == []


def test_a_change_of_nothing_keeps_no_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve(monkeypatch)

    async def use(client: Client) -> dict[str, Any]:
        return await _preview(client, action="start", category="music")

    answer = _run(use)

    assert answer["will_change"] == 0
    assert answer["unchanged"] == {"already_running": 1}
    assert "plan_id" not in answer


def test_old_plans_make_room_for_new_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _serve(monkeypatch)

    async def use(client: Client) -> None:
        plans = [
            (await _preview(client, **_PAUSE))["plan_id"]
            for _ in range(actions.MAX_PLANS + 1)
        ]
        assert (await _apply(client, plans[0])).is_error
        assert not (await _apply(client, plans[1])).is_error

    _run(use, user=_User())

    assert len(_mutations(fake)) == 1


def test_changes_are_offered_only_when_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _serve(monkeypatch)

    async def look(client: Client) -> Any:
        return (await client.list_tools()).tools, client.instructions

    read_tools, read_words = _run(look, changes=False)
    all_tools, all_words = _run(look)

    async def call(client: Client) -> None:
        for name, arguments in (
            ("preview_action", _PAUSE),
            ("apply_action", {"plan_id": "x"}),
        ):
            try:
                result = await client.call_tool(name, arguments)
            except Exception:
                continue
            assert result.is_error

    _run(call, changes=False, user=_User())

    names = {tool.name for tool in read_tools}
    assert {tool.name for tool in all_tools} - names == {
        "preview_action",
        "apply_action",
    }
    assert read_words != all_words
    assert server.server.instructions == read_words
    assert {
        tool.name: tool.annotations.read_only_hint for tool in all_tools
    } == {
        **dict.fromkeys(names | {"preview_action"}, True),
        "apply_action": False,
    }
    assert [
        t.name for t in all_tools if t.annotations.destructive_hint is True
    ] == ["apply_action"]
    assert fake.calls == []


def test_the_actions_offered_are_a_closed_list() -> None:
    async def use(client: Client) -> Any:
        return (await client.list_tools()).tools

    preview = next(t for t in _run(use) if t.name == "preview_action")
    offered = preview.input_schema["properties"]["action"]["enum"]

    assert offered == [
        "pause",
        "start",
        "reannounce",
        "tag_add",
        "tag_remove",
        "throttle",
    ]


@pytest.mark.parametrize(
    "arguments", [["--allow-change"], ["--allow-changes", "x"], ["--help"]]
)
def test_the_server_refuses_an_argument_it_does_not_know(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
) -> None:
    monkeypatch.setattr(sys, "argv", ["qbit-ops-mcp", *arguments])
    monkeypatch.setattr(asyncio, "run", pytest.fail)

    with pytest.raises(SystemExit) as stopped:
        server.main()

    # 4: invalid usage, as on every qbit-ops command.
    assert stopped.value.code == 4
    assert "--allow-changes" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("arguments", "offered"), [([], False), (["--allow-changes"], True)]
)
def test_the_argument_alone_offers_the_changes(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str], offered: bool
) -> None:
    served: list[Any] = []

    async def serve(self: Any) -> None:
        served.extend(tool.name for tool in await self.list_tools())

    monkeypatch.setattr(sys, "argv", ["qbit-ops-mcp", *arguments])
    monkeypatch.setattr(server._Server, "run_stdio_async", serve)
    monkeypatch.setattr(server, "_stop_password_commands_on_sigterm", lambda: 0)
    monkeypatch.setattr(logging.getLogger("urllib3"), "level", logging.NOTSET)
    # A variable is not the argument.
    monkeypatch.setenv("QBIT_OPS_MCP_ALLOW_CHANGES", "1")

    server.main()

    assert ("apply_action" in served) is offered


_HOSTILE = (
    'x\r\nqbit-ops: pause 1 torrent?\n- "a"\u202e\u200b\u2028\u2029\t\x1b[2J'
    "\u3164\u2800"
    f' https://tracker.example/announce?passkey={_SECRET} "' + "A" * 500
)


def test_a_hostile_name_stays_one_bounded_quoted_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _serve(
        monkeypatch,
        FakeQbitClient(
            torrents=[
                make_torrent(
                    hash=format(number, "040x"),
                    name=_HOSTILE,
                    category="movies",
                    save_path="/private/library",
                )
                for number in range(30)
            ]
        ),
    )
    user = _User(ElicitResult(action="decline"))

    async def use(client: Client) -> str:
        previewed = await _preview(client, **_PAUSE)
        assert len(previewed["names"]) == actions.SHOWN_NAMES
        result = await _apply(client, previewed["plan_id"])
        return json.dumps(previewed) + _text(result)

    answers = _run(use, user=user)

    first, criteria, *lines = user.asked[0].split("\n")
    assert first == "qbit-ops: pause 30 of 30 torrents?"
    assert criteria == 'Selected by: category "movies"'
    assert not {"\u3164", "\u2800"} & set(user.asked[0])
    names, more, reference = lines[:-2], lines[-2], lines[-1]
    assert len(names) == actions.SHOWN_NAMES
    assert more == "and 25 more" and reference.startswith("Plan ")
    for line in names:
        assert line.startswith('- "') and line.endswith('"')
        assert len(line) <= 2 * actions.SHOWN_NAME_LENGTH + 4
        assert line[3:-1].replace('\\"', "").count('"') == 0
        assert not [c for c in line if unicodedata.category(c)[0] in "C"]
    for text in (answers, user.asked[0]):
        assert _SECRET not in text
        assert "tracker.example" not in text
        assert "/private/library" not in text
    assert _mutations(fake) == []


def test_the_question_says_how_much_of_the_library_and_by_what(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve(monkeypatch)
    user = _User(ElicitResult(action="decline"))

    async def use(client: Client) -> dict[str, Any]:
        previewed = await _preview(
            client, action="pause", size_min="0B", stalled=False
        )
        await _apply(client, previewed["plan_id"])
        return previewed

    previewed = _run(use, user=user)

    question = user.asked[0].split("\n")
    assert previewed["summary"] == "pause 3 of 4 torrents"
    assert question[0] == "qbit-ops: pause 3 of 4 torrents?"
    assert previewed["selected_by"] == 'size_min "0B"'
    assert question[1] == f"Selected by: {previewed['selected_by']}"


def test_the_criteria_are_one_cleaned_bounded_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _library_named(monkeypatch, _HOSTILE)
    user = _User(ElicitResult(action="decline"))

    async def use(client: Client) -> None:
        previewed = await _preview(
            client,
            action="pause",
            name_contains=_HOSTILE,
            tracker=f"https://tracker.example/{_SECRET}/announce",
        )
        await _apply(client, previewed["plan_id"])

    _run(use, user=user)

    criteria = user.asked[0].split("\n")[1]
    assert criteria.startswith("Selected by: name_contains ")
    assert criteria.endswith('tracker "tracker.example"')
    assert len(criteria) <= 4 * actions.SHOWN_NAME_LENGTH
    assert _SECRET not in criteria
    assert not {"\u3164", "\u2800"} & set(criteria)
    assert not [c for c in criteria if unicodedata.category(c)[0] in "C"]
    assert _mutations(fake) == []


def test_a_tag_is_shown_in_full(monkeypatch: pytest.MonkeyPatch) -> None:
    _serve(monkeypatch)
    user = _User(ElicitResult(action="decline"))
    tag = "x" * (actions.MAX_TAG_LENGTH - 4) + "KEEP"

    async def use(client: Client) -> Any:
        previewed = await _preview(
            client, action="tag_add", category="movies", tags=[tag]
        )
        await _apply(client, previewed["plan_id"])
        return previewed["tags"]

    assert _run(use, user=user) == [tag]
    assert f'Tags: "{tag}"' in user.asked[0].split("\n")


def test_a_tag_to_remove_may_be_a_link(monkeypatch: pytest.MonkeyPatch) -> None:
    link = f"https://tracker.example/{_SECRET}/announce?{'x' * 64}"
    fake = _serve(
        monkeypatch,
        FakeQbitClient(
            torrents=[make_torrent(hash=_FIRST, name="First", tags=link)]
        ),
    )
    user = _User()

    async def use(client: Client) -> Any:
        previewed = await _preview(
            client, action="tag_remove", name_contains="first", tags=[link]
        )
        applied = await _apply(client, previewed["plan_id"])
        return previewed, applied.structured_content["status"]

    previewed, status = _run(use, user=user)

    assert status == "sent"
    assert [tags for _, tags in fake.removed_tags] == [[link]]
    assert _SECRET not in str(previewed) + user.asked[0]


def test_a_comma_separates_the_tags_of_a_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _serve(monkeypatch)
    user = _User()

    async def use(client: Client) -> Any:
        previewed = await _preview(
            client, action="tag_add", category="movies", tags=["keep, linux"]
        )
        await _apply(client, previewed["plan_id"])
        return previewed["tags"]

    assert _run(use, user=user) == ["keep", "linux"]
    assert 'Tags: "keep", "linux"' in user.asked[0].split("\n")
    assert [tags for _, tags in fake.added_tags] == [["keep", "linux"]]


def test_the_question_says_the_tags_and_the_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve(monkeypatch)
    user = _User(ElicitResult(action="decline"))

    async def use(client: Client) -> None:
        for arguments in (
            _CHANGES["tag_add"][0],
            {**_CHANGES["throttle"][0], "download_limit": "unlimited"},
        ):
            if "download_limit" in arguments:
                arguments = {**arguments, "upload_limit": "1MB"}
            plan_id = (await _preview(client, **arguments))["plan_id"]
            await _apply(client, plan_id)

    _run(use, user=user)

    tagged, limited = (message.split("\n") for message in user.asked)
    assert 'Tags: "new"' in tagged
    assert any("1000000 B/s" in line for line in limited)
    assert any("unlimited" in line for line in limited)


_FILTERED: dict[str, dict[str, Any]] = {
    "every kind": {
        "action": "pause",
        "state_group": "seeding",
        "category": "movies",
        "name_contains": "a (b) [c] #? * {d}",
        "tag": "-dash",
        "ratio_min": 0.5,
        "size_min": "1KB",
        "stalled": False,
    },
    "tags": {
        "action": "tag_add",
        "category": "movies",
        "tags": ["-n", "two words", "it (s)"],
    },
    "both limits": {
        "action": "throttle",
        "category": "movies",
        "download_limit": "1MB",
        "upload_limit": "unlimited",
    },
    "a tracker": {
        "action": "reannounce",
        "tracker": f"https://tracker.example/{_SECRET}/announce",
    },
}


@pytest.mark.parametrize("arguments", _FILTERED.values(), ids=_FILTERED)
def test_the_command_previews_the_same_change(
    monkeypatch: pytest.MonkeyPatch,
    runner: CliRunner,
    configure_qbit_backend: Callable[..., Any],
    arguments: dict[str, Any],
) -> None:
    torrents = _torrents()
    torrents[0].update(name="a (b) [c] #? * {d} 1", tags="-dash")
    trackers = {
        _FIRST: [{"url": f"https://tracker.example/{_SECRET}/announce"}]
    }
    _serve(
        monkeypatch,
        FakeQbitClient(torrents=torrents, trackers_by_hash=trackers),
    )

    async def use(client: Client) -> dict[str, Any]:
        return await _preview(client, **arguments)

    previewed = _run(use)
    words = shlex.split(previewed["command"])

    assert words[0] == "qbit-ops" and "--no-dry-run" not in words
    # cmd.exe keeps single quotes as part of the value.
    assert "'" not in previewed["command"]
    assert _SECRET not in previewed["command"]
    cli_fake = FakeQbitClient(torrents=torrents, trackers_by_hash=trackers)
    configure_qbit_backend(client=cli_fake)
    end = words.index("--") if "--" in words else len(words)
    ran = runner.invoke(
        cli_app, [*words[1:end], "--format", "json", *words[end:]]
    )

    assert ran.exit_code == 0, ran.output
    report = json.loads(ran.stdout)
    kept = server._plans.take(previewed["plan_id"])
    assert kept is not None
    assert report["hashes"] == [change.hash for change in kept.plan.changes]
    assert report["skipped"] == sum(previewed["unchanged"].values())
    assert report.get("tags", []) == list(kept.plan.tags)
    for limit in ("download_limit", "upload_limit"):
        assert report.get(limit) == getattr(kept.plan, limit)
    assert _mutations(cli_fake) == []


@pytest.mark.parametrize(
    "text",
    [
        "a\u202eb",
        "a\nb",
        "passkey=12345678abc",
        # Read otherwise by PowerShell, cmd or fish.
        *("a & b", "a|b", "a;b", "a<b", "a>b", "$x", "50%", "a^b", "a\\"),
        *('a"b', "it's", "a`b", "a,b", "@x", "x\u2019y", "x\u201dy"),
        "a --yes",
        # Read inside double quotes by bash, and by cmd with expansion on.
        "a!b",
    ],
)
def test_a_value_a_command_cannot_carry_gives_none(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    _library_named(monkeypatch, text)

    async def use(client: Client) -> dict[str, Any]:
        return await _preview(client, action="pause", name_contains=text)

    assert _run(use)["command"] is None


def test_a_tag_a_shell_would_split_gives_no_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve(monkeypatch)

    async def use(client: Client) -> dict[str, Any]:
        return await _preview(
            client, action="tag_add", category="movies", tags=["a & b"]
        )

    previewed = _run(use)

    assert previewed["command"] is None and previewed["plan_id"]


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize(
    ("failure", "said"),
    [(ConnectionError, "unknown"), (RuntimeError, "not_applied")],
)
def test_a_change_that_fails_is_said_so_in_our_own_words(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    failure: type[Exception],
    said: str,
) -> None:
    fake = _serve(monkeypatch)
    fake.add_tags_error = failure(f"/announce/{_SECRET}")

    async def use(client: Client) -> Any:
        plan_id = (await _preview(client, **_CHANGES["tag_add"][0]))["plan_id"]
        return await _apply(client, plan_id)

    result = _run(use, user=_User(), mode=mode)

    assert result.structured_content["status"] == said
    assert _SECRET not in _text(result)
    assert len(_mutations(fake)) == 1


class _Cutting(BaseHTTPRequestHandler):
    """A qBittorrent that takes a change, then gives no usable answer."""

    server: _CuttingServer

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _reply(self, body: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Set-Cookie", "SID=fake; path=/")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body.encode())

    def do_HEAD(self) -> None:
        self._reply("")

    def do_GET(self) -> None:
        self.do_POST()

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = self.path.split("?")[0].removeprefix("/api/v2/")
        self.server.requests.append(path)
        if path == "auth/login":
            again = self.server.requests.count(path) > 1
            self._reply("Fails." if again else "Ok.")
        elif path == "app/webapiVersion":
            self._reply("2.11.0")
        elif self.server.locked_by_a_change and self.server.changes:
            self._reply("", 403)
        elif path == "torrents/info":
            if self.server.failing_reads:
                self.server.failing_reads -= 1
                self._reply("", 500)
            else:
                self._reply(json.dumps(_torrents()[:2]))
        else:
            self.server.changes.append(path)
            if self.server.status:
                self._reply("", self.server.status)
            self.close_connection = True


class _CuttingServer(ThreadingHTTPServer):
    daemon_threads = True
    status = 0
    failing_reads = 0
    locked_by_a_change = False

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Cutting)
        self.changes: list[str] = []
        self.requests: list[str] = []


@pytest.fixture
def cutting(monkeypatch: pytest.MonkeyPatch) -> Iterator[_CuttingServer]:
    fake = _CuttingServer()
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    config = QbitConfig(
        host=f"http://127.0.0.1:{fake.server_port}",
        username="o",
        password="p",
    )
    monkeypatch.setattr(
        app_services,
        "create_qbit_client",
        lambda: create_qbit_client(config),
    )
    try:
        yield fake
    finally:
        fake.shutdown()
        fake.server_close()


@pytest.mark.parametrize(
    ("status", "said"),
    [
        (0, "unknown"),
        (503, "unknown"),
        (520, "unknown"),
        (522, "unknown"),
        (524, "unknown"),
        (409, "not_applied"),
        (500, "not_applied"),
    ],
)
@pytest.mark.parametrize("change", ["pause", "tag_add"])
def test_a_change_is_sent_once_whatever_comes_back(
    cutting: _CuttingServer, change: str, status: int, said: str
) -> None:
    cutting.status = status
    arguments = {**_CHANGES[change][0]}

    async def use(client: Client) -> Any:
        plan_id = (await _preview(client, **arguments))["plan_id"]
        return (await _apply(client, plan_id)).structured_content

    answer = _run(use, user=_User())

    assert answer["status"] == said
    assert len(cutting.changes) == 1


@pytest.mark.parametrize(
    ("refused", "status"),
    [("download", "not_applied"), ("upload", "unknown")],
)
def test_a_refused_limit_is_told_from_the_one_taken(
    monkeypatch: pytest.MonkeyPatch, refused: str, status: str
) -> None:
    fake = _serve(monkeypatch)

    def refuse(**_: Any) -> None:
        raise RuntimeError("refused")

    monkeypatch.setattr(fake, f"torrents_set_{refused}_limit", refuse)

    async def use(client: Client) -> Any:
        previewed = await _preview(
            client, **_CHANGES["throttle"][0], download_limit="1MB"
        )
        return await _apply(client, previewed["plan_id"])

    answer = _run(use, user=_User()).structured_content

    assert answer["status"] == status
    taken = [name for name, _ in _mutations(fake)]
    assert taken == ["torrents_set_download_limit"] * (refused == "upload")
    if taken:
        assert "took the download limit" in answer["note"]


def test_a_second_limit_with_no_answer_leaves_both_in_doubt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _serve(monkeypatch)

    def cut(**_: Any) -> None:
        raise ConnectionError("cut")

    monkeypatch.setattr(fake, "torrents_set_upload_limit", cut)

    async def use(client: Client) -> Any:
        previewed = await _preview(
            client, **_CHANGES["throttle"][0], download_limit="1MB"
        )
        return await _apply(client, previewed["plan_id"])

    answer = _run(use, user=_User()).structured_content

    assert answer["status"] == "unknown"
    assert "refused" not in answer["note"]


def test_a_login_refused_while_sending_is_the_last_thing_sent(
    cutting: _CuttingServer,
) -> None:
    # The session is refused on the change, then the login that renews it.
    cutting.status = 403

    async def use(client: Client) -> tuple[Any, list[str], Any]:
        plan_id = (await _preview(client, **_PAUSE))["plan_id"]
        applied = await _apply(client, plan_id)
        sent = list(cutting.requests)
        again = await client.call_tool("preview_action", _PAUSE)
        return applied.structured_content, sent, again

    applied, sent, again = _run(use, user=_User())

    assert applied["status"] == "not_applied"
    assert sent.count("auth/login") == 2
    assert again.is_error and cutting.requests == sent


def test_reads_are_sent_again_once_a_change_is_over(
    cutting: _CuttingServer,
) -> None:
    client = app_services.create_qbit_client()
    with send_once(client):
        client.torrents_info()
    cutting.failing_reads = 1

    assert len(client.torrents_info()) == 2
    assert cutting.requests.count("torrents/info") == 3


# action of the change -> what the journal keeps of it
_RECORDED: dict[str, tuple[str, str]] = {
    "pause": ("torrents_pause", "run"),
    "start": ("torrents_start", "run"),
    "tag_add": ("torrents_tag_add", "tag"),
    "tag_remove": ("torrents_tag_remove", "tag"),
    "throttle": ("torrents_throttle", "upload_limit"),
}


@pytest.mark.parametrize("change", _RECORDED)
def test_an_applied_change_is_journaled_with_its_values_before(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    arguments, hashes, _ = _CHANGES[change]
    fake = _serve(monkeypatch)
    fake.host = "http://qbit.invalid:1"  # type: ignore[attr-defined]
    action, kind = _RECORDED[change]

    async def use(client: Client) -> Any:
        plan_id = (await _preview(client, **arguments))["plan_id"]
        return (await _apply(client, plan_id)).structured_content

    applied = _run(use, user=_User())

    assert applied["status"] == "sent" and "warnings" not in applied
    (entry,) = changes_store.read_journal()
    assert entry.record is not None
    assert (entry.record.action, entry.state) == (action, "applied")
    key, *_ = changes_store.address_keys("http://qbit.invalid:1")
    assert entry.instance == key
    recorded = entry.record.torrents
    assert sorted(torrent.hash for torrent in recorded) == hashes
    values = [value for torrent in recorded for value in torrent.changes]
    assert {value.kind for value in values} == {kind}
    assert all(value.before != value.after for value in values)


def test_a_reannounce_alters_nothing_and_is_not_journaled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _serve(monkeypatch)

    async def use(client: Client) -> Any:
        arguments = _CHANGES["reannounce"][0]
        plan_id = (await _preview(client, **arguments))["plan_id"]
        return (await _apply(client, plan_id)).structured_content

    assert _run(use, user=_User())["status"] == "sent"
    assert changes_store.read_journal() == []


def _unreadable(*_: Any) -> Any:
    raise OSError("unreadable")


def test_a_change_the_journal_cannot_keep_is_made_and_said(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _serve(monkeypatch)
    monkeypatch.setattr(changes_store, "describe_change", _unreadable)

    async def use(client: Client) -> Any:
        plan_id = (await _preview(client, **_PAUSE))["plan_id"]
        return (await _apply(client, plan_id)).structured_content

    applied = _run(use, user=_User())

    assert applied["status"] == "sent"
    assert applied["warnings"] == [changes_store.NOT_RECORDED]
    assert len(_mutations(fake)) == 1


@pytest.mark.parametrize("named", ["default", "box"])
def test_a_suggested_command_and_its_record_name_the_instance(
    monkeypatch: pytest.MonkeyPatch, named: str
) -> None:
    monkeypatch.setenv("QBIT_INSTANCES", "default,box")
    monkeypatch.setenv("QBIT_DEFAULT_INSTANCE", named)
    monkeypatch.setenv("QBIT_BOX_HOST", "http://box.invalid:2")
    monkeypatch.setenv("QBIT_BOX_USER", "isolated-user")
    monkeypatch.setenv("QBIT_BOX_PASSWORD", "isolated-password")
    _serve(monkeypatch)

    async def use(client: Client) -> Any:
        previewed = await _preview(client, **_CHANGES["tag_add"][0])
        await _apply(client, previewed["plan_id"])
        return previewed["command"]

    command = _run(use, user=_User())

    assert f" tag add --instance {named} " in command
    # Before `--`, after which it would be read as one more tag.
    assert command.endswith(" -- new")
    (entry,) = changes_store.read_journal()
    assert entry.name == named


def test_a_refused_login_is_not_tried_again_to_fill_the_journal(
    cutting: _CuttingServer,
) -> None:
    # The session and the password are both gone once the change is sent.
    cutting.status = 403
    cutting.locked_by_a_change = True

    async def use(client: Client) -> tuple[Any, list[str]]:
        plan_id = (await _preview(client, **_PAUSE))["plan_id"]
        applied = await _apply(client, plan_id)
        return applied.structured_content, list(cutting.requests)

    applied, sent = _run(use, user=_User())

    assert applied["status"] == "not_applied"
    assert sent[-1] == "auth/login" and sent.count("auth/login") == 2
    (entry,) = changes_store.read_journal()
    assert entry.state == "unconfirmed"

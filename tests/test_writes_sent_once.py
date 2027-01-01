"""A change goes out once, whatever comes back from the server."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from requests.exceptions import ConnectTimeout, ReadTimeout
from typer.testing import CliRunner

from qbit_core.config import QbitConfig
from qbit_core.errors import QbitConnectionError
from qbit_core.features import torrent_import, transfer
from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
    apply_bulk_torrent_action,
    pause_torrents_by_hash,
    plan_bulk_torrent_action,
    resume_torrents_by_hash,
)
from qbit_core.features.trackers import (
    apply_tracker_addition,
    apply_tracker_passkey_replacement,
    apply_tracker_removal,
    apply_tracker_replacement,
    plan_tracker_addition,
    plan_tracker_passkey_replacement,
    plan_tracker_removal,
    plan_tracker_replacement,
)
from qbit_core.features.transfer import (
    SpeedLimits,
    TransferChanges,
    TransferSettings,
)
from qbit_core.features.undo import (
    RecordedTorrent,
    UndoPlan,
    ValueChange,
    apply_undo,
    describe_change,
    plan_undo,
)
from qbit_core.qbit.client import (
    create_qbit_client,
    is_error_answer,
    is_qbit_error,
    is_refused_login,
    send_once,
    went_unanswered,
)
from qbit_core.shared.execution import MutationOperation
from qbit_core.shared.inspection import select_and_inspect
from qbit_core.shared.selection import SelectionRequest
from qbit_ops.changes_store import read_journal, record_and_apply
from qbit_ops.cli.app import app
from tests.conftest import ConfigureQbitBackend
from tests.fake_web_api import FakeWebApi, fake_web_api
from tests.integration._bencode import bencode
from tests.support import make_torrent

_FIRST, _SECOND = "a" * 40, "b" * 40
_OLD = "https://old.example/announce"
_NEW = "https://new.example/announce"
_OLD_KEY, _NEW_KEY = "0a1b2c3d" * 2, "7b6a5f4e" * 2
_KEYED = f"https://keyed.example/{_OLD_KEY}/announce"
_ONE = ["--hash", _FIRST]
_APPLY = ["--no-dry-run", "--yes"]
_MAY_BE_MADE = "may still have been made"
# The journal reads nothing for it.
_ANY_CHANGE = SimpleNamespace(operation=MutationOperation.TORRENTS_REANNOUNCE)

# What is typed -> the request that makes the change.
_WRITES: dict[str, tuple[list[str], str]] = {
    "pause": (["torrents", "pause", *_ONE], "torrents/stop"),
    "start": (["torrents", "start", "--hash", _SECOND], "torrents/start"),
    "reannounce": (["torrents", "reannounce", *_ONE], "torrents/reannounce"),
    "delete": (["torrents", "delete", *_ONE], "torrents/delete"),
    "delete with data": (
        ["torrents", "delete", *_ONE, "--with-data"],
        "torrents/delete",
    ),
    "category": (
        ["torrents", "category", "set", "films", *_ONE],
        "torrents/setCategory",
    ),
    "category created": (
        ["torrents", "category", "set", "new", "--create", *_ONE],
        "torrents/createCategory",
    ),
    "tag": (["torrents", "tag", "add", "iso", *_ONE], "torrents/addTags"),
    "tag removed": (
        ["torrents", "tag", "remove", "seen", *_ONE],
        "torrents/removeTags",
    ),
    "limit": (
        ["torrents", "throttle", "--up", "1MB", *_ONE],
        "torrents/setUploadLimit",
    ),
    "tracker added": (
        ["trackers", "add-if-present", "--source", _OLD, "--target", _NEW],
        "torrents/addTrackers",
    ),
    "tracker replaced": (
        ["trackers", "replace", "--source", _OLD, "--target", _NEW],
        "torrents/editTracker",
    ),
    "tracker removed": (
        ["trackers", "remove", "--tracker", _OLD],
        "torrents/removeTrackers",
    ),
    "passkey": (
        ["trackers", "replace-passkey", "--passkey-stdin"],
        "torrents/editTracker",
    ),
    "magnet": (
        ["torrents", "add", f"magnet:?xt=urn:btih:{'c' * 40}"],
        "torrents/add",
    ),
}


@pytest.fixture
def web(
    configure_qbit_backend: ConfigureQbitBackend,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Iterator[FakeWebApi]:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    with fake_web_api() as served:
        served.answers |= {
            "app/preferences": {"save_path": "/data"},
            "rss/rules": {},
            "torrents/categories": {"films": {"name": "films"}},
            "torrents/files": [{"index": 0, "name": "One", "size": 1_000_000}],
            "torrents/info": [
                make_torrent(
                    hash=torrent_hash,
                    name=name,
                    state=state,
                    tags="seen",
                    save_path="/data",
                    content_path=f"/data/{name}",
                )
                for torrent_hash, name, state in (
                    (_FIRST, "One", "uploading"),
                    (_SECOND, "Two", "stoppedUP"),
                )
            ],
            "torrents/trackers": [
                {"url": url, "status": 2, "tier": 0, "msg": ""}
                for url in (_OLD, _KEYED)
            ],
        }
        configure_qbit_backend(client=_client(served))
        yield served


def _client(web: FakeWebApi) -> Any:
    return create_qbit_client(
        QbitConfig(host=web.host, username="o", password="p")
    )


def _sent(web: FakeWebApi) -> list[str]:
    """The requests that change something, in the order received."""
    reads = {"", "/", "app/preferences", "app/defaultSavePath"}
    reads |= {"rss/rules", "torrents/files", "transfer/speedLimitsMode"}
    reads |= FakeWebApi.ANSWERS.keys()
    return [path for path in web.asked if path not in reads]


def _apply(runner: CliRunner, typed: list[str]) -> Any:
    keys = f"{_OLD_KEY}\n{_NEW_KEY}\n" if "--passkey-stdin" in typed else None
    return runner.invoke(app, [*typed, *_APPLY], input=keys)


@pytest.mark.parametrize("status", [0, 500, 503])
@pytest.mark.parametrize("write", _WRITES)
def test_a_change_that_gets_no_good_answer_is_sent_once(
    runner: CliRunner, web: FakeWebApi, write: str, status: int
) -> None:
    typed, path = _WRITES[write]
    web.failing[path] = [status]

    result = _apply(runner, typed)

    assert result.exit_code == 1, result.output
    assert _sent(web) == [path], result.output
    if write != "magnet":  # An addition has words of its own.
        said = " ".join(result.stderr.split())
        assert said.count(_MAY_BE_MADE) == (status != 500), said
        assert "not confirmed" not in said


# How a change is refused before it is made: what the server answers.
_REFUSALS: dict[str, dict[str, list[int]]] = {
    "no session, sign-in lost": {
        "torrents/addTags": [403],
        "auth/login": [0, 0],
    },
    "no session, sign-in unavailable": {
        "torrents/addTags": [403],
        "auth/login": [503, 503],
    },
    "redirect with no address": {"torrents/addTags": [302]},
    "refused": {"torrents/addTags": [409]},
}


@pytest.mark.parametrize("refusal", _REFUSALS)
def test_a_change_the_server_did_not_make_is_not_said_made(
    runner: CliRunner, web: FakeWebApi, refusal: str
) -> None:
    web.failing = dict(_REFUSALS[refusal])

    result = _apply(runner, _WRITES["tag"][0])

    assert result.exit_code == 1, result.output
    assert _sent(web) == ["torrents/addTags"]
    assert not any(web.failing.values())
    assert _MAY_BE_MADE not in " ".join(result.stderr.split())
    assert not read_journal()


def test_a_change_lost_in_a_redirect_loop_may_be_made(
    runner: CliRunner, web: FakeWebApi
) -> None:
    web.failing["torrents/addTags"] = [307] * 40

    result = _apply(runner, _WRITES["tag"][0])

    assert result.exit_code == 1, result.output
    assert _sent(web) == ["torrents/addTags"] * 6
    assert _MAY_BE_MADE in " ".join(result.stderr.split())


def test_a_value_that_cannot_be_sent_is_not_said_made(
    runner: CliRunner, web: FakeWebApi
) -> None:
    result = _apply(runner, ["torrents", "tag", "add", "\udcff", *_ONE])

    assert result.exit_code == 1, result.output
    said = " ".join(result.stderr.split())
    assert "was not sent" in said and _MAY_BE_MADE not in said
    assert _sent(web) == [] and not read_journal()


def test_a_change_with_nobody_to_take_it_is_not_said_made(
    web: FakeWebApi,
) -> None:
    client = _client(web)
    web.server.shutdown()
    web.server.server_close()

    # Sent with no read of the version before it.
    with pytest.raises(Exception) as raised, send_once(client):
        client.torrents_delete(torrent_hashes=_FIRST)

    assert not went_unanswered(raised.value)


@pytest.mark.parametrize(
    ("slow", "sent"), [(ConnectTimeout, False), (ReadTimeout, True)]
)
def test_a_slow_connection_is_told_from_a_slow_answer(
    web: FakeWebApi,
    monkeypatch: pytest.MonkeyPatch,
    slow: type[Exception],
    sent: bool,
) -> None:
    client = _client(web)

    def wait_too_long(*_: Any, **__: Any) -> Any:
        raise slow("too slow")

    monkeypatch.setattr(client._session, "send", wait_too_long)
    with pytest.raises(Exception) as raised, send_once(client):
        client.torrents_delete(torrent_hashes=_FIRST)

    assert went_unanswered(raised.value) is sent


@pytest.mark.parametrize("lost", [1, 2])
def test_a_version_read_before_a_change_is_not_the_change(
    web: FakeWebApi, lost: int
) -> None:
    client = _client(web)
    web.failing["app/webapiVersion"] = [503] * lost
    raised: list[Exception] = []

    def change() -> None:
        try:
            client.torrents_pause(torrent_hashes=_FIRST)
        except Exception as error:
            raised.append(error)

    record_and_apply(client, _ANY_CHANGE, change, warn=print)

    # Asked twice, as outside a change; the pause leaves only after it.
    assert _sent(web) == (["torrents/stop"] if lost == 1 else [])
    assert [went_unanswered(error) for error in raised] == [False] * (lost - 1)


@pytest.mark.parametrize("read", ["torrents/info", "torrents/files"])
def test_a_read_lost_during_a_delete_with_data_is_sent_again(
    web: FakeWebApi, read: str
) -> None:
    # With no folder of its own, its file list says what it shares.
    first, *_ = web.answers["torrents/info"]  # type: ignore[misc]
    first["content_path"] = "/data"
    client = _client(web)
    plan = plan_bulk_torrent_action(
        client, "delete", torrent_hash=_FIRST, delete_files=True
    )
    applied: list[BulkTorrentActionPlan] = []

    def change() -> BulkTorrentActionPlan:
        web.asked.clear()
        web.failing[read] = [0]
        applied.append(apply_bulk_torrent_action(client, plan))
        return applied[0]

    assert record_and_apply(client, plan, change, warn=print)

    assert web.asked.count(read) == 2
    assert _sent(web) == ["torrents/delete"]
    files = applied[0].files
    assert files is not None and files.shared == ()


@pytest.mark.parametrize("status", [0, 500, 503])
def test_an_undo_that_gets_no_good_answer_is_sent_once(
    runner: CliRunner, web: FakeWebApi, status: int
) -> None:
    assert _apply(runner, _WRITES["tag"][0]).exit_code == 0
    first, *_ = web.answers["torrents/info"]  # type: ignore[misc]
    first["tags"] = "seen, iso"
    web.asked.clear()
    web.failing["torrents/removeTags"] = [status]

    result = _apply(runner, ["undo"])

    assert result.exit_code == 1, result.output
    assert _sent(web) == ["torrents/removeTags"]
    said = " ".join(result.stderr.split())
    assert said.count(_MAY_BE_MADE) == (status != 500), said
    # The undo has an entry too, the latest.
    if status != 500:
        assert read_journal()[0].state == "unconfirmed"


@pytest.mark.parametrize("status", [0, 409])
@pytest.mark.parametrize("output", ["table", "json"])
def test_a_restore_sends_each_change_once_and_goes_on(
    runner: CliRunner,
    web: FakeWebApi,
    tmp_path: Path,
    output: str,
    status: int,
) -> None:
    export = tmp_path / "export.json"
    recorded = {
        "hash": _FIRST,
        "name": "One",
        "category": "new",
        "tags": ["iso"],
        "trackers": [{"url": _NEW, "status": "2", "disabled": False}],
    }
    rule = {"enabled": True, "mustContain": "iso", "affectedFeeds": []}
    export.write_text(
        json.dumps({"torrents": [recorded], "rss_rules": {"weekly": rule}}),
        encoding="utf-8",
    )
    paths = [
        "torrents/createCategory",
        "torrents/setCategory",
        "torrents/addTags",
        "torrents/addTrackers",
        "rss/setRule",
    ]
    web.failing = {path: [status] for path in paths}

    result = _apply(
        runner, ["backup", "restore", str(export), "--format", output]
    )

    assert result.exit_code == 1, result.output
    assert _sent(web) == paths
    said = [" ".join(result.stderr.split())]
    if output == "json":
        failures = json.loads(result.stdout)["result"]["failures"]
        said = [failure["message"] for failure in failures]
        assert len(said) == len(paths)
    assert all((_MAY_BE_MADE in one) is (status == 0) for one in said), said
    if status == 0:
        (entry,) = read_journal()
        assert entry.state == "unconfirmed"


# What the add gets, then its sign-in -> whether it may have been added.
_ADD_ANSWERS: dict[str, tuple[dict[str, list[int]], bool]] = {
    "cut": ({"torrents/add": [0]}, True),
    "gateway": ({"torrents/add": [503]}, True),
    "gateway that gave up": ({"torrents/add": [524]}, True),
    "server error": ({"torrents/add": [500]}, False),
    "conflict": ({"torrents/add": [409]}, False),
    "redirect": ({"torrents/add": [302]}, False),
    "no session, sign-in lost": (
        {"torrents/add": [403], "auth/login": [0, 0]},
        False,
    ),
    "no session, sign-in unavailable": (
        {"torrents/add": [403], "auth/login": [503, 503]},
        False,
    ),
    "no session, sign-in refused": (
        {"torrents/add": [403], "auth/login": [401]},
        False,
    ),
}


@pytest.mark.parametrize("answer", _ADD_ANSWERS)
def test_a_torrent_is_said_added_or_not_only_when_nobody_knows(
    web: FakeWebApi, tmp_path: Path, answer: str
) -> None:
    failing, unknown = _ADD_ANSWERS[answer]
    client = _client(web)
    source = torrent_import.parse_add_source(f"magnet:?xt=urn:btih:{'c' * 40}")
    plan = torrent_import.plan_torrent_add(client, (source,))
    web.failing = {path: list(statuses) for path, statuses in failing.items()}

    (outcome,) = torrent_import.apply_torrent_add(client, plan)

    assert outcome.status == "failed"
    assert ("may or may not" in outcome.message) is unknown, outcome.message
    assert ("no answer" in outcome.message) is unknown

    for name in ("one", "two"):
        info = {"length": 3, "name": name, "piece length": 16384, "pieces": ""}
        (tmp_path / f"{name}.torrent").write_bytes(bencode({"info": info}))
    batch = torrent_import.plan_torrent_import(client, tmp_path)
    web.failing = {path: list(statuses) for path, statuses in failing.items()}

    failed = torrent_import.apply_torrent_import(client, batch).failed

    assert len(failed) == 2
    assert all(("may or may not" in f.message) is unknown for f in failed)
    # A refusal in the middle of a batch leaves what came before it.
    assert all(
        ("before the refused one" in f.message) is (answer == "server error")
        for f in failed
    ), failed[0].message


def test_an_import_sends_each_batch_once_and_goes_on(
    runner: CliRunner,
    web: FakeWebApi,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(torrent_import, "IMPORT_BATCH_SIZE", 1)
    folder = tmp_path / "import"
    folder.mkdir()
    for name in ("one", "two"):
        info = {"length": 3, "name": name, "piece length": 16384, "pieces": ""}
        (folder / f"{name}.torrent").write_bytes(bencode({"info": info}))
    web.answers["torrents/add"] = "Ok."
    web.failing["torrents/add"] = [0]

    result = _apply(
        runner, ["torrents", "import", str(folder), "--format", "json"]
    )

    assert _sent(web) == ["torrents/add", "torrents/add"], result.output
    results = json.loads(result.stdout)["results"]
    assert [one["status"] for one in results] == ["imported", "failed"]


@pytest.mark.parametrize("write", ["tracker replaced", "passkey"])
def test_a_tracker_edit_whose_answer_is_lost_is_not_said_refused(
    runner: CliRunner, web: FakeWebApi, write: str
) -> None:
    # Once carried out, the same edit is refused: it names an address gone.
    web.failing["torrents/editTracker"] = [0, 409]

    result = _apply(runner, _WRITES[write][0])

    assert result.exit_code == 1
    said = " ".join(result.stderr.split())
    assert "409" not in said and _MAY_BE_MADE in said
    # The second torrent of the plan is left alone.
    assert _sent(web) == ["torrents/editTracker"]


@pytest.mark.parametrize("write", ["tracker replaced", "passkey"])
def test_a_tracker_edit_whose_answer_is_lost_stays_in_the_journal(
    runner: CliRunner, web: FakeWebApi, write: str
) -> None:
    web.failing["torrents/editTracker"] = [0, 409]

    _apply(runner, _WRITES[write][0])

    (entry,) = read_journal()
    assert entry.state == "unconfirmed" and entry.record is not None
    assert [one.hash for one in entry.record.torrents] == [_FIRST, _SECOND]


@pytest.mark.parametrize(
    ("status", "answered"),
    [
        (0, False),
        (503, False),
        # A service in front says 520, 522 or 524 of a request that may have
        # got through, and 521 of one that did not.
        (520, False),
        (522, False),
        (524, False),
        (521, True),
        (500, True),
        (409, True),
    ],
)
def test_a_refusal_is_told_from_a_lost_answer(
    runner: CliRunner, web: FakeWebApi, status: int, answered: bool
) -> None:
    web.failing["torrents/addTags"] = [status]
    client = _client(web)

    with pytest.raises(Exception) as sent_once, send_once(client):
        client.torrents_add_tags(tags=["iso"], torrent_hashes=_FIRST)

    assert went_unanswered(sent_once.value) is not answered
    assert is_error_answer(sent_once.value) is answered

    web.failing["torrents/addTags"] = [status]
    result = _apply(runner, _WRITES["tag"][0])

    assert (_MAY_BE_MADE in result.stderr) is not answered
    # A refused change that altered nothing leaves no record.
    assert [entry.state for entry in read_journal()] == (
        [] if answered else ["unconfirmed"]
    )


def _bulk(action: Any, **asked: Any) -> Callable[[Any], Any]:
    return lambda client: plan_bulk_torrent_action(
        client, action, torrent_hash=_FIRST, **asked
    )


def _trackers(plan: Callable[..., Any], *asked: str) -> Callable[[Any], Any]:
    everything = SelectionRequest(select_all=True)
    return lambda client: plan(select_and_inspect(client, everything), *asked)


# What a program plans, then applies -> the request that makes the change.
_LIBRARY_WRITES: dict[
    str, tuple[Callable[[Any], Any], Callable[[Any, Any], object], str]
] = {
    "bulk action": (
        _bulk("tag_add", tags=["iso"]),
        apply_bulk_torrent_action,
        "torrents/addTags",
    ),
    "delete with data": (
        _bulk("delete", delete_files=True),
        apply_bulk_torrent_action,
        "torrents/delete",
    ),
    "tracker added": (
        _trackers(plan_tracker_addition, _OLD, _NEW),
        apply_tracker_addition,
        "torrents/addTrackers",
    ),
    "tracker removed": (
        _trackers(plan_tracker_removal, _OLD),
        apply_tracker_removal,
        "torrents/removeTrackers",
    ),
    "tracker replaced": (
        _trackers(plan_tracker_replacement, _OLD, _NEW),
        apply_tracker_replacement,
        "torrents/editTracker",
    ),
    "passkey": (
        _trackers(
            plan_tracker_passkey_replacement,
            _KEYED.replace(_OLD_KEY, "{passkey}"),
            _NEW_KEY,
        ),
        apply_tracker_passkey_replacement,
        "torrents/editTracker",
    ),
}


@pytest.mark.parametrize("write", _LIBRARY_WRITES)
def test_a_program_sends_a_change_once_without_asking_for_it(
    web: FakeWebApi, write: str
) -> None:
    plan, apply, path = _LIBRARY_WRITES[write]
    client = _client(web)
    planned = plan(client)
    # Once carried out, the same request can be refused.
    web.failing[path] = [0, 409]

    with pytest.raises(RuntimeError, match=_MAY_BE_MADE) as raised:
        apply(client, planned)

    assert went_unanswered(raised.value)
    assert _sent(web) == [path]
    cause = raised.value.__cause__
    if write == "passkey":  # Its text could hold a key.
        assert cause is None
    else:
        assert isinstance(cause, Exception) and is_qbit_error(cause)


def test_a_program_reads_a_refused_login_in_the_cause(web: FakeWebApi) -> None:
    client = _client(web)
    plan = _bulk("tag_add", tags=["iso"])(client)
    web.failing = {"torrents/addTags": [403], "auth/login": [401]}

    with pytest.raises(RuntimeError) as raised:
        apply_bulk_torrent_action(client, plan)

    cause = raised.value.__cause__
    assert isinstance(cause, Exception) and is_refused_login(cause)


# What reads before it changes anything -> the read.
_READ_FIRST: dict[str, tuple[Callable[[Any], object], str]] = {
    "plan": (_bulk("tag_add", tags=["iso"]), "torrents/info"),
    "pause by hash": (
        lambda client: pause_torrents_by_hash(client, hashes=[_FIRST]),
        "torrents/info",
    ),
    "mode": (
        lambda client: transfer.set_alternative_mode(client, enabled=True),
        "transfer/speedLimitsMode",
    ),
}


@pytest.mark.parametrize("status", [0, 503])
@pytest.mark.parametrize("read", _READ_FIRST)
def test_a_read_with_no_answer_is_not_a_change_in_doubt(
    web: FakeWebApi, read: str, status: int
) -> None:
    change, path = _READ_FIRST[read]
    client = _client(web)  # It has sent no change yet.
    web.failing[path] = [status] * 5

    with pytest.raises(Exception) as raised:
        change(client)

    assert is_qbit_error(raised.value) and not went_unanswered(raised.value)
    assert _sent(web) == []


@pytest.mark.parametrize("status", [0, 503])
@pytest.mark.parametrize("credential", ["password", "key"])
def test_a_sign_in_with_no_answer_is_not_a_change_in_doubt(
    web: FakeWebApi, credential: str, status: int
) -> None:
    config = QbitConfig(host=web.host, username="o", password="p")
    if credential == "key":
        config = QbitConfig(host=web.host, api_key="qbt_" + "a" * 28)
    web.failing = {
        path: [status] * 5
        for path in ("auth/login", "app/version", "app/webapiVersion")
    }

    with pytest.raises(QbitConnectionError) as raised:
        create_qbit_client(config)

    assert not went_unanswered(raised.value)


def test_a_program_sends_an_undo_once_without_asking_for_it(
    web: FakeWebApi,
) -> None:
    client = _client(web)
    record = describe_change(client, _bulk("tag_add", tags=["iso"])(client))
    assert record is not None
    first, *_ = web.answers["torrents/info"]  # type: ignore[misc]
    first["tags"] = "seen, iso"
    web.failing["torrents/removeTags"] = [0, 409]

    with pytest.raises(RuntimeError, match=_MAY_BE_MADE):
        apply_undo(client, plan_undo(client, record))

    assert _sent(web) == ["torrents/removeTags"]


@pytest.mark.parametrize(
    ("change", "torrent_hash", "path"),
    [
        (pause_torrents_by_hash, _FIRST, "torrents/stop"),
        (resume_torrents_by_hash, _SECOND, "torrents/start"),
    ],
)
def test_a_program_pauses_and_resumes_once_without_asking_for_it(
    web: FakeWebApi, change: Callable[..., Any], torrent_hash: str, path: str
) -> None:
    web.failing[path] = [0]

    (outcome,) = change(_client(web), [torrent_hash]).outcomes

    assert outcome.status == "failed"
    assert _MAY_BE_MADE in outcome.error
    assert _sent(web) == [path]


_TAG_BACK = ValueChange("tag", before=True, after=False, key="seen")
_ONE_FILE = torrent_import.TorrentImportCandidate(
    "one.torrent", b"", "c" * 40, frozenset(), "one"
)
_ALL_LIBRARY_WRITES = _LIBRARY_WRITES | {
    "undo": (
        lambda _: UndoPlan((RecordedTorrent(_FIRST, "One", (_TAG_BACK,)),)),
        apply_undo,
        "torrents/removeTags",
    ),
    "pause by hash": (
        lambda _: [_FIRST],
        pause_torrents_by_hash,
        "torrents/stop",
    ),
    "resume by hash": (
        lambda _: [_SECOND],
        resume_torrents_by_hash,
        "torrents/start",
    ),
    "import": (
        lambda _: torrent_import.TorrentImportPlan(
            1, (_ONE_FILE,), (_ONE_FILE,), (), (), ()
        ),
        torrent_import.apply_torrent_import,
        "torrents/add",
    ),
}


@pytest.mark.parametrize("write", _ALL_LIBRARY_WRITES)
def test_a_program_signs_in_again_as_often_as_outside_a_change(
    web: FakeWebApi, write: str
) -> None:
    plan, apply, path = _ALL_LIBRARY_WRITES[write]
    client = _client(web)
    planned = plan(client)
    # The change finds no session, then the login that renews it is cut.
    web.failing = {path: [403], "auth/login": [0]}

    apply(client, planned)

    # A tracker plan has a second torrent, sent after.
    assert _sent(web)[:2] == [path, path]
    assert not any(web.failing.values())


_LIMITS = SpeedLimits(1024, 2048)
_NO_LIMITS = SpeedLimits(0, 0)
_BEFORE = TransferSettings(
    alternative_mode=False,
    global_limits=_NO_LIMITS,
    alternative_limits=_NO_LIMITS,
)
_TRANSFER_WRITES: dict[str, tuple[Callable[[Any], object], str]] = {
    "mode": (
        lambda client: transfer.set_alternative_mode(client, True),
        "transfer/setSpeedLimitsMode",
    ),
    "global limits": (
        lambda client: transfer.set_global_limits(client, _LIMITS),
        "app/setPreferences",
    ),
    "alternative limits": (
        lambda client: transfer.set_alternative_limits(client, _LIMITS),
        "app/setPreferences",
    ),
}


@pytest.mark.parametrize("write", _TRANSFER_WRITES)
def test_a_transfer_setting_is_sent_once(web: FakeWebApi, write: str) -> None:
    change, path = _TRANSFER_WRITES[write]
    web.answers["transfer/speedLimitsMode"] = "0"
    web.failing[path] = [0]

    with pytest.raises(Exception, match="not sent again"):
        change(_client(web))

    assert _sent(web) == [path]


def test_a_version_read_before_a_mode_is_sent_again(web: FakeWebApi) -> None:
    web.answers["transfer/speedLimitsMode"] = "0"
    client = _client(web)
    web.failing["app/webapiVersion"] = [503]

    assert transfer.set_alternative_mode(client, True)

    assert _sent(web) == ["transfer/setSpeedLimitsMode"]


def test_a_mode_an_old_server_can_only_toggle_is_toggled_once(
    web: FakeWebApi,
) -> None:
    web.answers |= {
        "app/webapiVersion": "2.8.10",
        "transfer/speedLimitsMode": "0",
    }
    web.failing["transfer/toggleSpeedLimitsMode"] = [0]

    with pytest.raises(Exception, match="not sent again"):
        transfer.set_alternative_mode(_client(web), True)

    assert _sent(web) == ["transfer/toggleSpeedLimitsMode"]


def test_transfer_settings_are_given_back_by_one_request_each(
    web: FakeWebApi,
) -> None:
    web.answers |= {
        "transfer/speedLimitsMode": "1",
        "app/preferences": {"dl_limit": 1024, "up_limit": 2048},
    }
    paths = ["transfer/setSpeedLimitsMode", "app/setPreferences"]
    web.failing = {path: [0] for path in paths}

    given_back = transfer.restore_transfer_settings(
        _client(web),
        before=_BEFORE,
        written=TransferChanges(alternative_mode=True, global_limits=_LIMITS),
    )

    assert len(given_back.errors) == 2
    assert _sent(web) == paths


def test_a_torrent_added_without_the_journal_is_sent_once(
    web: FakeWebApi,
) -> None:
    client = _client(web)
    source = torrent_import.parse_add_source("https://dl.example/one.torrent")
    plan = torrent_import.plan_torrent_add(client, (source,))
    web.failing["torrents/add"] = [0]

    (outcome,) = torrent_import.apply_torrent_add(client, plan)

    assert outcome.status == "failed"
    assert "may or may not have been added" in outcome.message
    assert _sent(web) == ["torrents/add"]

    # What it reads first is still sent again. A client remembers the
    # version it read: this one has read nothing.
    web.answers["torrents/add"] = "Ok."
    web.failing["app/webapiVersion"] = [503]

    (outcome,) = torrent_import.apply_torrent_add(_client(web), plan)

    assert outcome.status == "sent"
    assert not web.failing["app/webapiVersion"]


def test_a_read_meant_to_be_sent_once_is_so_during_a_change(
    web: FakeWebApi,
) -> None:
    client = _client(web)

    def change() -> None:
        web.failing["torrents/info"] = [0]
        with (
            pytest.raises(Exception, match="not sent again"),
            send_once(client),
        ):
            client.torrents_info()
        # The block around it is as it was.
        web.failing["torrents/info"] = [0]
        assert len(client.torrents_info()) == 2

    assert record_and_apply(client, _ANY_CHANGE, change, warn=print)
    web.failing["torrents/info"] = [0]
    assert len(client.torrents_info()) == 2

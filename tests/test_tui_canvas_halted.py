"""After an internal error, nothing more is sent from the canvas."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from qbit_core.config import QbitConfig
from qbit_core.errors import AppError, ErrorCategory, QbitConnectionError
from qbit_core.features import torrent_import
from qbit_core.features.torrents import PartialDeleteError
from qbit_core.qbit.client import send_once
from qbit_ops import changes_store
from qbit_ops.app_services import create_qbit_client
from qbit_ops.changes_store import JournalEntry
from qbit_ops.tui import mutations
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.mutations import TorrentRequest, TrackerChange
from qbit_ops.tui.state import TuiController
from tests.canvas_library import HOST, screen, shell_on, wait
from tests.integration._bencode import bencode
from tests.support import FakeQbitClient
from tests.test_qbit_client import _FakeQbit
from tests.test_tui_canvas_actions import (
    _aim,
    _client,
    _files_client,
    _keys,
    _labelled,
    _opened,
    _typed,
)
from tests.test_tui_canvas_trackers import (
    ALPHA,
    NEW_KEY,
    OLD_KEY,
    client_of,
    shell_with,
)

pytestmark = pytest.mark.tui

_REFUSED = "The TUI stopped after an internal error."
_WRITES = (
    "torrents_pause",
    "torrents_start",
    "torrents_reannounce",
    "torrents_delete",
    "torrents_add",
    "torrents_edit_tracker",
    "torrents_add_trackers",
    "torrents_remove_trackers",
)
_NEW = "https://delta.example/announce"


@pytest.fixture(autouse=True)
def own_journal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _halt(controller: TuiController) -> None:
    controller.mark_halted(
        AppError(
            category=ErrorCategory.INTERNAL,
            code="internal_error",
            message="Restart qbit-ops.",
        )
    )


def _written(client: FakeQbitClient) -> list[str]:
    return [name for name, *_ in client.calls if name in _WRITES]


def _said(shell: Shell) -> str:
    """What the screen says, a line wrapped in a window read as one."""
    lines = screen(shell, 160, 40).splitlines()
    return " ".join(" ".join(line.strip(" │╭╮╰╯") for line in lines).split())


def _paused() -> tuple[Shell, FakeQbitClient]:
    client = _client()
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, 2, 3)
    return shell, client


def _to_pause() -> tuple[Shell, FakeQbitClient, tuple[str, ...]]:
    shell, client = _paused()
    return shell, client, ("a", "p")


def _to_delete() -> tuple[Shell, FakeQbitClient, tuple[str, ...]]:
    client = _files_client()
    shell = shell_on(client)
    shell.press_key("2")
    _aim(shell, 1)
    return shell, client, ("a", "d", "down")


def _to_change_a_tracker() -> tuple[Shell, FakeQbitClient, tuple[str, ...]]:
    client = client_of()
    shell = shell_with(client)
    screen(shell)
    return shell, client, ("r", _NEW)


def _to_add() -> tuple[Shell, FakeQbitClient, tuple[str, ...]]:
    client = _client()
    shell = shell_on(client)
    return shell, client, (f"magnet:?xt=urn:btih:{'ab' * 20}&dn=Demo",)


def _to_undo() -> tuple[Shell, FakeQbitClient, tuple[str, ...]]:
    shell, client = _paused()
    _keys(shell, "a", "p", "enter")
    for one in client.torrents[1:3]:
        one["state"] = "stoppedUP"
    client.calls.clear()
    return shell, client, ("u",)


def _open(shell: Shell, asked: tuple[str, ...]) -> None:
    """Ask for the preview: a key, or a text to paste."""
    screen(shell)
    for one in asked:
        if len(one) > len("down"):
            shell.paste(one)
            wait(shell, 1)
        else:
            _keys(shell, one)
            wait(shell, 1)


_FAMILIES = {
    "pause": _to_pause,
    "delete": _to_delete,
    "tracker": _to_change_a_tracker,
    "add": _to_add,
    "undo": _to_undo,
}


@pytest.mark.parametrize("family", _FAMILIES)
def test_the_preview_confirmed_is_sent(family: str) -> None:
    shell, client, asked = _FAMILIES[family]()
    _open(shell, asked)
    assert _written(client) == []

    _keys(shell, "enter")

    assert len(_written(client)) == 1


@pytest.mark.parametrize("opened", ["before", "after"])
@pytest.mark.parametrize("family", _FAMILIES)
def test_nothing_is_sent_after_an_internal_error(
    family: str, opened: str
) -> None:
    shell, client, asked = _FAMILIES[family]()
    if opened == "before":
        _open(shell, asked)
        _halt(shell.stage.controller)
    else:
        _halt(shell.stage.controller)
        _open(shell, asked)
    assert shell.stage.window is not None
    client.calls.clear()

    _keys(shell, "enter")

    assert client.calls == []
    assert _REFUSED in _said(shell)


@pytest.mark.parametrize("family", ["pause", "delete", "tracker", "undo"])
def test_an_internal_error_met_while_a_change_is_sent_stops_it(
    family: str,
) -> None:
    """The error comes while the send reads again what it would change."""
    shell, client, asked = _FAMILIES[family]()
    _open(shell, asked)
    client.calls.clear()
    listing = client.torrents_info

    def stopped(*args: Any, **kwargs: Any) -> Any:
        _halt(shell.stage.controller)
        return listing(*args, **kwargs)

    client.torrents_info = stopped  # type: ignore[method-assign]

    _keys(shell, "enter")

    assert _written(client) == []
    assert shell.stage.controller.state.connection.value == "halted"


@pytest.mark.parametrize("family", _FAMILIES)
def test_an_internal_error_met_while_the_journal_reads_leaves_no_entry(
    family: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last reads before the send are those of what it would change."""
    shell, client, asked = _FAMILIES[family]()
    _open(shell, asked)
    client.calls.clear()
    before = changes_store.read_journal()
    opened = changes_store._open_entry

    def stopped(*args: Any, **kwargs: Any) -> Any:
        entry = opened(*args, **kwargs)
        _halt(shell.stage.controller)
        return entry

    monkeypatch.setattr(changes_store, "_open_entry", stopped)

    _keys(shell, "enter")

    assert _written(client) == []
    assert changes_store.read_journal() == before
    assert _REFUSED in _said(shell)


@pytest.mark.parametrize("met", ["before enter", "while the send reads"])
@pytest.mark.parametrize("key", ["c", "t"])
def test_no_new_category_or_tag_is_sent_once_it_stopped(
    key: str, met: str
) -> None:
    client = _labelled()
    shell = _opened(client, key, 2)
    _typed(shell, "books")
    client.calls.clear()
    if met == "before enter":
        _halt(shell.stage.controller)
    else:
        listing = client.torrents_info

        def stopped(*args: Any, **kwargs: Any) -> Any:
            _halt(shell.stage.controller)
            return listing(*args, **kwargs)

        client.torrents_info = stopped  # type: ignore[method-assign]

    _keys(shell, "enter")

    assert shell.stage.controller.state.connection.value == "halted"
    assert client.created_categories == []
    assert not {name for name, *_ in client.calls} & {
        "torrents_create_category",
        "torrents_set_category",
        "torrents_add_tags",
    }
    assert _REFUSED in _said(shell)


def _controller(client: FakeQbitClient) -> TuiController:
    controller = TuiController(client_factory=lambda: client, host=HOST)
    controller.refresh()
    return controller


#: Every method that writes to the instance, on a preview it has no time to
#: read.
_SENDS: dict[str, Callable[[TuiController], object]] = {
    "limits": lambda one: one.mutations.switch_alternative_limits(True),
    "restore": lambda one: one.backups.apply_restore(Mock()),
    "bulk": lambda one: one.mutations.apply_bulk_plan(Mock(action="pause")),
    "actions": lambda one: one.mutations.apply_action_plans(Mock(), ()),
    "delete": lambda one: one.mutations.apply_delete_plan(Mock(), "files"),
    "add": lambda one: one.mutations.apply_add_plan(
        Mock(), category=None, save_path=None, tags=(), stopped=False
    ),
    "import": lambda one: one.mutations.apply_import_plan(
        Mock(), category=None, save_path=None, tags=(), stopped=False
    ),
    "tracker": lambda one: one.mutations.apply_tracker_plan(Mock(), Mock()),
    "undo": lambda one: one.mutations.apply_undo_plan(Mock()),
}


@pytest.mark.parametrize("send", _SENDS)
def test_a_stopped_controller_refuses_before_any_request(send: str) -> None:
    client = _client()
    controller = _controller(client)
    _halt(controller)
    client.calls.clear()

    with pytest.raises(QbitConnectionError, match=_REFUSED):
        _SENDS[send](controller)

    assert client.calls == []


#: Every write a change sent in several requests makes.
_LOOPED = (
    "torrents_edit_tracker",
    "torrents_add_trackers",
    "torrents_remove_trackers",
    "torrents_create_category",
    "torrents_set_category",
    "torrents_set_download_limit",
    "torrents_set_upload_limit",
    "torrents_delete",
)


def _halting(controller: TuiController, client: FakeQbitClient) -> None:
    """The internal error comes while the next write is under way."""
    for name in _LOOPED:
        write = getattr(client, name)

        def met(*args: Any, _write: Any = write, **kwargs: Any) -> Any:
            _halt(controller)
            return _write(*args, **kwargs)

        setattr(client, name, met)
    client.calls.clear()


def _sent(client: FakeQbitClient) -> list[str]:
    return [name for name, *_ in client.calls if name in _LOOPED]


def _journal(controller: TuiController) -> list[JournalEntry]:
    read = controller.collect_changes()
    return list(read.entries) if read else []


def _of_three(url: str) -> FakeQbitClient:
    """Three torrents on `url`, on a double that keeps a tracker edited."""
    client = client_of(((url, {"status": 2, "msg": ""}),) * 3)
    edit = client.torrents_edit_tracker

    def applied(torrent_hash: str, original_url: str, new_url: str) -> None:
        edit(torrent_hash, original_url, new_url)
        for entry in client.trackers_by_hash[torrent_hash]:
            if entry["url"] == original_url:
                entry["url"] = new_url

    client.torrents_edit_tracker = applied  # type: ignore[method-assign]
    return client


_TRACKER_CHANGES = {
    "replace": (
        TrackerChange("replace", ALPHA, target=_NEW),
        ALPHA,
        "torrents_edit_tracker",
    ),
    "add": (
        TrackerChange("add", ALPHA, target=_NEW),
        ALPHA,
        "torrents_add_trackers",
    ),
    "remove": (
        TrackerChange("remove", ALPHA),
        ALPHA,
        "torrents_remove_trackers",
    ),
    "passkey": (
        TrackerChange(
            "passkey", "alpha.example", passkey=NEW_KEY, old_passkey=OLD_KEY
        ),
        f"{ALPHA}?passkey={OLD_KEY}",
        "torrents_edit_tracker",
    ),
}


@pytest.mark.parametrize("kind", _TRACKER_CHANGES)
def test_an_internal_error_stops_a_change_of_trackers_at_its_write(
    kind: str,
) -> None:
    change, url, write = _TRACKER_CHANGES[kind]
    client = _of_three(url)
    controller = _controller(client)
    shown = controller.mutations.collect_tracker_plan(change)
    assert shown is not None and len(shown.plan.changes) == 3
    _halting(controller, client)

    with pytest.raises(RuntimeError, match=_REFUSED):
        controller.mutations.apply_tracker_plan(shown, change)

    assert _sent(client) == [write]


def test_what_left_before_an_internal_error_can_be_undone() -> None:
    change = TrackerChange("replace", ALPHA, target=_NEW)
    client = _of_three(ALPHA)
    controller = _controller(client)
    shown = controller.mutations.collect_tracker_plan(change)
    assert shown is not None
    _halting(controller, client)
    with pytest.raises(RuntimeError):
        controller.mutations.apply_tracker_plan(shown, change)

    # A restart: nothing is halted any more.
    restarted = _controller(client)
    (entry,) = _journal(restarted)
    fresh = restarted.mutations.collect_undo_plan(entry)

    assert not isinstance(fresh, str)
    assert entry.record is not None and len(entry.record.torrents) == 1
    assert len(fresh.plan.changes) == 1


def test_an_internal_error_stops_an_undo_at_its_write() -> None:
    change = TrackerChange("replace", ALPHA, target=_NEW)
    client = _of_three(ALPHA)
    done = _controller(client)
    shown = done.mutations.collect_tracker_plan(change)
    assert shown is not None
    done.mutations.apply_tracker_plan(shown, change)
    controller = _controller(client)
    (entry,) = _journal(controller)
    fresh = controller.mutations.collect_undo_plan(entry)
    assert not isinstance(fresh, str) and len(fresh.plan.changes) == 3
    _halting(controller, client)

    with pytest.raises(RuntimeError, match=_REFUSED):
        controller.mutations.apply_undo_plan(fresh)

    assert len(_sent(client)) == 1


_REQUESTS = {
    "a category to create": (
        {"action": "category_set", "category": "books"},
        {"create_category": True},
        "torrents_create_category",
    ),
    "two limits": (
        {"action": "throttle", "download_limit": 1024},
        {"upload_limit": 2048},
        "torrents_set_download_limit",
    ),
}


@pytest.mark.parametrize("asked", _REQUESTS)
def test_an_internal_error_stops_an_action_between_its_writes(
    asked: str,
) -> None:
    first, second, write = _REQUESTS[asked]
    client = _client()
    controller = _controller(client)
    hashes = (client.torrents[0]["hash"],)
    requests = (TorrentRequest(hashes=hashes, **first, **second),)
    shown = controller.mutations.collect_action_plans(requests)
    assert shown is not None
    _halting(controller, client)

    outcome = controller.mutations.apply_action_plans(shown, requests)

    assert outcome is not None and _REFUSED in str(outcome.error)
    assert _sent(client) == [write]


def test_an_internal_error_stops_a_delete_between_its_two_calls() -> None:
    client = _files_client()
    delete = client.torrents_delete

    def gone(*args: Any, **kwargs: Any) -> None:
        delete(*args, **kwargs)
        hashes = kwargs["torrent_hashes"]
        client.torrents = [
            one for one in client.torrents if one["hash"] not in hashes
        ]

    client.torrents_delete = gone  # type: ignore[method-assign]
    controller = _controller(client)
    # The second keeps its files, which the third uses; the first does not.
    kept, removed = client.torrents[1]["hash"], client.torrents[0]["hash"]
    shown = controller.mutations.collect_delete_plans((removed, kept))
    assert shown is not None
    _halting(controller, client)

    outcome = controller.mutations.apply_delete_plan(shown, "files")

    assert _sent(client) == ["torrents_delete"]
    assert outcome is not None
    error = outcome.error
    assert isinstance(error, PartialDeleteError) and _REFUSED in str(error)
    assert [one.hash for one in error.removed] == [kept]
    (entry,) = _journal(_controller(client))
    assert entry.record is not None
    assert [one.hash for one in entry.record.torrents] == [kept]


def test_an_internal_error_met_reading_the_delete_again_sends_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shell, client, asked = _to_delete()
    # The second choice: the one which removes files, and reads again first.
    _open(shell, (*asked, "down"))
    client.calls.clear()
    listing = client.torrents_info
    deleting: list[bool] = []
    reread: list[bool] = []
    delete = mutations.apply_bulk_torrent_action

    def under_way(*args: Any) -> Any:
        deleting.append(True)
        return delete(*args)

    def stopped(*args: Any, **kwargs: Any) -> Any:
        if deleting:
            reread.append(True)
            _halt(shell.stage.controller)
        return listing(*args, **kwargs)

    monkeypatch.setattr(mutations, "apply_bulk_torrent_action", under_way)
    client.torrents_info = stopped  # type: ignore[method-assign]

    _keys(shell, "enter")

    assert reread and _written(client) == []
    assert _REFUSED in _said(shell)
    assert "not confirmed" not in _said(shell).lower()
    assert _journal(shell.stage.controller) == []


def test_an_instance_still_signing_in_sends_no_login_once_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _FakeQbit()
    address = f"http://127.0.0.1:{server.port}"
    settings = QbitConfig(host=address, username="admin", password="secret")
    app = CanvasApp(
        refresh_interval=60.0,
        connect=lambda name: (
            lambda: create_qbit_client(settings),
            address,
        ),
    )
    other = app._member("other")
    answered = server._answer_to

    def met(request: Any, body: bytes, cookie: str | None) -> Any:
        app._halt(app.controller, ValueError("boom"))
        return answered(request, body, cookie)

    monkeypatch.setattr(server, "_answer_to", met)
    try:
        # What the given-up sign-in raises is not what is looked at.
        with suppress(Exception):
            other.collect_refresh()
    finally:
        server.close()

    assert server.requests
    assert not [one for one in server.requests if one[0] == "POST"]


def test_a_read_sent_once_stays_so_through_the_client_of_the_controller() -> (
    None
):
    server = _FakeQbit()
    address = f"http://127.0.0.1:{server.port}"
    settings = QbitConfig(host=address, username="admin", password="secret")
    path = "/api/v2/torrents/files"
    for method in ("GET", "POST"):
        server.answers[(method, path)] = (500, b"")
    controller = TuiController(
        client_factory=lambda: create_qbit_client(settings), host=address
    )
    try:
        with controller.remote_operation() as client, send_once(client):
            with pytest.raises(Exception, match="not sent again"):
                client.torrents_files(torrent_hash="a" * 40)
    finally:
        server.close()

    assert [one for _, one in server.requests].count(path) == 1


def test_no_further_batch_is_added_after_an_internal_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(torrent_import, "IMPORT_BATCH_SIZE", 1)
    for name in ("one", "two"):
        info = {"length": 3, "name": name, "piece length": 16384, "pieces": ""}
        (tmp_path / f"{name}.torrent").write_bytes(bencode({"info": info}))
    client = _client()
    controller = _controller(client)
    fresh = controller.mutations.collect_import_plan(str(tmp_path))
    assert fresh is not None and len(fresh.plan.ready) == 2
    add = client.torrents_add

    def stopped(**kwargs: Any) -> Any:
        _halt(controller)
        return add(**kwargs)

    client.torrents_add = stopped  # type: ignore[method-assign]

    controller.mutations.apply_import_plan(
        fresh, category=None, save_path=None, tags=(), stopped=False
    )

    assert _written(client) == ["torrents_add"]

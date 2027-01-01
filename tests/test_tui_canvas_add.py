from __future__ import annotations

import json
import re
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.features.torrent_import import (
    TorrentImportError,
    parse_add_source,
)
from qbit_core.shared.bencode import decode_torrent
from qbit_ops.changes_store import changes_directory, read_journal
from qbit_ops.cli.app import app
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import Instance
from qbit_ops.tui.canvas.typed import typed
from qbit_ops.tui.canvas.windows.add import AddWindow, as_source
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import TuiController
from tests.canvas_library import (
    HOST,
    library_client,
    read_again,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.integration._bencode import bencode
from tests.support import FakeQbitClient

pytestmark = pytest.mark.tui

HASH = "abcdef0123456789abcdef0123456789abcdef01"
SECRET = "k3y0passed0by0the0tracker"
MAGNET = (
    f"magnet:?xt=urn:btih:{HASH}&dn=Open+Film"
    f"&tr=https%3A%2F%2Ft.example%2F{SECRET}%2Fannounce"
)
URL = f"https://t.example/get?passkey={SECRET}"
TORRENT = b"d4:infod6:lengthi3e4:name4:demo12:piece lengthi16384e6:pieces0:ee"


class Later:
    """A thread for the tests: the work ends when they say so."""

    def __init__(self) -> None:
        self._waits: list[tuple[Callable[[], Any], Callable[..., None]]] = []

    def __call__(
        self, work: Callable[[], Any], done: Callable[..., None]
    ) -> bool:
        if self._waits:
            return False
        self._waits.append((work, done))
        return True

    def started(self) -> tuple[Callable[[], Any], Callable[..., None]]:
        return self._waits.pop()

    def end(self) -> None:
        work, done = self.started()
        try:
            result = work()
        except Exception as error:
            done(None, error)
        else:
            done(result, None)


@pytest.fixture
def client() -> FakeQbitClient:
    client = library_client()
    client.categories = {"films": {"savePath": "/data/films"}}
    client.preferences |= {"auto_tmm_enabled": True, "save_path": "/data"}
    return client


@pytest.fixture
def shell(client: FakeQbitClient) -> Shell:
    return shell_on(client)


@pytest.fixture(autouse=True)
def own_journal(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def _sent(client: FakeQbitClient) -> list[dict[str, Any]]:
    return [
        kwargs for name, _, kwargs in client.calls if name == "torrents_add"
    ]


def _press(shell: Shell, *keys: str) -> None:
    for key in keys:
        shell.press_key(key)


# -- what is sent ------------------------------------------------------------


def test_what_the_fields_say_is_what_is_sent(
    shell: Shell, client: FakeQbitClient
) -> None:
    shell.paste(MAGNET)
    _press(shell, "down", "right", "down", "space")
    _press(shell, "down", *"rare, Keep", "down", *"/data/new")
    wait(shell, 1)
    said = screen(shell)
    assert "Open Film" in said and "/data/new" in said

    _press(shell, "enter")

    (sent,) = _sent(client)
    assert sent["urls"] == [MAGNET]
    assert sent["category"] == "films"
    assert sorted(sent["tags"]) == ["Keep", "rare"]
    assert sent["save_path"] == "/data/new"
    assert sent["is_stopped"] is True
    assert shell.stage.window is None
    assert "Added Open Film" in screen(shell)


def test_a_file_is_read_then_sent(
    shell: Shell, client: FakeQbitClient, tmp_path: Path
) -> None:
    path = tmp_path / "a demo.torrent"
    path.write_bytes(TORRENT)
    _press(shell, "+")
    shell.paste(str(path).replace(" ", "\\ "))
    wait(shell, 1)
    assert "demo" in screen(shell) and "3 B" in screen(shell)

    _press(shell, "enter")

    (sent,) = _sent(client)
    assert sent["torrent_files"] == [TORRENT]
    assert (sent["is_stopped"], sent["category"]) == (False, None)


def test_nothing_is_sent_that_was_not_read_and_shown(
    shell: Shell, client: FakeQbitClient
) -> None:
    shell.paste(MAGNET)
    _press(shell, "enter")
    assert _sent(client) == []

    wait(shell, 1)
    _press(shell, "down", "right", "enter")
    assert _sent(client) == []

    wait(shell, 1)
    assert "/data/films" in screen(shell)
    _press(shell, "enter")
    assert [sent["category"] for sent in _sent(client)] == ["films"]


def test_nothing_is_done_in_a_window_too_small_to_show_it(
    shell: Shell, client: FakeQbitClient
) -> None:
    small = (79, 30)
    screen(shell, *small)
    shell.paste(MAGNET)
    _press(shell, "+")
    assert shell.stage.window is None

    screen(shell)
    shell.paste(MAGNET)
    wait(shell, 1)
    screen(shell, *small)
    _press(shell, "enter")
    shell.scroll(1)
    assert _sent(client) == [] and not shell.finished

    screen(shell)
    _press(shell, "enter")
    screen(shell, *small)
    wait(shell, 20)
    assert "Added Open Film" in screen(shell)

    screen(shell, *small)
    _press(shell, "q")
    assert shell.finished


def test_an_answer_about_an_older_source_is_not_shown() -> None:
    client, later = library_client(), Later()
    shell = shell_on(client, run=later)
    _press(shell, "+")
    later.end()
    shell.paste(MAGNET)
    wait(shell, 1)
    _press(shell, "backspace")
    shell.advance(shell.stage.now + 0.05)
    later.end()

    assert "Open Film" not in screen(shell)
    _press(shell, "enter")
    assert "Adding" not in screen(shell)


def test_a_read_that_cannot_start_is_tried_again() -> None:
    later = Later()
    shell = shell_on(library_client(), run=later)
    shell.paste(MAGNET)
    wait(shell, 2)
    later.end()
    wait(shell, 1)
    later.end()

    assert "Open Film" in screen(shell)


def test_pressing_twice_adds_once(client: FakeQbitClient) -> None:
    later = Later()
    shell = shell_on(client, run=later)
    shell.paste(MAGNET)
    later.end()
    wait(shell, 1)
    later.end()
    _press(shell, "down", "down", "down", "enter")
    adding = screen(shell)
    shell.paste("later")
    _press(shell, "enter", "x", "up", "up", "right")
    shell.paste(f"magnet:?xt=urn:btih:{'9' * 40}&dn=Other")
    assert screen(shell) == adding
    for text in ("Category", "Start Right Away", " Close "):
        row, line = next(
            (row, line)
            for row, line in enumerate(adding.split("\n"))
            if text in line
        )
        x = line.index("Add" if text == " Close " else text)
        assert not shell.draw(120, 36).rows[row][x].bold
        shell.press(x, row)
        assert screen(shell) == adding
    wait(shell, 2)
    assert _sent(client) == []
    assert "Adding" in screen(shell) and "Cancel" not in screen(shell)

    later.end()
    wait(shell, 1)

    (sent,) = _sent(client)
    assert (sent["urls"], sent["is_stopped"]) == ([MAGNET], False)
    assert shell.stage.window is None


@pytest.mark.parametrize("quits", [True, False])
def test_what_has_not_started_can_still_be_given_up(quits: bool) -> None:
    client, later, leaving = library_client(), Later(), []
    shell = shell_on(client, run=later, leaving=lambda: bool(leaving))
    shell.paste(MAGNET)
    later.end()
    wait(shell, 1)
    later.end()
    _press(shell, "enter")
    adding = screen(shell)
    shell.paste(MAGNET)
    assert screen(shell) == adding
    _press(shell, *([] if quits else ["escape"]))
    leaving += [True] * quits
    later.end()

    assert _sent(client) == []
    assert "ot added" in screen(shell)


def test_a_source_changed_then_put_back_is_ready_at_once() -> None:
    client, later = library_client(), Later()
    shell = shell_on(client, run=later)
    shell.paste(MAGNET)
    later.end()
    wait(shell, 1)
    _press(shell, "x")
    wait(shell, 0.2)
    _press(shell, "backspace")
    wait(shell, 0.2)
    later.end()
    wait(shell, 1)
    _press(shell, "enter")
    later.end()

    assert len(_sent(client)) == 1


def test_a_sheet_says_when_it_is_too_early_to_add() -> None:
    client, later = library_client(), Later()
    shell = shell_on(client, run=later)
    shell.paste(MAGNET)
    later.end()
    wait(shell, 1)
    later.end()
    assert shell.stage.run(lambda: None, lambda *end: None)
    _press(shell, "enter")

    assert "another request" in screen(shell)
    assert "Try Again" in screen(shell)


@pytest.mark.parametrize(
    ("answer", "state"), [("Ok.", "applied"), ("Fails.", "unconfirmed")]
)
def test_the_journal_keeps_an_add_as_it_keeps_the_command_s(
    client: FakeQbitClient,
    runner: CliRunner,
    configure_qbit_backend: Callable[..., Any],
    answer: str,
    state: str,
) -> None:
    client.torrents_add_answer = answer
    configure_qbit_backend(client=client)
    command = ["torrents", "add", MAGNET, "--no-dry-run", "--yes"]
    runner.invoke(app, command)
    shell = shell_on(client)
    shell.paste(MAGNET)
    wait(shell, 1)

    _press(shell, "enter")

    assert len(_sent(client)) == 2
    mine, the_command_s = read_journal()
    assert mine.state == the_command_s.state == state
    assert mine.record == the_command_s.record
    assert mine.record is not None
    assert mine.record.action == "torrents_add"


def test_an_add_the_journal_could_not_keep_says_so(
    shell: Shell, client: FakeQbitClient, tmp_path: Path
) -> None:
    changes = changes_directory()
    changes.parent.mkdir(parents=True, exist_ok=True)
    changes.write_text("a file where the folder goes", encoding="utf-8")
    shell.paste(MAGNET)
    wait(shell, 1)

    _press(shell, "enter")

    assert len(_sent(client)) == 1
    assert shell.stage.window is None
    assert "not recorded" in screen(shell)


def test_a_torrent_already_there_is_not_sent(client: FakeQbitClient) -> None:
    client.torrents.append({**torrent(9), "hash": HASH})
    shell = shell_on(client)
    shell.paste(MAGNET)
    wait(shell, 1)
    assert "Already here" in screen(shell)

    _press(shell, "enter")

    assert _sent(client) == []


def test_a_plan_is_never_sent_to_another_client() -> None:
    first, second = library_client(), library_client()
    clients = iter([first, second])
    controller = TuiController(client_factory=lambda: next(clients), host=HOST)
    controller.refresh()
    fresh = controller.mutations.collect_add_plan(MAGNET, None, None)
    controller.reset_connection(HOST)
    controller.collect_instance_lists()

    outcome = controller.mutations.apply_add_plan(
        fresh, category=None, save_path=None, tags=(), stopped=False
    )

    assert outcome is None
    assert _sent(first) == _sent(second) == []


def test_a_plan_read_by_one_controller_is_refused_by_another(
    tmp_path: Path,
) -> None:
    home, nas = library_client(), library_client()
    first = TuiController(client_factory=lambda: home, host=HOST)
    other = TuiController(client_factory=lambda: nas, host=HOST)
    first.refresh()
    other.refresh()
    one = first.mutations.collect_add_plan(MAGNET, None, None)
    folder = first.mutations.collect_import_plan(str(_folder(tmp_path)))
    assert folder is not None

    outcome = other.mutations.apply_add_plan(
        one, category=None, save_path=None, tags=(), stopped=True
    )
    result = other.mutations.apply_import_plan(
        folder, category=None, save_path=None, tags=(), stopped=True
    )

    assert _sent(home) == _sent(nas) == []
    assert (outcome, result) == (None, None)
    assert not other.mutations.lists_client_of(one)


def test_nothing_is_added_to_an_instance_the_page_does_not_show() -> None:
    first, second = library_client(), library_client()
    clients = iter([first, second])
    controller = TuiController(client_factory=lambda: next(clients), host=HOST)
    asked: list[None] = []
    shell = Shell(controller, refresh=lambda: asked.append(None))
    controller.refresh()
    controller.reset_connection(HOST)
    shell.paste(MAGNET)
    wait(shell, 1)
    assert len(asked) == 1
    assert "The connection changed" in screen(shell)
    _press(shell, "enter")
    wait(shell, 1)
    assert len(asked) == 2

    fresh = controller.mutations.collect_add_plan(MAGNET, None, None)
    assert (
        controller.mutations.apply_add_plan(
            fresh, category=None, save_path=None, tags=(), stopped=False
        )
        is None
    )
    assert _sent(second) == []

    controller.refresh()
    wait(shell, 1)
    _press(shell, "enter")
    assert (len(_sent(first)), len(_sent(second))) == (0, 1)


def test_an_add_does_not_wait_for_a_page_which_is_not_read_again() -> None:
    clients = [library_client(), library_client()]
    waiting = iter(clients)
    controller = TuiController(client_factory=lambda: next(waiting), host=HOST)
    shell = Shell(controller)
    controller.refresh()
    controller.reset_connection(HOST)
    shell.paste(MAGNET)
    wait(shell, 60)

    assert "The connection changed" in screen(shell)
    assert "Try Again" in screen(shell)

    controller.refresh()
    wait(shell, 1)
    assert "The connection changed" not in screen(shell)
    _press(shell, "enter")
    assert [len(_sent(client)) for client in clients] == [0, 1]


def test_an_add_under_way_is_not_to_be_tried_again() -> None:
    clients = iter([library_client(), library_client()])
    later = Later()
    controller = TuiController(client_factory=lambda: next(clients), host=HOST)
    shell = Shell(controller, run=later)
    controller.refresh()
    shell.paste(MAGNET)
    later.end()
    wait(shell, 1)
    later.end()
    _press(shell, "enter")

    controller.reset_connection(HOST)
    controller.refresh()

    said = screen(shell)
    assert "Adding…" in said and "Try Again" not in said


def test_a_sheet_survives_a_connection_cut_for_a_moment() -> None:
    clients = [library_client(), library_client()]
    waiting = iter(clients)
    controller = TuiController(client_factory=lambda: next(waiting), host=HOST)
    shell = Shell(controller)
    controller.refresh()
    shell.paste(MAGNET)
    wait(shell, 1)
    controller.reset_connection(HOST)
    controller.refresh()
    wait(shell, 1)
    assert "Reading the library" not in screen(shell)
    _press(shell, "enter")

    assert [len(_sent(client)) for client in clients] == [0, 1]


def test_a_source_pasted_on_another_takes_its_place(
    shell: Shell, client: FakeQbitClient
) -> None:
    other = f"magnet:?xt=urn:btih:{'9' * 40}&dn=Other"
    shell.paste(MAGNET)
    shell.paste(other)
    wait(shell, 1)
    _press(shell, "down")
    shell.paste(URL)
    shell.paste(other)
    wait(shell, 1)
    _press(shell, "enter")

    (sent,) = _sent(client)
    assert sent["urls"] == [other]


# -- what fails --------------------------------------------------------------


@pytest.mark.parametrize("answer", ["Fails.", "a page of the proxy"])
def test_a_refusal_is_said_and_the_sheet_stays(
    shell: Shell, client: FakeQbitClient, answer: str
) -> None:
    client.torrents_add_answer = answer
    shell.paste(MAGNET)
    wait(shell, 1)
    _press(shell, "enter")
    wait(shell, 1)
    assert "Try Again" in screen(shell)

    client.torrents_add_answer = "Ok."
    _press(shell, "enter")
    wait(shell, 1)
    assert len(_sent(client)) == 1 and "Open Film" in screen(shell)

    _press(shell, "enter")
    assert shell.stage.window is None


def test_an_answer_that_never_came_is_looked_up_before_a_second_try(
    shell: Shell, client: FakeQbitClient
) -> None:
    def cut(**kwargs: Any) -> Any:
        client.torrents.append({**torrent(9), "hash": HASH})
        raise ConnectionError("cut")

    client.torrents_add = cut  # type: ignore[method-assign]
    shell.paste(MAGNET)
    wait(shell, 1)
    _press(shell, "enter")
    assert "may or may not" in _noted(shell)

    _press(shell, "enter")
    wait(shell, 1)
    assert _noted(shell).endswith("Already here")


def test_a_connection_that_changed_is_said() -> None:
    clients = [library_client(), library_client()]
    waiting = iter(clients)
    controller = TuiController(client_factory=lambda: next(waiting), host=HOST)
    shell = Shell(controller)
    controller.refresh()
    shell.paste(MAGNET)
    wait(shell, 1)
    controller.reset_connection(HOST)
    _press(shell, "enter")
    wait(shell, 1)

    assert "connection changed" in _noted(shell)
    assert [_sent(client) for client in clients] == [[], []]


@pytest.mark.parametrize(
    ("answer", "said"),
    [("Ok.", "✓ Added Open"), ("Fails.", "! Open Film: refused")],
)
def test_the_end_is_said_even_once_the_sheet_is_closed(
    answer: str, said: str
) -> None:
    client, later = library_client(torrents_add_answer=answer), Later()
    shell = shell_on(client, run=later)
    shell.paste(MAGNET)
    later.end()
    wait(shell, 1)
    later.end()
    _press(shell, "enter")
    work, done = later.started()
    outcome = work()
    _press(shell, "escape", "i")
    done(outcome, None)

    assert not isinstance(shell.stage.window, AddWindow)
    assert shell.stage.window is not None
    assert said in screen(shell)


def test_an_unknown_end_is_said_over_a_lost_connection() -> None:
    client, later = library_client(), Later()
    shell = shell_on(client, run=later)

    def cut(**kwargs: Any) -> Any:
        raise ConnectionError("cut")

    client.torrents_add = cut  # type: ignore[method-assign]
    shell.paste(MAGNET)
    later.end()
    wait(shell, 1)
    later.end()
    _press(shell, "enter")
    work, done = later.started()
    outcome = work()
    _press(shell, "escape")
    done(outcome, None)
    shell.stage.controller.apply_refresh_failure(ConnectionError("cut"))
    wait(shell, 1)

    assert "may or may not have been added" in screen(shell)
    wait(shell, 10)
    assert "may or may not" not in screen(shell)


# The name of a Python class, as no screen is to show it.
_CLASS = re.compile(r"\b[A-Z]\w*(?:Error|Exception)\b|'str'|NoneType")


@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (TimeoutError(), "no answer in time"),
        (TypeError("'str' object has no attribute 'keys'"), "unexpected"),
        (AttributeError("'NoneType' object"), "unexpected"),
    ],
    ids=["wordless", "type", "attribute"],
)
@pytest.mark.parametrize("source", ["magnet", "folder"])
def test_a_read_that_failed_names_no_class(
    shell: Shell,
    client: FakeQbitClient,
    tmp_path: Path,
    source: str,
    failure: Exception,
    said: str,
) -> None:
    def refuse(**kwargs: Any) -> Any:
        raise failure

    client.torrents_info = refuse  # type: ignore[method-assign]
    if source == "magnet":
        shell.paste(MAGNET)
    else:
        shell.paste(str(_folder(tmp_path)))
    wait(shell, 1)

    assert said in _noted(shell).lower()
    assert not _CLASS.search(screen(shell))


@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (ConnectionError("cut"), "may or may not have been added"),
        (RuntimeError("boom"), "not added"),
    ],
    ids=["no answer", "defect"],
)
def test_a_source_not_added_names_no_class(
    shell: Shell, client: FakeQbitClient, failure: Exception, said: str
) -> None:
    def refuse(**kwargs: Any) -> Any:
        raise failure

    client.torrents_add = refuse  # type: ignore[method-assign]
    shell.paste(MAGNET)
    wait(shell, 1)
    _press(shell, "enter")

    assert said in _noted(shell).lower()
    assert not _CLASS.search(screen(shell))


@pytest.mark.parametrize(
    ("failure", "said"),
    [
        (ConnectionError("cut"), "may or may not have been added"),
        (RuntimeError(), "refused the batch; torrents"),
    ],
    ids=["no answer", "wordless"],
)
def test_a_folder_not_added_names_no_class(
    shell: Shell,
    client: FakeQbitClient,
    tmp_path: Path,
    failure: Exception,
    said: str,
) -> None:
    def refuse(**kwargs: Any) -> Any:
        raise failure

    client.torrents_add = refuse  # type: ignore[method-assign]
    shell.paste(str(_folder(tmp_path)))
    wait(shell, 1)
    _press(shell, "enter")

    assert said in _noted(shell)
    assert not _CLASS.search(screen(shell))


def test_a_read_that_failed_is_cleaned_and_can_be_tried_again(
    shell: Shell, client: FakeQbitClient
) -> None:
    read = client.torrents_info

    def refuse(**kwargs: Any) -> Any:
        raise RuntimeError(f"\x1b[2Jrefused {URL}")

    client.torrents_info = refuse  # type: ignore[method-assign]
    shell.paste(MAGNET)
    wait(shell, 1)

    said = _noted(shell)
    assert "refused" in said
    assert "\x1b" not in said and SECRET not in said

    client.torrents_info = read  # type: ignore[method-assign]
    _press(shell, "enter")
    wait(shell, 1)
    assert "Open Film" in _noted(shell)


def test_the_sheet_works_without_the_categories(client: FakeQbitClient) -> None:
    def lost() -> Any:
        raise RuntimeError("lost")

    client.torrents_categories = lost  # type: ignore[method-assign]
    shell = shell_on(client)
    shell.paste(MAGNET)
    wait(shell, 1)
    assert "could not be read" in screen(shell)
    _press(shell, "enter")

    (sent,) = _sent(client)
    assert sent["category"] is None


def test_a_sheet_opened_again_too_early_still_offers_the_categories(
    client: FakeQbitClient,
) -> None:
    later = Later()
    shell = shell_on(client, run=later)
    _press(shell, "+", "escape", "+")
    later.end()
    wait(shell, 1)
    later.end()
    _press(shell, "down", "right")
    assert "‹ films ›" in screen(shell)

    client.categories = {"audio": {}, "films": {}}
    controller = shell.stage.controller
    _press(shell, "escape", "+", "down", "right")
    later.end()
    assert controller.state.categories_available == ("audio", "films")
    assert "‹ films ›" in screen(shell)


@pytest.mark.parametrize(
    "source",
    [
        MAGNET,
        URL,
        f"{MAGNET[:20]}zz{MAGNET}",
        MAGNET[1:],
        f'"{MAGNET}"',
        f"magnet:?tr=https://t.example/{SECRET}&xt=urn:btih:{HASH}",
        f"https://{SECRET}.t.example/a.torrent",
        f"https://me:{SECRET}@t.example/a.torrent",
        f"t.example/{SECRET}/announce",
        f"t.example/{SECRET}/announce?a=1",
        f"example%2F{SECRET}%2Fannounce",
        f"tr=https%253A%252F%252Ft.example%252F{SECRET}%252Fannounce",
        f"/tmp/x/passkey={SECRET}.zip",
    ],
)
def test_a_passkey_never_shows(
    shell: Shell, client: FakeQbitClient, source: str
) -> None:
    for keys in ("2/", "2/ ", "+ ", *("+" + "↓" * n for n in (3, 4))):
        _press(shell, "escape", "escape")
        names = {"↓": "down", " ": "space"}
        _press(shell, *(names.get(key, key) for key in keys))
        shell.paste(source)
        for _ in range(2):
            assert SECRET[:6] not in screen(shell)
            wait(shell, 1)
    _press(shell, "escape", "escape")
    for answer in ("Fails.", "Ok."):
        client.torrents_add_answer = answer
        _press(shell, "+")
        for part in (source[:60], source[60:]):
            shell.paste(part)
            assert SECRET[:6] not in screen(shell)
        for key in ("down", "enter", "escape"):
            wait(shell, 1)
            assert SECRET[:6] not in screen(shell)
            _press(shell, key)
        assert SECRET[:6] not in screen(shell)


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("rare, Tom & Jerry?", "rare, Tom & Jerry?"),
        (f"/data/{HASH}.torrent", f"/data/{HASH}.torrent"),
        (f"/mnt/dl.example.org/{HASH}/x", f"/mnt/dl.example.org/{HASH}/x"),
        ("magnet:?xt=urn:btih:abcd", "magnet:?xt=urn:btih:abcd"),
        (MAGNET, f"magnet:?xt=urn:btih:{HASH[:8]}…"),
        ("https://t.example", "https://t.example"),
        ("https://t.example/a", "https://t.example/…"),
        ("a\x1b[2J", visible("a\x1b[2J")),
        (f"/data/passkey={SECRET}/x", "/data/…/x"),
        (f"C:\\a\\passkey={SECRET}", "C:\\a\\…"),
    ],
)
def test_what_is_typed_shows_as_far_as_it_may(text: str, shown: str) -> None:
    assert typed(text) == shown


def test_no_control_character_comes_from_what_is_shown(
    client: FakeQbitClient,
) -> None:
    hostile = "\x1b[2Jevil"
    client.categories = {hostile: {"savePath": f"/data/{hostile}"}}
    shell = shell_on(client)
    _press(shell, "+")
    for _ in range(4):
        shell.paste(hostile)
        _press(shell, "down")
        assert "\x1b" not in screen(shell)
    _press(shell, "escape")
    shell.paste(MAGNET)
    _press(shell, "down", "right")
    wait(shell, 1)

    assert screen(shell).count(visible(hostile)) == 2
    assert "\x1b" not in screen(shell)


@pytest.mark.parametrize("source", [MAGNET, URL])
def test_where_it_lands_always_shows(
    shell: Shell, client: FakeQbitClient, source: str
) -> None:
    shell.paste(source.replace("Open", "Open" * 40))
    wait(shell, 1)
    assert "In /data " in screen(shell)

    _press(shell, *["down"] * 4, *f"/{'very/' * 30}far/away")
    wait(shell, 1)
    assert (
        "far/away "
        in screen(shell).split(
            "Its size" if source is MAGNET else "What it holds"
        )[1]
    )

    client.preferences.clear()
    _press(shell, "escape")
    shell.paste(source)
    wait(shell, 1)
    assert "qBittorrent chooses the folder" in screen(shell)


def test_a_long_name_does_not_hide_that_it_is_there(
    client: FakeQbitClient,
) -> None:
    client.torrents.append({**torrent(9), "hash": HASH})
    shell = shell_on(client)
    shell.paste(MAGNET.replace("Open", "Open" * 40))
    wait(shell, 1)

    assert "Already here" in screen(shell)


def test_a_long_category_stays_in_its_line(client: FakeQbitClient) -> None:
    client.categories = {"long" * 20: {}}
    shell = shell_on(client)
    _press(shell, "+", "down", "right")

    (line,) = [
        line for line in screen(shell).split("\n") if "Start Right" in line
    ]
    (chosen,) = [line for line in screen(shell).split("\n") if "long" in line]
    assert "Category  ‹ long" in chosen
    assert chosen.rindex("│") == line.rindex("│")


@pytest.mark.parametrize(
    ("place", "typed"),
    [
        (0, "some words"),
        (0, "/nowhere/at/all.torrent"),
        (0, "magnet:?dn=nothing"),
        (3, "magnet:?xt=urn"),
        (3, "https://t.example"),
        (4, "relative/folder"),
        (4, "https://t.example"),
    ],
)
def test_what_cannot_be_sent_is_explained(
    shell: Shell, client: FakeQbitClient, place: int, typed: str
) -> None:
    _press(shell, "+")
    if place:
        shell.paste(MAGNET)
    wait(shell, 1)
    before = _noted(shell)
    _press(shell, *["down"] * place)
    shell.paste(typed)
    wait(shell, 1)

    assert _noted(shell) not in ("", before)
    assert "Try Again" not in screen(shell)
    _press(shell, "enter")
    assert _sent(client) == []


def test_a_long_note_of_wide_characters_keeps_within_its_rows(
    shell: Shell,
) -> None:
    _press(shell, "+")
    window = shell.stage.window
    assert isinstance(window, AddWindow)
    window._refusal = "漢字 " * 100

    rows = [row for row in screen(shell).split("\n") if "漢" in row]

    assert len(rows) == window.note_lines
    assert all(
        2 * (row.count("漢") + row.count("字")) <= window.note_width
        for row in rows
    )
    assert "…" in rows[-1]


def _noted(shell: Shell) -> str:
    assert isinstance(shell.stage.window, AddWindow)
    return " ".join(text for text, _ in shell.stage.window.notes())


def test_one_source_alone_says_what_is_wrong_with_it() -> None:
    with pytest.raises(TorrentImportError) as refusal:
        parse_add_source(f"magnet:?tr=https://t.example/{SECRET}")

    assert SECRET not in str(refusal.value)
    assert parse_add_source(MAGNET).info_hash == HASH


# -- the sheet ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "source"),
    [
        (f"  {MAGNET}\n", MAGNET),
        ("HTTPS://t.example/a", "HTTPS://t.example/a"),
        ("'/tmp/a b.torrent'", "/tmp/a b.torrent"),
        ("'/tmp/a\\ b.torrent'", "/tmp/a\\ b.torrent"),
        (f'"{MAGNET}"', MAGNET),
        ("/tmp/a\\ \\[b\\]\\ \\(c\\).torrent", "/tmp/a [b] (c).torrent"),
        ("\\\\nas\\a.torrent", "\\\\nas\\a.torrent"),
        ("/tmp/a\\ b.torrent ", "/tmp/a b.torrent"),
        ("C:\\data\\a.TORRENT", "C:\\data\\a.TORRENT"),
        ("example", ""),
        ("magnet", ""),
        ("'", ""),
        ("", ""),
        ("/data/films", "/data/films"),
        ("'/data/my films/'", "/data/my films/"),
        ("downloads/", "downloads/"),
        ("a.ZIP", "a.ZIP"),
        ("C:\\data\\torrents", "C:\\data\\torrents"),
        ("/", ""),
        ("a/", ""),
    ],
)
def test_what_looks_like_a_source(text: str, source: str) -> None:
    assert as_source(text) == source


def test_other_text_opens_nothing(shell: Shell) -> None:
    shell.paste("a sentence\nfrom somewhere")

    assert shell.stage.window is None


def test_no_key_leaves_a_sheet_by_accident(shell: Shell) -> None:
    _press(shell, "+")
    for _ in range(5):
        _press(shell, *"qQ1t*?i")
        _press(shell, "tab")

    assert not shell.finished
    assert isinstance(shell.stage.window, AddWindow)
    _press(shell, "escape")
    assert shell.stage.window is None


def test_a_sheet_answers_the_pointer(shell: Shell) -> None:
    _press(shell, "+")
    wait(shell, 1)

    def click(text: str) -> None:
        lines = screen(shell).split("\n")
        row = next(n for n, line in enumerate(lines) if text in line)
        shell.press(lines[row].index(text), row)

    click("Category")
    assert "films" in screen(shell)
    before = screen(shell)
    click("Start Right Away")
    assert screen(shell) != before
    click("Tags")
    _press(shell, *"qt")
    assert "qt" in screen(shell)
    click("Cancel")
    assert shell.stage.window is None


@pytest.mark.parametrize("size", [(120, 36), (200, 60)])
def test_a_sheet_does_not_move_while_it_is_filled(
    shell: Shell, size: tuple[int, int]
) -> None:
    def top() -> int:
        lines = screen(shell, *size).split("\n")
        return next(n for n, line in enumerate(lines) if "Add Torrents" in line)

    _press(shell, "+")
    empty = top()
    shell.paste(MAGNET)
    wait(shell, 1)

    assert top() == empty


# -- a folder or a .zip ------------------------------------------------------


def _file(name: str) -> bytes:
    info = {
        "name": name,
        "piece length": 16384,
        "pieces": b"0" * 20,
        "length": 16384,
    }
    return bencode({"info": info})


def _folder(tmp_path: Path, files: dict[str, bytes] | None = None) -> Path:
    folder = tmp_path / "batch"
    folder.mkdir()
    for name, data in (files or TWO).items():
        (folder / name).write_bytes(data)
    return folder


def _zip(tmp_path: Path, files: dict[str, bytes] | None = None) -> Path:
    path = tmp_path / "batch.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in (files or TWO).items():
            archive.writestr(name, data)
    return path


TWO = {"a.torrent": _file("a"), "b.torrent": _file("b")}
MIXED = TWO | {
    "c.torrent": _file("c"),
    "twin.torrent": _file("a"),
    "old-backup.torrent": b"half-written",
    "notes.txt": b"not a torrent",
}


def _journal(shell: Shell) -> list[str]:
    read = shell.stage.controller.collect_changes()
    entries = () if read is None else read.entries
    return [entry.record.action for entry in entries if entry.record]


@pytest.mark.parametrize("packed", [_folder, _zip])
def test_a_folder_counts_what_the_command_counts(
    client: FakeQbitClient,
    tmp_path: Path,
    packed: Callable[..., Path],
    runner: CliRunner,
    configure_qbit_backend: Callable[..., Any],
) -> None:
    source = packed(tmp_path, MIXED)
    there = decode_torrent(MIXED["c.torrent"]).info_hash
    client.torrents.append({**torrent(9), "hash": there})
    configure_qbit_backend(client=client)
    command = ["torrents", "import", str(source), "--format", "json"]
    said = json.loads(runner.invoke(app, command).stdout)
    shell = shell_on(client)

    shell.paste(str(source))
    wait(shell, 1)

    counts = ("ready", "existing", "duplicates", "invalid")
    assert [said[key] for key in counts] == [2, 1, 1, 1]
    shown = screen(shell)
    assert "2 new torrents, 32.0 KiB" in shown
    assert "1 already here, 1 duplicate, skipped" in shown
    assert "1 unreadable: old-backup.torrent" in shown
    assert _sent(client) == []

    _press(shell, "enter")

    (sent,) = _sent(client)
    assert sent["torrent_files"] == list(TWO.values())
    assert sent["is_stopped"] is True
    assert (sent["category"], sent["save_path"], sent["tags"]) == (
        None,
        None,
        None,
    )
    assert shell.stage.window is None
    assert "Added 2 torrents, stopped" in screen(shell)
    assert _journal(shell) == ["torrents_import"]


def test_the_fields_apply_to_a_folder(
    shell: Shell, client: FakeQbitClient, tmp_path: Path
) -> None:
    shell.paste(str(_folder(tmp_path)))
    _press(shell, "down", "right", "down", "space")
    _press(shell, "down", *"rare", "down", *"/data/new")
    wait(shell, 1)

    _press(shell, "enter")

    (sent,) = _sent(client)
    assert (sent["category"], sent["save_path"]) == ("films", "/data/new")
    assert (sent["tags"], sent["is_stopped"]) == (["rare"], False)


def test_one_torrent_starts_after_a_folder_was_typed(
    shell: Shell, client: FakeQbitClient, tmp_path: Path
) -> None:
    shell.paste(str(_folder(tmp_path)))
    wait(shell, 1)
    _press(shell, "down", "down")
    shell.paste(MAGNET)
    wait(shell, 1)
    _press(shell, "enter")

    (sent,) = _sent(client)
    assert sent["is_stopped"] is False


def test_a_switch_turned_by_hand_stays_as_turned(
    shell: Shell, client: FakeQbitClient, tmp_path: Path
) -> None:
    _press(shell, "+", "down", "down", "space")
    shell.paste(str(_folder(tmp_path)))
    wait(shell, 1)
    # One torrent, which the switch would start had it not been turned off.
    shell.paste(MAGNET)
    wait(shell, 1)
    _press(shell, "enter")

    (sent,) = _sent(client)
    assert sent["urls"] == [MAGNET]
    assert sent["is_stopped"] is True


def test_what_is_sent_is_what_was_read(
    shell: Shell, client: FakeQbitClient, tmp_path: Path
) -> None:
    folder = _folder(tmp_path)
    shell.paste(str(folder))
    wait(shell, 1)
    (folder / "a.torrent").write_bytes(_file("another"))
    (folder / "d.torrent").write_bytes(_file("d"))

    _press(shell, "enter")

    (sent,) = _sent(client)
    assert sent["torrent_files"] == list(TWO.values())


def test_a_read_under_way_is_said_of_one_source_too(
    client: FakeQbitClient,
) -> None:
    later = Later()
    shell = shell_on(client, run=later)
    _press(shell, "+")
    later.end()
    shell.paste(MAGNET)
    wait(shell, 60)

    assert "Reading the library…" in _noted(shell)
    later.end()
    assert "Reading" not in _noted(shell)


@pytest.mark.parametrize("given_up", ["escape", "another source", "leaving"])
def test_a_reading_given_up_stops_at_the_next_file(
    client: FakeQbitClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    given_up: str,
) -> None:
    later, leaving = Later(), []
    shell = shell_on(client, run=later, leaving=lambda: bool(leaving))
    _press(shell, "+")
    later.end()
    shell.paste(str(_folder(tmp_path)))
    wait(shell, 1)
    assert "Reading…" in _noted(shell)
    work, _ = later.started()
    asked, read, real = len(client.calls), [], Path.open

    def give_up_while_reading(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path.suffix == ".torrent":
            read.append(path.name)
            if given_up == "escape":
                _press(shell, "escape")
            elif given_up == "leaving":
                leaving.append(True)
            else:
                _press(shell, "backspace")
                shell.advance(shell.stage.now + 0.05)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", give_up_while_reading)

    assert work() is None
    assert read == ["a.torrent"]
    assert len(client.calls) == asked


@pytest.mark.parametrize("given_up", ["escape", "another instance", "leaving"])
def test_what_has_not_started_of_a_folder_is_not_sent(
    client: FakeQbitClient, tmp_path: Path, given_up: str
) -> None:
    files = {f"{n:02}.torrent": _file(str(n)) for n in range(45)}
    leaving: list[bool] = []
    shell = shell_on(client, leaving=lambda: bool(leaving))
    add = client.torrents_add

    def give_up_then_add(**kwargs: Any) -> Any:
        if given_up == "escape":
            _press(shell, "escape")
        elif given_up == "leaving":
            leaving.append(True)
        else:
            shell.stage.close()
        return add(**kwargs)

    client.torrents_add = give_up_then_add  # type: ignore[method-assign]
    shell.paste(str(_folder(tmp_path, files)))
    wait(shell, 1)

    _press(shell, "enter")

    assert [len(sent["torrent_files"]) for sent in _sent(client)] == [20]
    if given_up == "leaving":
        assert "25 not sent" in _noted(shell)
    else:
        told = "Added 20 of 45 torrents, stopped, 25 not sent"
        assert told in screen(shell, 200, 60)


def test_a_folder_given_up_before_the_first_batch_is_not_sent(
    client: FakeQbitClient, tmp_path: Path
) -> None:
    later = Later()
    shell = shell_on(client, run=later)
    _press(shell, "+")
    later.end()
    shell.paste(str(_folder(tmp_path)))
    wait(shell, 1)
    later.end()
    _press(shell, "enter")
    assert "Adding…" in _noted(shell)
    _press(shell, "escape")
    later.end()

    assert _sent(client) == []
    assert "! batch: not added" in screen(shell)


def test_a_folder_read_by_another_client_is_not_sent(tmp_path: Path) -> None:
    first, second = library_client(), library_client()
    clients = iter([first, second])
    controller = TuiController(client_factory=lambda: next(clients), host=HOST)
    controller.refresh()
    fresh = controller.mutations.collect_import_plan(str(_folder(tmp_path)))
    assert fresh is not None
    controller.reset_connection(HOST)
    controller.collect_instance_lists()

    result = controller.mutations.apply_import_plan(
        fresh, category=None, save_path=None, tags=(), stopped=True
    )

    assert result is None
    assert _sent(first) == _sent(second) == []


def test_what_did_not_enter_is_said_and_nothing_is_sent_again(
    shell: Shell, client: FakeQbitClient, tmp_path: Path
) -> None:
    client.torrents_add_answer = {
        "success_count": 1,
        "failure_count": 1,
        "pending_count": 0,
        "added_torrent_ids": [decode_torrent(TWO["a.torrent"]).info_hash],
    }
    shell.paste(str(_folder(tmp_path)))
    wait(shell, 1)
    _press(shell, "enter")

    said = _noted(shell)
    assert said.startswith("Added 1 of 2 torrents, stopped")
    assert "1 refused or unconfirmed" in said
    assert "refused by qBittorrent" in said
    assert "Try Again" in screen(shell)
    wait(shell, 3)
    assert len(_sent(client)) == 1

    _press(shell, "enter")
    wait(shell, 1)
    assert "2 new torrents" in screen(shell)
    assert len(_sent(client)) == 1


@pytest.mark.parametrize(
    "name",
    [
        # The blank-free word at the limit holds a key, cut in its middle.
        "a " * 500 + f"t.example/announce/{SECRET}" + " b" * 2_000_000,
        "b" * 4_000,
    ],
    ids=["a key at the limit", "one word"],
)
def test_a_giant_name_is_cut_before_it_is_cleaned(
    shell: Shell, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    said: list[str] = []
    shell.paste(str(_folder(tmp_path, {"a.torrent": _file(name)})))
    wait(shell, 1)
    monkeypatch.setattr(shell.stage, "tell", said.append)
    _press(shell, "enter")

    (told,) = said
    assert len(told) < 2_000
    assert "t.example" not in told and "bbbb" not in told


@pytest.mark.parametrize(
    ("files", "said"),
    [
        ({"notes.txt": b"x"}, "No .torrent file in it"),
        ({"bad.torrent": b"x"}, "No new torrent 1 unreadable: bad.torrent"),
    ],
)
def test_a_folder_with_nothing_to_add_says_so(
    shell: Shell,
    client: FakeQbitClient,
    tmp_path: Path,
    files: dict[str, bytes],
    said: str,
) -> None:
    shell.paste(str(_folder(tmp_path, files)))
    wait(shell, 1)

    assert _noted(shell) == said
    _press(shell, "enter")
    assert _sent(client) == []


def test_a_refused_archive_says_why_without_its_path(
    shell: Shell, tmp_path: Path
) -> None:
    path = tmp_path / f"passkey={SECRET}.zip"
    path.write_bytes(b"not a zip")
    shell.paste(str(path))
    wait(shell, 1)

    assert _noted(shell).startswith("Unable to open the source as a zip")
    assert SECRET[:6] not in screen(shell)


def test_hostile_names_hide_neither_the_counts_nor_the_buttons(
    shell: Shell, tmp_path: Path
) -> None:
    names = [f"passkey={SECRET}", "\x1b[2J", "漢" * 70]
    files = TWO | {f"{name}.torrent": b"no" for name in names}
    shell.paste(str(_folder(tmp_path, files)))
    wait(shell, 1)

    shown = screen(shell)
    assert "2 new torrents" in shown and "3 unreadable: " in shown
    assert "Cancel" in shown and " Add " in shown
    assert "\x1b" not in shown and SECRET[:6] not in shown


# -- the instance that receives ------------------------------------------------


def _rows(*names: str) -> list[Instance]:
    """Configured instances, the first one on screen."""
    return [
        Instance(name, "127.0.0.1:1", None, at == 0)
        for at, name in enumerate(names)
    ]


def _among(
    client: FakeQbitClient, rows: list[Instance], name: str = "seedbox"
) -> Shell:
    """A shell of the instance `name`, `rows` being those configured."""
    controller = TuiController(
        client_factory=lambda: client, host=HOST, name=name
    )
    shell = Shell(controller, instances=lambda: rows)
    read_again(shell)
    wait(shell, 6)
    return shell


def _row(shell: Shell) -> tuple[int, str] | None:
    """The line of the add window that names the instance, and the name."""
    for at, line in enumerate(screen(shell).split("\n")):
        found = re.search(r"│\s+Instance\s+(\S.*?)\s+│", line)
        if found:
            return at, found[1]
    return None


@pytest.mark.parametrize("what", ["one torrent", "a folder"])
def test_with_several_instances_the_one_that_receives_is_named(
    client: FakeQbitClient, tmp_path: Path, what: str
) -> None:
    shell = _among(client, _rows("seedbox", "nas"))
    shell.paste(MAGNET if what == "one torrent" else str(_folder(tmp_path)))
    wait(shell, 1)

    row = _row(shell)

    assert row is not None and row[1] == "seedbox"
    lines = screen(shell).split("\n")
    assert "Category" in lines[row[0] + 1]
    # It takes no cursor, from the keys nor from the pointer.
    shell.press(lines[row[0]].index("Instance"), row[0])
    _press(shell, "down", "right")
    assert "films" in screen(shell)


@pytest.mark.parametrize("names", [(), ("seedbox",)])
def test_with_one_instance_nothing_is_added_to_the_window(
    client: FakeQbitClient, names: tuple[str, ...]
) -> None:
    shell = _among(client, _rows(*names))
    shell.paste(MAGNET)
    wait(shell, 1)

    assert "Add Torrents" in screen(shell)
    assert _row(shell) is None


def test_instances_listed_after_the_window_opens_are_named(
    client: FakeQbitClient,
) -> None:
    rows: list[Instance] = []
    shell = _among(client, rows)
    shell.paste(MAGNET)
    wait(shell, 1)
    assert _row(shell) is None

    rows += _rows("seedbox", "nas")
    wait(shell, 0.1)

    row = _row(shell)
    assert row is not None and row[1] == "seedbox"


def test_a_hostile_instance_name_hides_neither_counts_nor_buttons(
    client: FakeQbitClient, tmp_path: Path
) -> None:
    name = "\x1b[2J" + "漢" * 70
    shell = _among(client, _rows(name, "nas"), name)
    shell.paste(str(_folder(tmp_path)))
    wait(shell, 1)

    shown = screen(shell)

    row = _row(shell)
    assert row is not None and row[1].startswith("\\x1b[2J漢")
    assert row[1].endswith("…")
    assert "2 new torrents" in shown
    assert "Cancel" in shown and " Add " in shown
    assert "\x1b" not in shown

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from qbit_core.features.torrent_import import (
    TorrentImportError,
    parse_add_source,
)
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.typed import typed
from qbit_ops.tui.canvas.windows.add import AddWindow, as_source
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import TuiController
from tests.canvas_library import (
    HOST,
    library_client,
    screen,
    shell_on,
    torrent,
    wait,
)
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
    small = (100, 30)
    screen(shell, *small)
    shell.paste(MAGNET)
    _press(shell, "+")
    assert shell.stage.window is None

    screen(shell)
    shell.paste(MAGNET)
    wait(shell, 1)
    screen(shell, *small)
    _press(shell, "enter", "q")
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
    fresh = controller.collect_add_plan(MAGNET, None, None)
    controller.reset_connection(HOST)
    controller.collect_instance_lists()

    outcome = controller.apply_add_plan(
        fresh, category=None, save_path=None, tags=(), stopped=False
    )

    assert outcome is None
    assert _sent(first) == _sent(second) == []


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
    _press(shell, "enter")
    assert len(asked) == 1
    assert "Reading the library" in screen(shell)

    fresh = controller.collect_add_plan(MAGNET, None, None)
    assert (
        controller.apply_add_plan(
            fresh, category=None, save_path=None, tags=(), stopped=False
        )
        is None
    )
    assert _sent(second) == []

    controller.refresh()
    _press(shell, "enter")
    assert (len(_sent(first)), len(_sent(second))) == (0, 1)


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


def test_a_failure_without_a_word_is_named(
    shell: Shell, client: FakeQbitClient
) -> None:
    def refuse(**kwargs: Any) -> Any:
        raise TimeoutError

    client.torrents_info = refuse  # type: ignore[method-assign]
    shell.paste(MAGNET)
    wait(shell, 1)

    assert "TimeoutError" in screen(shell)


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
        return next(
            n for n, line in enumerate(lines) if "Add a Torrent" in line
        )

    _press(shell, "+")
    empty = top()
    shell.paste(MAGNET)
    wait(shell, 1)

    assert top() == empty

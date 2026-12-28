"""The Trackers page of the canvas."""

from __future__ import annotations

from typing import Any

import pytest

from qbit_ops.tui.canvas.menu import Entry, Menu
from qbit_ops.tui.canvas.pages.trackers import TrackersPage
from qbit_ops.tui.canvas.shell import Shell
from tests.canvas_library import (
    library_client,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.support import FakeQbitClient

pytestmark = pytest.mark.tui

SIZES = [(120, 36), (160, 45), (260, 80)]

ALPHA = "https://alpha.example/announce"
BRAVO = "https://bravo.example/announce"
CHARLIE = "https://charlie.example/announce"

_WORKING: dict[str, Any] = {"status": 2, "msg": ""}
_FAILING: dict[str, Any] = {"status": 4, "msg": "Connection timed out"}
_REFUSED: dict[str, Any] = {"status": 4, "msg": "Unregistered torrent"}

#: Three trackers: a busy one, one that answers nothing, one that refuses a
#: torrent out of two.
_LIBRARY: tuple[tuple[str, dict[str, Any]], ...] = (
    (ALPHA, _WORKING),
    (ALPHA, _WORKING),
    (ALPHA, _WORKING),
    (BRAVO, _FAILING),
    (CHARLIE, _WORKING),
    (CHARLIE, _REFUSED),
)


def client_of(
    library: tuple[tuple[str, dict[str, Any]], ...] = _LIBRARY,
    **settings: Any,
) -> FakeQbitClient:
    torrents = [
        torrent(
            number,
            state="uploading",
            upspeed=1_000 * (number + 1),
            uploaded=1024**3,
            size=1024**3,
        )
        for number in range(len(library))
    ]
    trackers = {
        item["hash"]: [{"url": url, **answer}]
        for item, (url, answer) in zip(torrents, library, strict=True)
    }
    return library_client(
        torrents=torrents, trackers_by_hash=trackers, **settings
    )


def shell_with(client: FakeQbitClient, *, read: bool = True) -> Shell:
    shell = shell_on(client)
    shell.press_key("3")
    if read:
        read_trackers(shell)
    return shell


def read_trackers(shell: Shell) -> None:
    controller = shell.stage.controller
    controller.apply_trackers(controller.collect_trackers())
    wait(shell, 1)


@pytest.fixture
def shell() -> Shell:
    return shell_with(client_of())


def _page(shell: Shell) -> TrackersPage:
    assert isinstance(shell.page, TrackersPage)
    return shell.page


def _under_cursor(shell: Shell) -> str:
    current = _page(shell).current
    assert current is not None
    return current.name


def _row(shell: Shell, name: str, width: int = 120, height: int = 36) -> str:
    lines = screen(shell, width, height).splitlines()
    return next(line for line in lines if line.lstrip("▎ ").startswith(name))


# -- the list ----------------------------------------------------------------


def test_the_one_that_answers_nothing_comes_first(shell: Shell) -> None:
    screen(shell)

    assert _under_cursor(shell) == "bravo.example"
    assert "Not answering" in _row(shell, "bravo.example")
    assert "1 unregistered" in _row(shell, "charlie.example")
    assert "Working" in _row(shell, "alpha.example")


@pytest.mark.parametrize(("width", "height"), SIZES)
def test_the_list_holds_at_every_size(
    shell: Shell, width: int, height: int
) -> None:
    text = screen(shell, width, height)

    for name in ("alpha.example", "bravo.example", "charlie.example"):
        assert name in _row(shell, name, width, height)
    assert "Received" in text and "Ratio" in text
    for part in ("Details", "One mark per torrent", "Flow"):
        assert part in text


def test_an_arrow_sorts_by_the_next_column(shell: Shell) -> None:
    screen(shell)

    shell.press_key("right")

    assert _page(shell).order.field == "torrents"
    assert _under_cursor(shell) == "alpha.example"


def test_tab_keeps_those_that_need_someone(shell: Shell) -> None:
    screen(shell)

    shell.press_key("tab")
    shell.press_key("tab")
    text = screen(shell)

    assert "bravo.example" in text
    assert "alpha.example" not in text

    shell.press_key("escape")
    assert "alpha.example" in screen(shell)


def test_a_view_with_nothing_says_so() -> None:
    shell = shell_with(client_of(((ALPHA, _WORKING),)))

    shell.press_key("shift+tab")

    assert "All 1 trackers answer." in screen(shell)


def test_the_page_says_it_has_not_read_the_trackers() -> None:
    shell = shell_with(client_of(), read=False)

    assert "Reading the trackers" in screen(shell)


def test_a_read_that_fails_says_why_without_the_address(
    shell: Shell,
) -> None:
    empty = shell_with(client_of(), read=False)
    error = RuntimeError(
        "no route to https://alpha.example/announce/UNMISTAKABLE-KEY-7f3a9c"
    )

    empty.stage.controller.apply_read_failure("trackers", error)
    wait(empty, 1)
    text = screen(empty)

    assert "Trackers not read" in text
    assert "UNMISTAKABLE" not in text


def test_an_empty_library_has_no_tracker_to_list() -> None:
    shell = shell_with(library_client(torrents=[]))

    assert "No tracker yet" in screen(shell)
    for key in ("up", "down", "left", "right", "tab", "escape"):
        shell.press_key(key)
    assert "No tracker yet" in screen(shell)


@pytest.mark.parametrize(
    "url",
    [
        "https://alpha.example/announce/UNMISTAKABLE-0KEY0A1B2C3D4E5F6",
        "https://alpha.example/a.php?passkey=UNMISTAKABLE-0KEY0A1B2C3D4E5F6",
        "https://unmistakable-0key0a1b2c3d4e5f6.alpha.example/announce",
        "https://9f1c2d3e-77aa-4abc-8def-0123456789ab.alpha.example/announce",
        "https://user:UNMISTAKABLE-0KEY0A1B2C3D4E5F6@alpha.example/announce",
    ],
    ids=["path", "query", "subdomain", "uuid-subdomain", "userinfo"],
)
@pytest.mark.parametrize("width", [120, 160])
def test_no_key_of_an_address_is_drawn(url: str, width: int) -> None:
    refused = {"status": 4, "msg": f"Unregistered torrent {url}"}
    shell = shell_with(client_of(((url, refused),)))

    text = screen(shell, width).lower()

    assert "alpha.example" in text
    assert "0key" not in text
    assert "9f1c2d3e" not in text


def test_text_from_the_server_draws_no_control_character() -> None:
    hostile = {"status": 4, "msg": "Unregistered \x1b[2J\x07\ntorrent"}
    shell = shell_with(client_of(((ALPHA, hostile),)))

    text = screen(shell)

    assert "\x1b" not in text and "\x07" not in text


def test_a_lost_instance_keeps_what_was_read(shell: Shell) -> None:
    controller = shell.stage.controller

    controller.apply_read_failure("trackers", ConnectionError("gone"))
    wait(shell, 1)

    assert "Trackers not read" in screen(shell)


def test_the_frame_says_what_happens_to_the_tracker(shell: Shell) -> None:
    text = screen(shell)

    assert "Not answering for any of 1 torrent." in text
    assert "× Failing" in text


def test_the_frame_marks_each_kind_of_torrent(shell: Shell) -> None:
    shell.press_key("down")

    text = screen(shell)

    assert "1 of 2 torrents are no longer registered." in text
    assert "It answers “Unregistered torrent”." in text
    assert "! Unregistered" in text and "↑ Sending" in text


def test_ten_thousand_torrents_of_one_tracker_fit_its_frame() -> None:
    library = ((ALPHA, _WORKING),) * 10_000
    shell = shell_with(client_of(library, include_trackers_supported=True))

    text = screen(shell)

    assert "One mark for " in text
    assert len(text.splitlines()) == 36


def test_a_tracker_that_moves_nothing_says_so() -> None:
    client = client_of(((ALPHA, _WORKING),))
    client.torrents[0]["upspeed"] = 0
    shell = shell_with(client)

    assert "Nothing is moving" in screen(shell)


def test_needs_you_opens_the_silent_tracker() -> None:
    shell = shell_with(client_of())
    shell.press_key("1")
    wait(shell, 1)
    screen(shell)

    shell.press_key("down")
    shell.press_key("enter")
    wait(shell, 1)

    assert _under_cursor(shell) == "bravo.example"


def test_ten_thousand_torrents_stay_on_one_page() -> None:
    urls = [f"https://tracker{n}.example/announce" for n in range(40)]
    library = tuple((urls[n % 40], _WORKING) for n in range(10_000))
    shell = shell_with(client_of(library, include_trackers_supported=True))

    text = screen(shell)

    assert "tracker0.example" in text
    assert len(text.splitlines()) == 36


# -- the menu ----------------------------------------------------------------


def _menu(shell: Shell, pressed: list[str]) -> None:
    groups = (
        (
            Entry("enter", "Show", lambda: pressed.append("show")),
            Entry("n", "Announce", lambda: pressed.append("n"), off="Off"),
        ),
        (
            Entry("r", "Replace", lambda: pressed.append("r")),
            Entry("d", "Remove", lambda: pressed.append("d"), danger=True),
        ),
    )
    shell.stage.show(
        Menu(shell.stage, "alpha.example", groups, at=lambda: (50, 6))
    )
    wait(shell, 1)


def test_the_menu_says_each_entry_and_marks_danger(shell: Shell) -> None:
    _menu(shell, [])

    lines = screen(shell).splitlines()

    off = next(line for line in lines if "Announce" in line)
    assert "Off" in off
    assert any("! Remove" in line for line in lines)


def test_a_letter_acts_and_closes_the_menu(shell: Shell) -> None:
    pressed: list[str] = []
    _menu(shell, pressed)

    shell.press_key("r")

    assert pressed == ["r"]
    assert shell.stage.window is None


def test_an_entry_off_answers_neither_letter_nor_cursor(shell: Shell) -> None:
    pressed: list[str] = []
    _menu(shell, pressed)

    shell.press_key("n")
    assert pressed == [] and shell.stage.window is not None

    shell.press_key("down")
    shell.press_key("enter")
    assert pressed == ["r"]


def test_escape_leaves_the_menu_without_acting(shell: Shell) -> None:
    pressed: list[str] = []
    _menu(shell, pressed)

    shell.press_key("escape")

    assert pressed == [] and shell.stage.window is None

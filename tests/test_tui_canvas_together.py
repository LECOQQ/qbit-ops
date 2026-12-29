"""All Together: every instance seen as one, named (instance, hash)."""

from __future__ import annotations

import re
import time
from typing import Any

import pytest
from qbittorrentapi import APIConnectionError

from qbit_ops.tui.canvas.pages.torrents import TorrentsPage
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import Instance
from qbit_ops.tui.canvas.windows.instances import InstancesWindow
from qbit_ops.tui.state import TuiController
from tests.canvas_library import (
    HOST,
    library_client,
    screen,
    torrent,
    wait,
)
from tests.support import FakeQbitClient

#: A name no instance should be able to use to hide anything.
_HOSTILE = "a\x1b]0;x\x07\u202e" + "出版社" * 30


class _Together:
    """Several instances, each on its own client, all on screen."""

    def __init__(self, **clients: FakeQbitClient) -> None:
        self.clients = clients or {
            "home": library_client(),
            "attic": library_client(
                torrents=[
                    torrent(1, state="stalledUP", tags="kept"),
                    torrent(7, state="uploading", upspeed=5_000),
                ]
            ),
        }
        self.controllers = {
            name: TuiController(
                client_factory=lambda name=name: self.clients[name], host=HOST
            )
            for name in self.clients
        }
        self.read()
        self.current = ""
        self.shell = Shell(
            next(iter(self.controllers.values())),
            instances=self.rows,
            member=self.controllers.__getitem__,
        )
        wait(self.shell, 6)

    def rows(self) -> list[Instance]:
        rows = [
            Instance(name, "127.0.0.1:1", each.state, name == self.current)
            for name, each in self.controllers.items()
        ]
        everyone = Instance("", "", None, self.current == "")
        return [everyone, *rows] if len(rows) > 1 else rows

    def read(self) -> None:
        for controller in self.controllers.values():
            controller.refresh()

    def press(self, *keys: str) -> str:
        for key in keys:
            self.shell.press_key(key)
            wait(self.shell, 0.2)
        return screen(self.shell)

    @property
    def torrents(self) -> TorrentsPage:
        page = self.shell.pages[1]
        assert isinstance(page, TorrentsPage)
        return page

    def writes(self) -> dict[str, list[str]]:
        """What any client was asked to change."""
        reads = ("torrents_info", "torrents_trackers", "torrents_files")
        return {
            name: [
                call
                for call, _, _ in client.calls
                if call.startswith("torrents_") and call not in reads
            ]
            for name, client in self.clients.items()
        }


def _lose(both: _Together, name: str) -> None:
    def lost(*args: Any, **kwargs: Any) -> Any:
        raise APIConnectionError("gone")

    both.clients[name].torrents_info = lost  # type: ignore[method-assign]
    both.controllers[name].apply_refresh_failure(APIConnectionError("gone"))


def _listed(said: str) -> str:
    """The lines of the list."""
    return "\n".join(said.split("\n")[5:24])


# -- the menu and the window --------------------------------------------------


def test_the_menu_offers_all_together_first_and_counts_the_silent() -> None:
    both = _Together()

    said = both.press("o")

    assert said.index("✓  All Together") < said.index("● home")
    assert "of 2" not in said
    _lose(both, "attic")
    assert "1 of 2" in screen(both.shell)


def test_the_window_sums_what_the_instances_hold() -> None:
    both = _Together()

    said = both.press("o", "o")

    assert "2 of 2 answering" in said
    assert re.search(r"Torrents +7 ", said)
    assert re.search(r"Downloading +3 ", said)
    assert "Traffic" in said


def test_nothing_of_one_instance_is_done_on_the_row_of_all() -> None:
    both = _Together()
    both.press("o", "o")

    said = both.press("space", "e", "b", "r")

    window = both.shell.stage.window
    assert isinstance(window, InstancesWindow)
    foot = said.split("\n")[-1]
    assert "+ Add" in foot
    for key in ("space", "e Edit", "b Back Up", "r Restore"):
        assert key not in foot
    assert not any(both.writes().values())
    assert "e Edit" in both.press("down").split("\n")[-1]


def test_a_silent_instance_leaves_the_sums_and_is_said() -> None:
    both = _Together()
    _lose(both, "attic")

    said = both.press("o", "o")

    assert "1 of 2 answering" in said
    assert re.search(r"Torrents +5 ", said)


# -- torrents -----------------------------------------------------------------


def test_the_same_hash_on_two_instances_makes_two_lines() -> None:
    both = _Together()

    said = both.press("2")

    assert both.torrents.found == 7
    listed = _listed(said).split("\n")
    twice = [line for line in listed if "example-1.iso" in line]
    assert len(twice) == 2
    assert {line.split()[-1] for line in twice} == {"home", "attic"}


def test_one_of_two_twins_is_selected_alone() -> None:
    both = _Together()
    both.press("2", "s", "down", "down", "enter")  # by instance

    said = both.press("space")

    assert len(both.torrents.selected) == 1
    assert "1 selected" in said
    marked = [line for line in _listed(said).split("\n") if "●" in line]
    assert len(marked) == 1


def test_selecting_every_line_counts_each_instance() -> None:
    both = _Together(
        home=library_client(torrents=[torrent(1, size=2 * 2**30)]),
        attic=library_client(torrents=[torrent(1, size=3 * 2**30)]),
    )

    said = both.press("2", "ctrl+a")

    assert "2 selected   5.0 GiB" in said
    assert "to free" not in said


def test_the_detail_is_read_on_the_instance_of_its_line() -> None:
    both = _Together()
    both.press("2", "s", "down", "down", "enter")  # by instance, attic first

    said = both.press("enter")
    wait(both.shell, 2)

    asked = {
        name: [c for c in client.calls if c[0] == "torrents_trackers"]
        for name, client in both.clients.items()
    }
    assert asked["attic"] and not asked["home"]
    assert "Hash" in said


def test_the_line_under_the_cursor_names_its_instance() -> None:
    both = _Together()

    said = both.press("2", "s", "down", "down", "enter")

    assert "\n  on attic   kept" in said


def test_a_filter_keeps_the_torrents_of_each_instance() -> None:
    both = _Together()
    both.press("2", "/")
    for character in "tag:kept":
        both.shell.press_key(character)
    both.press("enter")

    assert both.torrents.found == 1
    assert "attic" in _listed(screen(both.shell))


def test_words_search_every_instance() -> None:
    both = _Together()
    both.press("2", "/", *"example-1", "enter")

    assert both.torrents.found == 2


@pytest.mark.parametrize("key", ["a", "u", "+"])
def test_no_change_starts_from_all_together(key: str) -> None:
    both = _Together()
    both.press("2")

    said = both.press(key)

    assert both.shell.stage.window is None
    assert "Choose one instance with o first" in said
    assert not any(both.writes().values())


def test_nothing_pasted_opens_the_add_sheet() -> None:
    both = _Together()

    both.shell.paste("magnet:?xt=urn:btih:" + "a" * 40)

    assert both.shell.stage.window is None
    assert "Choose one instance with o first" in screen(both.shell)


def test_the_footer_greys_what_needs_one_instance() -> None:
    both = _Together()
    both.press("2")

    frame = both.shell.draw(120, 36)
    last = frame.text().split("\n")[-1]

    for said in ("a Actions", "+ Add"):
        at = last.index(said)
        assert frame.rows[35][at].ink == frame.palette.faint


@pytest.mark.parametrize("key", ["3", "4", "5"])
def test_a_page_of_one_instance_reads_and_sends_nothing(key: str) -> None:
    both = _Together()
    before = {name: len(c.calls) for name, c in both.clients.items()}

    said = both.press(key, "a", "enter", "space")

    assert "shows one instance at a time." in said
    assert not any(both.writes().values())
    assert {n: len(c.calls) for n, c in both.clients.items()} == before


def test_an_instance_which_stops_answering_keeps_its_lines() -> None:
    both = _Together()
    both.press("2")
    _lose(both, "attic")

    both.read()
    wait(both.shell, 2)
    said = screen(both.shell)

    assert "! 1 of 2 answering" in said
    assert both.torrents.found == 7
    assert "stopped answering" not in said


def test_the_page_steps_back_when_no_instance_answers() -> None:
    both = _Together()
    both.press("2")
    for name in both.clients:
        _lose(both, name)

    both.read()
    wait(both.shell, 2)

    assert "No answer from qBittorrent" in screen(both.shell)


def test_a_hostile_instance_name_stays_in_its_cell() -> None:
    clients = {
        "home": library_client(torrents=[torrent(1)]),
        _HOSTILE: library_client(torrents=[torrent(2)]),
    }
    both = _Together(**clients)

    said = both.press("2", "s", "down", "down", "enter")

    assert "\x1b" not in said and "\u202e" not in said
    assert all(len(line) <= 120 for line in said.split("\n"))
    assert "example-1.iso" in said and "example-2.iso" in said


def test_one_instance_alone_keeps_its_categories() -> None:
    alone = _Together(home=library_client())
    alone.current = "home"

    said = alone.press("2")

    titles = said.split("\n")[4]
    assert "Category" in titles and "Instance" not in titles
    assert "+ Add" in said.split("\n")[-1]


def test_every_size_draws_together() -> None:
    both = _Together()
    both.press("2", "ctrl+a")

    for width, height in ((120, 36), (160, 45), (240, 70)):
        said = screen(both.shell, width, height)
        assert "Instance" in said and "7 selected" in said


def test_ten_thousand_torrents_are_read_and_drawn_in_one_pass() -> None:
    half = [torrent(n) for n in range(5_000)]
    both = _Together(
        home=library_client(torrents=half),
        attic=library_client(torrents=half),
    )
    both.press("2")
    both.read()

    started = time.perf_counter()
    both.shell.advance(both.shell.stage.now + 0.05)
    screen(both.shell)
    spent = time.perf_counter() - started

    assert both.torrents.found == 10_000
    # A pass of the list per torrent would take far longer than this, on
    # any machine; the figure itself is measured by hand.
    assert spent < 2.0

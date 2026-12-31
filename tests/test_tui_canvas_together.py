"""All Together: every instance seen as one, named (instance, hash)."""

from __future__ import annotations

import re
import socket
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from qbittorrentapi import (
    APIConnectionError,
    Forbidden403Error,
    InternalServerError500Error,
    LoginFailed,
)

from qbit_core.config import QbitConfig
from qbit_core.features.history import (
    Bucket,
    RecordedHistory,
    advance,
    library_reading,
)
from qbit_core.qbit.client import create_qbit_client
from qbit_core.shared.parsers import format_bytes
from qbit_ops.history_store import Visit
from qbit_ops.tui.canvas import together
from qbit_ops.tui.canvas.pages.torrents import TorrentsPage
from qbit_ops.tui.canvas.pages.trackers import TrackersPage
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import Instance
from qbit_ops.tui.canvas.windows.instances import InstancesWindow
from qbit_ops.tui.data import Reading
from qbit_ops.tui.state import TuiController
from tests.canvas_library import (
    HOST,
    figures,
    library_client,
    moved,
    screen,
    torrent,
    wait,
)
from tests.support import FakeQbitClient, make_torrent
from tests.test_tui_canvas_actions import _ink, _typed, _where
from tests.test_tui_canvas_history import (
    _ago,
    _arrived,
    _at,
    inside_the_undo_window,
)
from tests.test_tui_canvas_space import GIB, _figure, _held, _page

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
                client_factory=lambda name=name: self.clients[name],
                host=HOST,
                name=name,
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
        reads = (
            "torrents_info",
            "torrents_trackers",
            "torrents_files",
            "torrents_categories",
            "torrents_tags",
        )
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


def _recover(both: _Together, name: str) -> None:
    """`name` answers again, and is read once."""
    del both.clients[name].torrents_info
    both.controllers[name].refresh()
    wait(both.shell, 0.2)


def _corner_warns(both: _Together) -> bool:
    frame = both.shell.draw(120, 36)
    first = frame.text().split("\n")[0]
    dot = first.rindex("●")
    return frame.rows[0][dot].ink == frame.palette.warning


def test_nothing_to_undo_names_the_instance_it_speaks_of(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """What was restored on another instance is not in this one's journal."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    both = _Together()
    both.current = "home"

    both.press("u")

    notice = both.shell.stage.notice
    assert notice is not None
    assert notice.text == "No change to undo on home."


def test_an_instance_silent_for_longer_stays_off_when_all_fall_silent() -> None:
    """Its reading is older than the others: it does not come back."""
    both = _Together()
    both.press("2")
    everyone = both.torrents.found
    _lose(both, "attic")
    both.press("1", "2")
    without = both.torrents.found
    assert without == everyone - 2

    _lose(both, "home")
    both.press("1", "2")

    assert both.torrents.found == without


def test_the_row_counts_none_as_answering_before_a_first_reading() -> None:
    controllers = {
        name: TuiController(
            client_factory=lambda: library_client(), host=HOST, name=name
        )
        for name in ("home", "attic")
    }
    rows = [
        Instance("", "", None, True),
        *(
            Instance(name, "127.0.0.1:1", each.state, False)
            for name, each in controllers.items()
        ),
    ]
    shell = Shell(
        controllers["home"],
        instances=lambda: rows,
        member=controllers.__getitem__,
    )
    wait(shell, 0.2)

    shell.press_key("o")
    wait(shell, 0.2)

    lines = screen(shell).split("\n")
    row = [line for line in lines if "All Together" in line][-1]
    assert "0 of 2" in row


def test_the_overview_says_what_every_instance_sent_today() -> None:
    both = _Together()
    _recorded(both, "home", _sent(4, 16))
    _recorded(both, "attic", _sent(2, 8))

    said = both.press("1")

    assert re.search(r"Sent +6\.0 GiB", said)
    assert re.search(r"Received +2\.0 GiB", said)


@pytest.mark.parametrize(
    ("versions", "said_of_it"),
    [
        (("2.14.1", "2.14.1"), "no answer, 2 torrents"),
        # One of them cannot tell a refusal from no answer.
        (("2.14.1", "2.9.3"), "fails on 2 torrents"),
    ],
    ids=["both-tell", "one-cannot"],
)
def test_a_silent_tracker_counts_its_torrents_on_every_instance(
    versions: tuple[str, str], said_of_it: str
) -> None:
    gone = [
        {
            "url": "https://gone.example/announce",
            "msg": "Connection timed out",
            "status": 4,
        }
    ]
    both = _Together(
        **{
            name: library_client(
                torrents=[torrent(number)],
                trackers_by_hash={torrent(number)["hash"]: gone},
                api_version=version,
            )
            for name, number, version in zip(
                ("home", "attic"), (1, 2), versions, strict=True
            )
        }
    )
    for controller in both.controllers.values():
        controller.apply_trackers(controller.collect_trackers())

    said = both.press("1")

    assert "gone.example" in said and said_of_it in said


def test_what_the_unregistered_would_free_is_judged_on_each_instance() -> None:
    refused = [
        {
            "url": "https://gone.example/announce",
            "msg": "Unregistered torrent",
            "status": 4,
        }
    ]
    both = _Together(
        **{
            name: library_client(
                torrents=[
                    torrent(
                        1,
                        size=2 * 2**30,
                        completed=2 * 2**30,
                        content_path="/data/a",
                    )
                ],
                trackers_by_hash={torrent(1)["hash"]: refused},
            )
            for name in ("home", "attic")
        }
    )
    for controller in both.controllers.values():
        controller.apply_trackers(controller.collect_trackers())

    said = both.press("1", "1")

    assert "2 unregistered" in said and "4.0 GiB to free" in said
    assert not any(both.writes().values())


def _listed(said: str) -> str:
    """The lines of the list."""
    return "\n".join(said.split("\n")[5:24])


# -- the overview -------------------------------------------------------------


def test_the_overview_sums_every_instance() -> None:
    both = _Together()

    said = screen(both.shell)

    assert re.search(r"Seeding +4 of 7", said)
    assert re.search(r"Sent +–\n", said)
    assert re.search(r"home +931\.3 GiB free", said)
    assert re.search(r"attic +931\.3 GiB free", said)
    adds = [
        hint.off for hint in both.shell.page.hints() if hint and hint.key == "+"
    ]
    assert adds == [False]


def test_each_instance_counts_what_it_shares_with_another() -> None:
    both = _Together(home=library_client(), attic=library_client())
    for controller in both.controllers.values():
        controller.apply_peer_traffic(controller.collect_peer_traffic())
    wait(both.shell, 6)

    said = screen(both.shell)

    assert re.search(r"Seeding +4 of 10", said)
    assert "2 downloads stalled" in said
    assert re.search(r"4 countries +8 peers", said)
    assert said.count("example-1.iso") == 2
    # The second arrival is the line of the second instance.
    both.press("tab", "tab", "down", "enter")
    cursor = both.torrents._listing.current
    assert cursor == f"{1:040x}\0home"


def test_the_overview_sums_the_rates_of_each_second() -> None:
    both = _Together()
    for controller in both.controllers.values():
        controller.state.rate_history.record_transfer(
            download=1024**2, upload=2 * 1024**2
        )
    # A second which one instance has not answered yet is not drawn.
    ticks = {
        name: each.open_rate_slot() for name, each in both.controllers.items()
    }
    both.controllers["attic"].state.rate_history.settle(
        ticks["attic"], download=1024**3, upload=1024**3
    )

    said = screen(both.shell)

    assert re.search(r"↑ +4\.0 MiB/s", said)
    assert re.search(r"↓ +2\.0 MiB/s", said)


def test_the_overview_leaves_out_a_silent_instance() -> None:
    both = _Together()
    assert not _corner_warns(both)

    _lose(both, "attic")
    wait(both.shell, 0.2)
    said = screen(both.shell)

    # Only the corner says so.
    assert "answering" not in said and _corner_warns(both)
    assert re.search(r"Seeding +2 of 5", said)
    assert not re.search(r"attic +\S+ GiB free", said)


def test_the_overview_names_the_instance_which_needs_someone() -> None:
    both = _Together(
        home=library_client(),
        attic=library_client(connection_status="disconnected"),
    )

    said = screen(both.shell)

    assert "qBittorrent is offline" in said
    assert "on attic" in said


def test_no_limit_is_switched_from_all_together() -> None:
    both = _Together()

    said = both.press("space")

    assert "Choose one instance with o" in said
    for client in both.clients.values():
        assert not client.speed_limits_mode_writes


def test_statistics_sum_every_instance() -> None:
    both = _Together()

    said = both.press("i")

    assert figures(said)["Torrents"] == "7"
    ever = moved(said, "Deleted Ones Included")
    assert ever[:2] == ["5.5 TiB", "1.8 TiB"]
    # The limits, the queue and the load are of one instance.
    assert "Queueing" not in said and "Limit" not in said
    assert "answering" not in said.split("Statistics")[1]


def test_statistics_leave_out_a_silent_instance() -> None:
    both = _Together()
    _lose(both, "attic")

    said = both.press("i")

    assert "answering" not in said.split("Statistics")[1]
    assert figures(said)["Torrents"] == "5"
    assert moved(said, "Deleted Ones Included")[0] == "2.7 TiB"


def test_statistics_count_the_tags_of_every_instance() -> None:
    both = _Together(
        home=library_client(
            torrents=[torrent(1, tags="kept"), torrent(2, tags="")]
        ),
        attic=library_client(
            torrents=[
                torrent(1, tags="kept, old"),
                torrent(7, tags="old"),
                torrent(8, tags="old"),
                torrent(9, tags=""),
            ]
        ),
    )

    said = both.press("i")

    assert re.search(r"old +[━╾─]+ +3 ", said)
    assert re.search(r"kept +[━╾─]+ +2 ", said)
    assert re.search(r"No tag +[━╾─]+ +2 ", said)
    assert said.index("old ") < said.index("kept ")


@pytest.mark.parametrize("tags", ["kept", ""], ids=["tags", "no tag"])
def test_statistics_of_every_instance_tell_of_no_load(tags: str) -> None:
    clients = {
        "home": library_client(torrents=[torrent(1, tags=tags)]),
        "attic": library_client(torrents=[torrent(2, tags=tags)]),
    }
    for client in clients.values():
        client.engine_load = {"queued_tracker_announces": 7}
    both = _Together(**clients)
    both.press("i")

    said = screen(both.shell, 120, 50)

    assert "Torrents" in said and "Announces" not in said


# -- the peers of a country --------------------------------------------------


def _seeding(number: int, name: str) -> dict[str, Any]:
    fields = torrent(number, state="uploading", upspeed=1_000)
    return {**fields, "name": name}


def _peers_read() -> _Together:
    """Two instances with a torrent of the same hash, their peers read."""
    both = _Together(
        home=library_client(torrents=[_seeding(4, "on-home.iso")]),
        attic=library_client(torrents=[_seeding(4, "on-attic.iso")]),
    )
    for controller in both.controllers.values():
        controller.apply_peer_traffic(controller.collect_peer_traffic())
    wait(both.shell, 6)
    return both


def test_the_peers_of_a_country_come_from_every_instance() -> None:
    both = _peers_read()

    said = both.press("down", "enter")

    assert "2 connected" in said
    assert "on-home.iso" in said and "on-attic.iso" in said
    assert "not all instances" not in said

    both.controllers["attic"].apply_peer_failure()
    wait(both.shell, 0.2)
    said = screen(both.shell)

    assert "1 connected " in said and "not all instances" not in said
    assert "on-attic.iso" not in said

    both.controllers["home"].apply_peer_failure()
    wait(both.shell, 0.2)

    assert "Peers could not be read" in screen(both.shell)


def test_the_trackers_of_a_country_come_from_every_instance() -> None:
    both = _peers_read()
    hosts = {"home": ("a.example", "b.example"), "attic": ("b.example",)}
    for name, each in hosts.items():
        both.clients[name].trackers_by_hash[f"{4:040x}"] = [
            {"url": f"https://{host}/announce", "status": 2, "msg": ""}
            for host in each
        ]
        controller = both.controllers[name]
        controller.apply_trackers(controller.collect_trackers())

    both.press("down")
    wait(both.shell, 1)
    said = screen(both.shell, 120, 40)

    # Of one hash on both, each instance has a torrent of its own.
    assert re.search(r"b\.example +2\n", said)
    assert re.search(r"a\.example +1\n", said)
    assert "on-home.iso" in said and "on-attic.iso" in said


def test_a_lost_instance_leaves_the_peers_of_a_country() -> None:
    both = _peers_read()
    both.press("down", "enter")

    _lose(both, "attic")
    wait(both.shell, 0.2)
    said = screen(both.shell)

    assert "1 connected " in said and "not all instances" not in said
    assert "on-attic.iso" not in said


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


def test_the_window_adds_up_what_each_recorded_today() -> None:
    both = _Together()
    unread = both.press("o", "o")
    _recorded(both, "home", _sent(4, 16))
    _recorded(both, "attic", _sent(2, 8))

    said = both.press()

    assert re.search(r"Sent Today +– ", unread)
    assert re.search(r"Sent Today +6\.0 GiB", said)
    assert re.search(r"Received Today +2\.0 GiB", said)
    _lose(both, "attic")
    assert re.search(r"Sent Today +4\.0 GiB", screen(both.shell))


def test_a_day_without_a_record_is_not_a_day_of_nothing() -> None:
    both = _Together()
    yesterday = RecordedHistory(
        days={_ago(1): Bucket(sent=2**30, received=2**30)}
    )
    for name in both.clients:
        _recorded(both, name, yesterday)

    said = both.press("o", "o")

    assert re.search(r"Sent Today +– ", said)
    assert re.search(r"Received Today +– ", said)


@pytest.mark.parametrize("size", [(80, 24), (144, 44)])
def test_a_sum_of_the_day_is_short_of_an_instance_without_a_record(
    size: tuple[int, int],
) -> None:
    both = _Together()
    _recorded(both, "home", _sent(4, 16))
    _recorded(both, "attic", RecordedHistory())

    wait(both.shell, 0.2)
    # A small Overview has no room for its Library under 24 rows.
    overview = both.shell.draw(size[0], max(size[1], 35)).text()
    both.press("o", "o")
    window = both.shell.draw(*size).text()
    both.press("escape", "5")
    history = both.shell.draw(*size).text()

    assert re.search(r"Sent +≥ 4\.0 GiB", overview)
    assert re.search(r"Received +≥ 1\.0 GiB", overview)
    assert re.search(r"Sent Today +≥ 4\.0 GiB", window)
    assert re.search(r"Received Today +≥ 1\.0 GiB", window)
    # The history: the day on screen, and the year where it has room.
    if size == (80, 24):
        assert "↑ ≥ 4.0 GiB" in history
    else:
        assert "Only part of this day was read." in history
        year = r"↑ Sent ≥ 20\.0 GiB +↓ Received ≥ 2\.0 GiB"
        assert re.search(year, history)


@pytest.mark.parametrize("size", [(80, 24), (144, 44)])
def test_the_totals_of_statistics_are_short_of_an_instance_not_read(
    size: tuple[int, int],
) -> None:
    both = _Together()
    both.controllers["attic"].state.instance_stats = None

    both.press("i")
    said = both.shell.draw(*size).text()

    name = "Deleted Ones Included" if size[0] > 100 else "With Deleted Ones"
    assert moved(said, name)[:2] == ["≥ 2.7 TiB", "≥ 931.3 GiB"]


@pytest.mark.parametrize("size", [(80, 24), (144, 44)])
@pytest.mark.parametrize(
    ("keys", "name", "said"),
    [
        (("o", "o"), "Free Space", "≥ 931.3 GiB"),
        (("i",), "Deleted Ones", "≥ 2.7 TiB"),
    ],
)
def test_the_unit_of_a_sum_short_of_an_instance_steps_back(
    keys: tuple[str, ...], name: str, said: str, size: tuple[int, int]
) -> None:
    both = _partly_known() if name == "Free Space" else _Together()
    if name == "Deleted Ones":
        both.controllers["attic"].state.instance_stats = None

    both.press(*keys)
    frame = both.shell.draw(*size)
    row, line = next(
        (row, line)
        for row, line in enumerate(frame.text().splitlines())
        if re.search(f"{name}[ a-zA-Z━]+{said}", line)
    )
    at = line.index(said)
    sign, number, unit = (
        frame.rows[row][at + said.index(part)].ink
        for part in ("≥", said.split()[1], said.split()[2])
    )

    assert sign == number != unit
    assert unit == frame.palette.faint


def _partly_known() -> _Together:
    """`attic` gives neither its free space, a size nor what it wasted."""
    return _Together(
        home=library_client(
            torrents=[torrent(1, size=2**30, total_wasted=1024)]
        ),
        attic=library_client(
            free_space=-1,
            torrents=[torrent(7, size=-1)],
        ),
    )


def test_a_sum_says_it_is_short_of_an_unknown_value() -> None:
    both = _partly_known()

    said = both.press("o", "o")

    assert re.search(r"Free Space +≥ 931\.3 GiB", said)
    assert re.search(r"Size +≥ 1\.0 GiB", said)
    assert re.search(r"Wasted +≥ 1\.0 KiB", said)


def test_statistics_say_wasted_is_short_of_an_unknown_value() -> None:
    both = _partly_known()

    said = both.press("i")

    assert moved(said, "Torrents You Have")[3] == "≥ 1.0 KiB"


def test_the_totals_in_all_are_short_of_an_instance_without_them() -> None:
    both = _Together()
    both.controllers["attic"].state.instance_stats = None

    said = both.press("o", "o")

    assert re.search(r"Sent in All +≥ 2\.7 TiB", said)
    assert re.search(r"Received in All +≥ 931\.3 GiB", said)
    assert re.search(r"Free Space +≥ 931\.3 GiB", said)
    assert re.search(r"Peers +≥ ", said)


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


def test_an_instance_not_read_yet_counts_as_silent() -> None:
    both = _Together()
    both.controllers["attic"] = TuiController(
        client_factory=lambda: both.clients["attic"], host=HOST
    )

    menu = both.press("o")
    window = both.press("o")

    assert "1 of 2" in menu
    assert "1 of 2 answering" in window
    assert re.search(r"Torrents +5 ", window)
    both.press("escape", "escape")
    assert _corner_warns(both)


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


def test_a_selection_says_what_it_frees_judged_on_each_instance() -> None:
    # The same files on two instances are two copies of them.
    one = torrent(
        1, size=2 * 2**30, completed=2 * 2**30, content_path="/data/a"
    )
    both = _Together(
        home=library_client(torrents=[one]),
        attic=library_client(torrents=[dict(one)]),
    )
    both.press("2", "ctrl+a")
    wait(both.shell, 1)

    said = screen(both.shell)

    assert "2 selected   4.0 GiB to free" in said
    assert both.writes() == {"home": [], "attic": []}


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


def _instance_line(said: str) -> str:
    """The row of the sheet, under the header of the list which names the
    column too."""
    return [line for line in said.split("\n") if "Instance" in line][-1]


def _added(both: _Together) -> dict[str, int]:
    return {
        name: sum(call == "torrents_add" for call, _, _ in client.calls)
        for name, client in both.clients.items()
    }


def test_an_add_is_read_from_and_sent_to_the_instance_chosen() -> None:
    attic = library_client(torrents=[torrent(7)])
    attic.categories["films"] = {"savePath": "/films"}
    both = _Together(home=library_client(), attic=attic)
    both.press("2", "+")
    # Torrent 7 is on the second instance only.
    both.shell.paste(f"magnet:?xt=urn:btih:{7:040x}&dn=Seventh")
    said = both.press(*[""] * 4)
    assert "home" in _instance_line(said)
    assert "Already here" not in said

    said = both.press("down", "right", "", "", "")
    assert "attic" in _instance_line(said)
    assert "Already here" in said
    said = both.press("down", "right")
    assert "films" in said

    # A source neither has, chosen for the second: only it receives it.
    both.press("up", "up", *["backspace"] * 80)
    both.shell.paste(f"magnet:?xt=urn:btih:{'9' * 40}&dn=New")
    both.press("", "", "", "enter", "")

    assert _added(both) == {"home": 0, "attic": 1}


def test_an_add_offers_only_the_instances_which_answer() -> None:
    both = _Together()
    _lose(both, "home")
    both.press("2", "+", "down")

    said = both.press("right")

    assert "attic" in _instance_line(said)
    assert "home" not in _instance_line(said)


def test_a_paste_opens_the_add_sheet_which_asks_the_instance() -> None:
    both = _Together()

    both.shell.paste("magnet:?xt=urn:btih:" + "a" * 40)

    assert "home" in _instance_line(screen(both.shell))
    assert _added(both) == {"home": 0, "attic": 0}


def test_the_footer_offers_actions_and_adding_in_all_together() -> None:
    both = _Together()
    both.press("2")

    frame = both.shell.draw(120, 36)
    last = frame.text().split("\n")[-1]

    for said in ("a Actions", "+ Add"):
        at = last.index(said)
        assert frame.rows[35][at].ink != frame.palette.faint


#: Torrent 1 is on both instances.
_ONE = f"{1:040x}"


def _paused(both: _Together) -> dict[str, list[str]]:
    """The hashes each instance was asked to pause."""
    return {
        name: [
            found
            for sent in client.paused_hashes
            for found in ([sent] if isinstance(sent, str) else sent)
        ]
        for name, client in both.clients.items()
    }


def _read_through(both: _Together) -> str:
    """The window on screen long enough to be confirmed: the time to read
    counts from a second image."""
    for _ in range(4):
        screen(both.shell)
        wait(both.shell, 0.5)
    return screen(both.shell)


def _asked_to_pause(both: _Together) -> str:
    """The question, its preview read and on screen long enough."""
    both.press("a", "p")
    return _read_through(both)


def _confirmed(both: _Together) -> str:
    both.press("enter")
    wait(both.shell, 1)
    return screen(both.shell)


def _down(client: FakeQbitClient) -> None:
    def lost(*args: Any, **kwargs: Any) -> Any:
        raise APIConnectionError("gone")

    client.torrents_info = lost  # type: ignore[method-assign]


def _deleted(both: _Together) -> dict[str, list[tuple[list[str], bool]]]:
    """The hashes each instance was asked to delete, and whether with
    their files."""
    return {
        name: [(list(sent), files) for sent, files in client.deleted_hashes]
        for name, client in both.clients.items()
    }


def _asked_to_delete(both: _Together, downs: int = 1) -> str:
    """The delete question, the choice `downs` below chosen and read."""
    both.press("a", "d")
    wait(both.shell, 0.5)
    both.press(*["down"] * downs)
    return _read_through(both)


def _two_of_each(**attic: Any) -> _Together:
    """Torrent 1 on both, torrent 2 on the first only."""
    return _Together(
        home=library_client(torrents=[_held(1, 1), _held(2, 2)]),
        attic=library_client(**{"torrents": [_held(1, 4)], **attic}),
    )


def _select_ones(both: _Together) -> None:
    """The two copies of torrent 1."""
    both.press("2", "/", *"example-1", "enter", "ctrl+a")


def test_a_delete_of_one_line_reaches_its_instance_alone() -> None:
    both = _two_of_each()
    both.press("2", "s", "down", "down", "enter")  # attic first
    both.press("space")

    said = _asked_to_delete(both)
    assert "On attic" in said and "1 torrent, " in said
    assert "On home" not in said
    both.press("enter")
    wait(both.shell, 1)

    assert _deleted(both) == {"home": [], "attic": [([_ONE], False)]}


def test_what_each_instance_loses_is_inked_as_one_value() -> None:
    both = _two_of_each()
    _select_ones(both)
    _asked_to_delete(both)

    at, row = _where(both.shell, "torrent, ")
    frame = both.shell.draw(120, 36)
    unit = frame.text().split("\n")[row].index("GiB", at)
    inks = {frame.rows[row][column].ink for column in (at, unit)}
    assert inks == {both.shell.stage.palette.text}


@pytest.mark.parametrize("down", ["home", "attic"])
def test_a_delete_with_a_server_down_leaves_the_other_its_own(
    down: str,
) -> None:
    other = "attic" if down == "home" else "home"
    both = _two_of_each()
    _select_ones(both)
    said = _asked_to_delete(both)
    assert "On home" in said and "On attic" in said

    _down(both.clients[down])
    both.press("enter")
    wait(both.shell, 1)
    said = screen(both.shell)

    assert _deleted(both) == {down: [], other: [([_ONE], False)]}
    assert f"On {down}: Nothing sent:" in said
    assert f"On {other}: Deleted" in said


@pytest.mark.parametrize("size", [(80, 24), (144, 44)])
@pytest.mark.parametrize(
    ("down", "question", "loses"),
    [
        (("attic",), "Delete 2 torrents?", {"home": "2 torrents"}),
        (("home",), "Delete example-1.iso?", {"attic": "1 torrent"}),
        (("home", "attic"), "Delete 3 torrents?", {}),
    ],
    ids=["one of two", "one torrent left", "none read"],
)
def test_a_delete_counts_only_what_the_instances_read_would_lose(
    size: tuple[int, int],
    down: tuple[str, ...],
    question: str,
    loses: dict[str, str],
) -> None:
    both = _two_of_each()
    both.press("2", "ctrl+a")
    for name in down:
        _down(both.clients[name])

    _asked_to_delete(both)
    said = screen(both.shell, *size)

    assert question in said
    rows = dict(re.findall(r"On (\w+)\s{2,}(\d+ torrents?)", said))
    assert rows == loses


def test_the_files_of_each_instance_add_up_and_go_from_each() -> None:
    both = _two_of_each()
    _select_ones(both)

    said = _asked_to_delete(both, 2)
    (frees,) = [line for line in said.split("\n") if "Frees " in line]
    assert format_bytes(5 * GIB) in frees
    both.press("enter")
    wait(both.shell, 1)

    assert _deleted(both) == {
        "home": [([_ONE], True)],
        "attic": [([_ONE], True)],
    }
    assert format_bytes(5 * GIB) in screen(both.shell)


def test_shared_files_are_judged_within_each_instance() -> None:
    both = _Together(
        home=library_client(
            torrents=[_held(1, 1), _held(2, 2, content_path="/data/x")]
        ),
        attic=library_client(
            torrents=[
                _held(1, 4),
                _held(2, 4, content_path="/data/example-1.iso"),
            ]
        ),
    )
    _select_ones(both)

    # Delete Shared Files Too: nothing is shared on the first instance.
    said = _asked_to_delete(both, 3)
    assert "Delete Shared Files Too" in said
    both.press("enter")
    wait(both.shell, 1)

    assert _deleted(both) == {
        "home": [([_ONE], True)],
        "attic": [([_ONE], True)],
    }


def test_a_delete_from_the_map_takes_only_its_lines() -> None:
    both = _two_disks()
    _mapped(both)
    for instance, number in (("home", 2), ("attic", 1)):
        _point(both, instance, number)
        both.press("space")

    said = _asked_to_delete(both)
    assert "2 torrents" in said
    both.press("enter")
    wait(both.shell, 1)

    assert _deleted(both) == {
        "home": [([f"{2:040x}"], False)],
        "attic": [([_ONE], False)],
    }


def test_an_action_on_one_line_reaches_its_instance_alone() -> None:
    both = _Together()
    # Tagged on the second instance only.
    both.press("2", "/", *"tag:kept", "enter")
    assert both.torrents.found == 1

    said = _asked_to_pause(both)
    assert "On attic: Pause 1 of 1" in said and "On home" not in said
    _confirmed(both)

    assert _paused(both) == {"home": [], "attic": [_ONE]}


@pytest.mark.parametrize("down", ["home", "attic"])
def test_a_server_down_leaves_the_other_its_own_share(down: str) -> None:
    other = "attic" if down == "home" else "home"
    both = _Together()
    both.press("2", "/", *"example-1", "enter", "ctrl+a")
    said = _asked_to_pause(both)
    assert "On home: Pause 1 of 1" in said
    assert "On attic: Pause 1 of 1" in said

    _down(both.clients[down])
    said = _confirmed(both)

    assert _paused(both) == {down: [], other: [_ONE]}
    assert f"On {down}: Nothing sent:" in said
    assert f"On {other}: Paused" in said


def _emptied(both: _Together) -> None:
    both.clients["attic"].torrents = []


def _reconnected(both: _Together) -> None:
    attic = both.controllers["attic"]
    for name in ("apply_action_plans", "apply_delete_plan"):
        setattr(attic, name, lambda *args: None)


@pytest.mark.parametrize(
    ("spoil", "why"),
    [
        (_emptied, "The library changed: nothing was"),
        (_reconnected, "Nothing was sent: the connection"),
    ],
    ids=["library", "connection"],
)
@pytest.mark.parametrize(
    ("ask", "did"),
    [(_asked_to_pause, "Paused"), (_asked_to_delete, "Deleted")],
    ids=["pause", "delete"],
)
def test_an_instance_sent_nothing_says_why(
    ask: Callable[[_Together], str],
    did: str,
    spoil: Callable[[_Together], None],
    why: str,
) -> None:
    both = _two_of_each()
    _select_ones(both)
    ask(both)

    spoil(both)
    said = _confirmed(both)

    assert f"On attic: {why}" in said
    assert f"On home: {did}" in said


def _refuse(*args: Any, **kwargs: Any) -> None:
    raise RuntimeError("Forbidden")


def _colour(both: _Together, said: str) -> object:
    """How the line starting with `said` is inked."""
    return _ink(both.shell, said)[0]


@pytest.mark.parametrize("size", [(80, 24), (144, 44)])
def test_a_pause_sent_in_part_says_who_receives_before_what_went(
    size: tuple[int, int],
) -> None:
    both = _Together(
        **{
            f"box-{number}": library_client(
                torrents=[torrent(1, state="stalledUP")]
            )
            for number in range(10)
        }
    )
    for client in both.clients.values():
        pause = client.torrents_pause

        def pause_and_stop(hashes: str | list[str], pause=pause) -> None:
            pause(hashes)
            _stopped_by_now(both)

        client.torrents_pause = pause_and_stop  # type: ignore[method-assign]
    both.clients["box-3"].torrents_pause = _refuse  # type: ignore[method-assign]
    both.press("2", "/", *"example-1", "enter", "ctrl+a")
    _asked_to_pause(both)
    _confirmed(both)
    _read_through(both)

    said = both.shell.draw(*size).text()

    receives = said.index("On box-3: Pause 1 of 1")
    assert said.index("On box-3: Failed") < receives < said.index(": Paused")
    assert said.count(": Paused") == 9
    nothing = said.find(": Nothing to pause.")
    assert nothing < 0 or said.rindex(": Paused") < nothing
    # Those with nothing to receive are the first a short window counts.
    assert (said.count(": Nothing to pause.") == 9) == (size[1] >= 34)


def test_a_pause_one_instance_refuses_is_not_sent_again_to_the_other() -> None:
    both = _Together()
    tried: list[object] = []

    def refuse(hashes: object) -> None:
        tried.append(hashes)
        _refuse()

    attic = both.clients["attic"]
    pause = attic.torrents_pause

    def pause_and_stop(hashes: str | list[str]) -> None:
        pause(hashes)
        _stopped_by_now(both)

    both.clients["home"].torrents_pause = refuse  # type: ignore[method-assign]
    attic.torrents_pause = pause_and_stop  # type: ignore[method-assign]
    both.press("2", "/", *"example-1", "enter", "ctrl+a")
    _asked_to_pause(both)
    _confirmed(both)

    said = _read_through(both)
    palette = both.shell.stage.palette
    assert _colour(both, "On home: Failed") == palette.error
    assert _colour(both, "On attic: Paused") == palette.soft
    assert said.count("Failed") == 1
    assert "enter Pause" in said
    _confirmed(both)

    assert len(tried) == 2
    assert _paused(both)["attic"] == [_ONE]


def test_a_delete_one_instance_refuses_inks_that_one_alone() -> None:
    both = _two_of_each()
    both.clients["home"].torrents_delete_error = RuntimeError("Forbidden")
    _select_ones(both)
    _asked_to_delete(both)
    both.press("enter")
    wait(both.shell, 1)

    palette = both.shell.stage.palette
    assert _colour(both, "On home: Failed") == palette.error
    assert _colour(both, "On attic: Deleted") == palette.soft
    assert screen(both.shell).count("Failed") == 1


def test_a_removal_one_instance_refuses_inks_that_one_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _tracked(monkeypatch, tmp_path)
    home = both.clients["home"]
    home.torrents_remove_trackers = _refuse  # type: ignore[method-assign]
    both.press("3")
    page = both.shell.pages[2]
    assert isinstance(page, TrackersPage)
    page.open_on("alpha.example")
    both.press("a", "d")
    _read_through(both)
    both.press("down")
    _read_through(both)
    _confirmed(both)

    palette = both.shell.stage.palette
    assert _colour(both, "On home: ") == palette.error
    assert _colour(both, "On attic: Removed") == palette.soft


def test_an_undo_one_instance_refuses_warns_of_that_one_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _journalled(monkeypatch, tmp_path)
    _pause(both, "example-1")
    home = both.clients["home"]
    home.torrents_resume = _refuse  # type: ignore[method-assign]
    home.torrents_start = _refuse  # type: ignore[method-assign]
    _asked_to_undo(both)
    _confirmed(both)

    palette = both.shell.stage.palette
    assert _colour(both, "On home: ") == palette.warning
    assert _colour(both, "On attic: Undone") == palette.soft


def test_a_hostile_name_leaves_the_confirmation_whole() -> None:
    both = _Together(**{"home": library_client(), _HOSTILE: library_client()})
    both.press("2", "/", *"example-1", "enter", "ctrl+a")

    said = _asked_to_pause(both)

    assert "\x1b" not in said and "\u202e" not in said
    assert "Cancel" in said and "enter Pause" in said
    _confirmed(both)
    assert _paused(both) == {"home": [_ONE], _HOSTILE: [_ONE]}


def test_an_instance_silent_under_a_confirmation_is_said() -> None:
    both = _Together()
    both.press("2", "/", *"example-1", "enter", "ctrl+a")
    _asked_to_pause(both)

    _lose(both, "attic")
    wait(both.shell, 1)
    said = _confirmed(both)

    assert _paused(both)["attic"] == []
    assert "On attic:" in said


def test_tags_of_either_instance_go_to_each_with_its_own_torrents() -> None:
    both = _Together(
        home=library_client(torrents=[torrent(1), torrent(2)]),
        attic=library_client(torrents=[torrent(1)], tags=["kept"]),
    )
    both.press("2", "/", *"example-1", "enter", "ctrl+a", "a", "t")
    wait(both.shell, 0.5)
    both.press("space")
    said = _read_through(both)
    assert "On home:" in said and "On attic:" in said
    assert "on home and attic" in said

    both.press("enter")
    wait(both.shell, 1)

    added = {
        name: [
            kwargs
            for call, _, kwargs in client.calls
            if call == "torrents_add_tags"
        ]
        for name, client in both.clients.items()
    }
    (home,), (attic,) = added["home"], added["attic"]
    assert home == attic and "kept" in str(home["tags"])
    assert _ONE in str(home["torrent_hashes"])
    assert f"{2:040x}" not in str(home["torrent_hashes"])


def test_a_new_category_is_created_only_where_it_is_missing() -> None:
    both = _Together(
        home=library_client(torrents=[torrent(1)], categories={"books": {}}),
        attic=library_client(torrents=[torrent(1)]),
    )
    both.press("2", "/", *"example-1", "enter", "ctrl+a", "a", "c")
    wait(both.shell, 0.5)

    _typed(both.shell, "books")
    said = _read_through(both)

    assert "Creates the category books on attic." in said
    both.press("enter")
    wait(both.shell, 1)
    made = {
        name: client.created_categories for name, client in both.clients.items()
    }
    assert made == {"home": [], "attic": ["books"]}
    set_on = {
        name: [
            kwargs["category"]
            for call, _, kwargs in client.calls
            if call == "torrents_set_category"
        ]
        for name, client in both.clients.items()
    }
    assert set_on == {"home": ["books"], "attic": ["books"]}


def test_an_action_from_the_map_reaches_its_instance_alone() -> None:
    both = _two_disks()
    _mapped(both)
    _point(both, "attic", 1)
    both.press("space")

    _asked_to_pause(both)
    _confirmed(both)

    assert _paused(both) == {"home": [], "attic": [_ONE]}


def test_each_instance_receives_only_its_own_lines() -> None:
    both = _two_disks()
    _mapped(both)
    # The second torrent of one, and the other's copy of the first.
    for instance, number in (("home", 2), ("attic", 1)):
        _point(both, instance, number)
        both.press("space")

    _asked_to_pause(both)
    _confirmed(both)

    assert _paused(both) == {"home": [f"{2:040x}"], "attic": [_ONE]}


def _journalled(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    **clients: FakeQbitClient,
) -> _Together:
    """Two instances at their own addresses, and a journal of their own."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    both = _Together(**clients)
    for port, client in enumerate(both.clients.values(), 1):
        client.host = f"http://127.0.0.1:{port}"  # type: ignore[attr-defined]
    return both


def _stopped_by_now(both: _Together) -> None:
    """Each fake says what it was asked to pause is stopped."""
    for name, client in both.clients.items():
        for each in client.torrents:
            if each["hash"] in _paused(both)[name]:
                each["state"] = "stoppedUP"


def _resumed(both: _Together) -> dict[str, list[str]]:
    """The hashes each instance was asked to start again."""
    return {
        name: [
            found
            for sent in (*client.resumed_hashes, *client.started_hashes)
            for found in ([sent] if isinstance(sent, str) else sent)
        ]
        for name, client in both.clients.items()
    }


def _pause(both: _Together, search: str) -> str:
    """The lines `search` finds, paused."""
    both.press("2", "/", *search, "enter", "ctrl+a")
    _asked_to_pause(both)
    said = _confirmed(both)
    _stopped_by_now(both)
    both.press("escape", "escape")
    return said


def _asked_to_undo(both: _Together, key: str = "u") -> str:
    both.press(key)
    return _read_through(both)


def _given_a_tag(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, names: tuple[str, ...]
) -> _Together:
    """The torrent of each instance given the tag "new", in one change."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    both = _Together(
        **{
            name: library_client(
                torrents=[torrent(1, tags="old")], tags=["new", "old"]
            )
            for name in names
        }
    )
    for port, (name, client) in enumerate(both.clients.items(), 1):
        client.host = f"http://127.0.0.1:{port}"  # type: ignore[attr-defined]
        _tagging(client, name, [])
    both.press("2", "ctrl+a", "a", "t")
    wait(both.shell, 0.5)
    both.press("space")
    _read_through(both)
    _confirmed(both)
    both.press("escape")
    return both


def _answer_lost(client: FakeQbitClient) -> Callable[[], None]:
    """A removal of tags is carried out, its answer lost. Returns what
    brings the answers back."""
    carried_out = client.torrents_remove_tags

    def lost(*args: Any, **kwargs: Any) -> None:
        carried_out(*args, **kwargs)
        raise APIConnectionError("gone")

    client.torrents_remove_tags = lost  # type: ignore[method-assign]
    return lambda: setattr(client, "torrents_remove_tags", carried_out)


_ONE_OR_TWO = pytest.mark.parametrize(
    "names", [("home",), ("home", "attic")], ids=["one", "two"]
)


@_ONE_OR_TWO
def test_an_undo_never_answered_is_not_offered_for_ever(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, names: tuple[str, ...]
) -> None:
    both = _given_a_tag(monkeypatch, tmp_path, names)
    answers = [_answer_lost(client) for client in both.clients.values()]
    _asked_to_undo(both)
    _confirmed(both)
    both.press("escape")
    for answer in answers:
        answer()
    both.read()

    assert "Nothing to put back." in _asked_to_undo(both)
    both.press("escape")

    assert "No change to undo" in _asked_to_undo(both)


@_ONE_OR_TWO
def test_a_change_not_read_back_stays_to_be_undone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, names: tuple[str, ...]
) -> None:
    both = _given_a_tag(monkeypatch, tmp_path, names)
    for client in both.clients.values():
        _down(client)
    _asked_to_undo(both)
    both.press("escape")
    for client in both.clients.values():
        del client.torrents_info
    both.read()

    said = _asked_to_undo(both)

    assert "Nothing to put back." not in said
    _confirmed(both)
    assert _tags_held(both) == dict.fromkeys(names, "old")


def _releases(length: int) -> FakeQbitClient:
    """Five seeds whose names are `length` characters long."""
    return library_client(
        torrents=[
            make_torrent(
                hash=f"{number:040x}",
                name=f"release-{number}-".ljust(length, "x"),
                state="uploading",
            )
            for number in range(1, 6)
        ]
    )


@pytest.mark.parametrize("size", [(80, 24), (144, 44)])
@pytest.mark.parametrize("length", [40, 90])
def test_the_names_of_an_undo_end_on_the_whole_count_of_the_rest(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    size: tuple[int, int],
    length: int,
) -> None:
    both = _journalled(
        monkeypatch,
        tmp_path,
        home=_releases(length),
        attic=_releases(length),
    )
    _pause(both, "release")
    _asked_to_undo(both)

    inside = inside_the_undo_window(screen(both.shell, *size))

    names = [
        line.rstrip() for line in inside if line.lstrip().startswith("release")
    ]
    assert len(names) == 2
    assert all(line.endswith(" and 4 more") for line in names)
    # A name is cut only when not one of them fits.
    assert all(("…" in line) == (length == 90) for line in names)


@pytest.mark.parametrize("size", [(80, 24), (144, 44)])
def test_the_heading_of_an_undo_counts_the_instances_which_do_not_fit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, size: tuple[int, int]
) -> None:
    places = ("attic", "cellar", "office")
    both = _journalled(
        monkeypatch,
        tmp_path,
        **{
            f"{place}-seedbox-of-the-whole-family": library_client(
                torrents=[torrent(1, state="uploading")]
            )
            for place in places
        },
    )
    _pause(both, "example-1")
    said = _asked_to_undo(both)
    assert "Undo" in said

    heading = inside_the_undo_window(screen(both.shell, *size))[2].strip()

    assert heading.startswith("On ") and heading.endswith(" and 2 more")
    assert "seedbox-of-the-whole" in heading


def test_u_puts_back_what_one_confirmation_sent_to_each_instance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _journalled(monkeypatch, tmp_path)
    assert "Undo Pause" in _pause(both, "example-1")

    said = _asked_to_undo(both)
    assert "On home: Paused" in said and "On attic: Paused" in said
    said = _confirmed(both)

    assert _resumed(both) == {"home": [_ONE], "attic": [_ONE]}
    assert "Undone on home and attic" in said


def test_u_after_a_change_on_one_instance_reaches_it_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _journalled(monkeypatch, tmp_path)
    _pause(both, "example-4")  # on the first instance only
    _pause(both, "tag:kept")  # on the second only

    said = _asked_to_undo(both)
    assert "On attic: Paused" in said and "On home" not in said
    _confirmed(both)

    assert _resumed(both) == {"home": [], "attic": [_ONE]}


@pytest.mark.parametrize("down", ["home", "attic"])
@pytest.mark.parametrize("when", ["before", "under"])
def test_an_undo_with_a_server_down_leaves_the_other_its_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, down: str, when: str
) -> None:
    other = "attic" if down == "home" else "home"
    both = _journalled(monkeypatch, tmp_path)
    _pause(both, "example-1")
    if when == "before":
        _down(both.clients[down])
    said = _asked_to_undo(both)
    assert f"On {other}: Paused" in said
    if when == "under":
        _down(both.clients[down])

    said = _confirmed(both)

    assert _resumed(both) == {down: [], other: [_ONE]}
    assert f"On {down}: " in said and f"On {other}: Undone" in said


def test_the_history_puts_back_the_whole_change_from_all_together(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _journalled(monkeypatch, tmp_path)
    _pause(both, "example-1")
    for name, controller in both.controllers.items():
        _recorded(both, name, _sent(1))
        controller.apply_changes(controller.collect_changes())
    assert "u Undo" in both.press("5")

    said = _asked_to_undo(both)
    assert "On home: Paused" in said and "On attic: Paused" in said
    _confirmed(both)

    assert _resumed(both) == {"home": [_ONE], "attic": [_ONE]}


def test_a_silent_instance_takes_its_lines_and_its_selection() -> None:
    both = _Together()
    both.press("2", "ctrl+a")

    _lose(both, "attic")
    wait(both.shell, 0.2)
    said = screen(both.shell)

    assert both.torrents.found == 5
    assert not any("attic" in line for line in _listed(said).split("\n"))
    assert "5 selected" in said and len(both.torrents.aimed()) == 5
    assert "answering" not in said and "now gone" not in said

    _recover(both, "attic")

    # Its lines are back, none of them selected.
    assert both.torrents.found == 7 and len(both.torrents.selected) == 5
    assert not _corner_warns(both)


def test_the_detail_of_a_silent_instance_closes() -> None:
    both = _Together()
    both.press("2", "s", "down", "down", "enter", "enter")  # attic first
    assert both.torrents.opened

    _lose(both, "attic")
    wait(both.shell, 0.2)

    assert not both.torrents.opened


def test_a_silent_instance_loses_its_selection_in_the_space() -> None:
    both = _two_disks()
    _mapped(both)
    home, attic = both.controllers["home"], both.controllers["attic"]
    both.press("space")
    _point(both, "attic", 1)
    both.press("space")
    assert home.state.selected_hashes and attic.state.selected_hashes

    # Even with another page on screen meanwhile.
    both.press("1")
    _lose(both, "attic")
    wait(both.shell, 0.2)

    assert home.state.selected_hashes and not attic.state.selected_hashes


def test_the_history_leaves_out_a_silent_instance() -> None:
    both = _Together()
    for name, hour, number, gib in (("home", 11, 1, 4), ("attic", 12, 2, 2)):
        history = _sent(gib)
        history.events = [_arrived(number, f"example-{number}.iso", hour)]
        _recorded(both, name, history)
    both.press("5")

    _lose(both, "attic")
    both.press()
    said = screen(both.shell)

    assert re.search(r"Sent +4\.0 GiB", said)
    assert list(_fact_lines(said)) == ["example-1.iso"]


def test_the_page_steps_back_when_no_instance_answers() -> None:
    both = _Together()
    both.press("2")
    for name in both.clients:
        _lose(both, name)

    both.read()
    wait(both.shell, 2)

    # As one instance alone: what was last read, under the warning.
    assert "No answer from qBittorrent" in screen(both.shell)
    assert both.torrents.found == 7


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


def test_one_instance_alone_is_shown_without_all_together() -> None:
    alone = _Together(home=library_client())
    alone.current = "home"

    steps = [(), ("o",), ("o",), ("escape",), ("i",), ("escape",), ("4",)]
    for keys in [*steps, ("5",), ("2",)]:
        said = alone.press(*keys)

        assert "All Together" not in said
        assert "answering" not in said and "one instance" not in said
        assert "all instances" not in said.lower()
    alone.press("1")
    adds = [
        hint.off
        for hint in alone.shell.page.hints()
        if hint and hint.key == "+"
    ]
    assert adds == [False]


def _recorded(
    both: _Together, name: str, history: RecordedHistory, *changes: Any
) -> None:
    """What `name` has in its history file and its journal."""
    state = both.controllers[name].state
    state.history = Reading(history)
    state.changes = Reading(changes)
    state.history_recording = True


def _sent(*gib: int) -> RecordedHistory:
    """A history with so many GiB sent today, yesterday and so on."""
    return RecordedHistory(
        days={
            _ago(ago): Bucket(sent=size * 2**30, received=2**30)
            for ago, size in enumerate(gib)
        }
    )


def _fact_lines(said: str) -> dict[str, str]:
    """The line of each arrival, by the name of its torrent."""
    return {
        found.group(): line
        for line in said.split("\n")
        if (found := re.search(r"example-\d\.iso", line))
    }


def test_the_history_adds_the_days_of_every_instance() -> None:
    both = _Together()
    _recorded(both, "home", _sent(4))
    _recorded(both, "attic", _sent(2))

    said = both.press("5")

    assert re.search(r"Sent +6\.0 GiB", said)
    assert re.search(r"Received +2\.0 GiB", said)
    assert "Days Known 1 of 365" in said
    assert "Not all instances" not in said


def test_each_fact_names_its_instance_and_is_new_by_its_own_visit() -> None:
    both = _Together()
    for name, hour, number in (("home", 11, 1), ("attic", 12, 2)):
        history = _sent(1)
        history.events = [_arrived(number, f"example-{number}.iso", hour)]
        _recorded(both, name, history)
    # Only the arrival of home was seen at the last visit.
    both.controllers["home"].state.history_seen = Visit(_at(0), _at(0), 0)
    both.controllers["attic"].state.history_seen = Visit(0, 0, 0)

    lines = _fact_lines(both.press("5"))

    assert re.search(r"example-1\.iso  home(?! +new)", lines["example-1.iso"])
    assert re.search(r"example-2\.iso  attic +new", lines["example-2.iso"])


def test_an_arrival_keeps_up_with_its_torrent_on_its_own_instance() -> None:
    there = torrent(1, added_on=_at(1), ratio=1.0)
    both = _Together(
        home=library_client(torrents=[torrent(1, ratio=9.0)]),
        attic=library_client(torrents=[there]),
    )
    history = _sent(1)
    history.events = [_arrived(1, "example-1.iso")]
    _recorded(both, "home", _sent(1))
    _recorded(both, "attic", history)
    before = both.press("5", "down")

    there.update(ratio=2.5)
    both.read()
    after = both.press()

    assert re.search(r" 1\.00 +none", before)
    assert re.search(r" 2\.50 +none", after)


def test_leaving_the_history_marks_it_read_on_each_instance() -> None:
    both = _Together()
    for name in both.clients:
        _recorded(both, name, _sent(1))

    both.press("5", "1")

    assert all(
        each.state.history_seen is not None
        for each in both.controllers.values()
    )


def test_a_day_one_instance_has_no_record_of_is_not_a_zero_day() -> None:
    both = _Together()
    _recorded(both, "home", _sent(4, 0))
    _recorded(both, "attic", RecordedHistory())

    said = both.press("5")

    # Today is what home says.
    assert re.search(r"Sent +4\.0 GiB", said)
    assert "Not all instances" not in said
    # Yesterday, home sent nothing and attic is unknown: so is the day.
    yesterday = both.press("left")
    assert "Unknown: qbit-ops was not recording." in yesterday
    assert "Days Known 1 of 365" in yesterday


@pytest.mark.parametrize(
    ("home", "silent", "best"),
    [
        # Yesterday, the best day, has no record of attic.
        ((4, 16), False, "≥ 16.0 GiB"),
        # Today, the best day, has both: the gap of another day is not its.
        ((16, 4), False, "18.0 GiB"),
        # A silent instance is left out of everything, and is not said here.
        ((4, 16), True, "16.0 GiB"),
    ],
)
def test_the_best_day_is_short_of_an_instance_without_a_record_of_it(
    home: tuple[int, int], silent: bool, best: str
) -> None:
    both = _Together()
    _recorded(both, "home", _sent(*home))
    _recorded(both, "attic", _sent(2))
    both.press("5")

    if silent:
        _lose(both, "attic")
    said = both.press()

    assert re.search(rf"Best Day {re.escape(best)},", said)


def test_an_instance_whose_history_cannot_be_read_is_named() -> None:
    both = _Together()
    _recorded(both, "home", _sent(4))
    both.controllers["attic"].state.history = Reading[RecordedHistory]().failed(
        "no access"
    )

    said = both.press("5")

    assert "The history of attic can't be read: no access" in said


def test_an_arrival_opens_its_torrent_on_its_own_instance() -> None:
    both = _Together(
        home=library_client(torrents=[torrent(1, added_on=_at(3))]),
        attic=library_client(torrents=[torrent(1, added_on=_at(0))]),
    )
    both.read()
    history = _sent(1)
    history.events = [_arrived(0, "example-1.iso")]
    _recorded(both, "home", _sent(1))
    _recorded(both, "attic", history)

    both.press("5", "enter")

    assert both.torrents._listing.current == f"{1:040x}\0attic"


# -- space --------------------------------------------------------------------


def _two_disks(**attic: Any) -> _Together:
    """The same save path and category on both, and a hash they share."""
    home = [
        _held(1, 600, category="films"),
        _held(2, 100, category="books"),
    ]
    other = [_held(1, 300, category="films")]
    return _Together(
        home=library_client(torrents=home),
        attic=library_client(**{"torrents": other, **attic}),
    )


def _mapped(both: _Together, *read: str) -> str:
    """The Space page, once the space of each instance of `read`, all of
    them unless said, and the free space of its disks are read."""
    for name in read or both.controllers:
        controller = both.controllers[name]
        controller.apply_space(controller.collect_space())
        controller.apply_free_space(controller.collect_free_space())
    return both.press("4")


def _labels(both: _Together) -> list[str]:
    return [folder.label for folder in _page(both.shell)._folders]


def _point(both: _Together, instance: str, number: int) -> None:
    """The cursor on one torrent of the map, as the mouse puts it."""
    screen(both.shell)
    name = together.key(instance, f"{number:040x}")
    page = _page(both.shell)
    (block,) = [b for b in page._plan.blocks if name in b.hashes]
    page._pointer(block)()


def _addition(both: _Together) -> tuple[str, str, str]:
    """Free now, what deleting frees and what would then be free, once each
    targeted instance has answered."""
    screen(both.shell)
    wait(both.shell, 0.2)
    titles = ("Free now", "Deleting frees", "Free after")
    now, frees, after = (_figure(both.shell, title) for title in titles)
    return now, frees, after


def test_the_space_mixes_the_folders_of_a_name() -> None:
    both = _two_disks()

    said = _mapped(both)

    assert _labels(both) == ["films", "books"]
    assert "1000.0 GiB" in said.split("\n")[3]
    page = _page(both.shell)
    assert page._folders[0].size == 900 * GIB
    assert sorted(block.size or 0 for block in page._plan.blocks) == [
        100 * GIB,
        300 * GIB,
        600 * GIB,
    ]


def test_a_folder_shared_between_instances_keeps_the_move_hint() -> None:
    both = _two_disks()

    _mapped(both)

    assert _labels(both)[0] == "films"
    assert "↑↓←→ Move" in screen(both.shell)


def test_the_space_sizes_a_delete_on_the_instance_of_its_torrent() -> None:
    # The same hash, name and save path on the other: no file of it there.
    both = _two_disks(free_space=200 * GIB)
    _mapped(both)

    assert "disks" in screen(both.shell)
    assert _addition(both) == ("931.3 GiB", "+ 600.0 GiB", "1.5 TiB")

    _point(both, "attic", 1)

    assert _addition(both) == ("200.0 GiB", "+ 300.0 GiB", "500.0 GiB")


def test_a_selection_over_two_instances_adds_up_each_disk() -> None:
    both = _two_disks(free_space=200 * GIB)
    _mapped(both)

    both.press("space")
    _point(both, "attic", 1)
    both.press("space")

    assert _addition(both) == ("1.1 TiB", "+ 900.0 GiB", "2.0 TiB")

    _lose(both, "attic")

    assert _addition(both) == ("931.3 GiB", "+ 600.0 GiB", "1.5 TiB")


def test_a_delete_is_sized_again_once_the_space_is_read_again() -> None:
    both = _two_disks()
    _mapped(both)
    assert _addition(both)[1] == "+ 600.0 GiB"
    home = both.controllers["home"]

    both.clients["home"].torrents[0].update(size=700 * GIB, completed=700 * GIB)
    home.refresh()
    home.apply_space(home.collect_space())

    assert _addition(both)[1] == "+ 700.0 GiB"


def test_an_instance_which_cannot_be_sized_frees_an_unknown_figure() -> None:
    both = _two_disks()

    def cut(*args: Any, **kwargs: Any) -> Any:
        raise APIConnectionError("gone")

    both.controllers["attic"].collect_freed = cut  # type: ignore[method-assign]
    _mapped(both)
    _point(both, "attic", 1)

    assert _addition(both)[1:] == ("unknown", "unknown")


def test_a_disk_of_unknown_free_space_is_not_counted_as_full() -> None:
    both = _two_disks(free_space=-1)
    _mapped(both)

    assert _addition(both)[0] == "931.3 GiB"
    both.press("space")
    _point(both, "attic", 1)
    both.press("space")
    assert _addition(both)[::2] == ("≥ 931.3 GiB", "≥ 1.8 TiB")

    both.press("escape")
    _point(both, "attic", 1)

    assert _addition(both)[::2] == ("unknown", "unknown")


def test_a_selection_in_space_stays_with_its_instance() -> None:
    both = _two_disks()
    _mapped(both)
    home, attic = both.controllers["home"], both.controllers["attic"]
    shared = {f"{1:040x}"}

    both.press("space")
    assert (home.state.selected_hashes, attic.state.selected_hashes) == (
        shared,
        set(),
    )
    _point(both, "attic", 1)
    said = both.press("space")
    assert attic.state.selected_hashes == shared
    assert "2 torrents selected" in said

    said = both.press("a")
    assert "Copy 2 Hashes" in said
    assert not any(both.writes().values())

    both.press("escape", "escape")
    assert not home.state.selected_hashes and not attic.state.selected_hashes


def test_a_dead_tracker_on_one_instance_marks_only_its_torrent() -> None:
    both = _two_disks()
    both.clients["attic"].trackers_by_hash[f"{1:040x}"] = [
        {"url": "https://dead.example/announce", "status": 4, "msg": ""}
    ]
    for controller in both.controllers.values():
        controller.apply_trackers(controller.collect_trackers())

    home = _mapped(both)
    _point(both, "attic", 1)
    attic = screen(both.shell)

    assert "Its trackers do not answer." not in home
    assert "Its trackers do not answer." in attic
    assert "× Failing 300.0 GiB" in screen(both.shell, 160, 45)


def test_a_torrent_of_the_map_opens_on_its_own_instance() -> None:
    both = _two_disks()
    _mapped(both)

    _point(both, "attic", 1)
    both.press("enter", "enter")  # its folder, then Torrents

    assert both.torrents._listing.current == f"{1:040x}\0attic"


def test_the_space_of_an_instance_not_read_yet_adds_nothing() -> None:
    both = _two_disks()

    said = _mapped(both, "home")

    assert "700.0 GiB" in said.split("\n")[3] and "≥" not in said
    said = _mapped(_two_disks(torrents=[]), "attic")
    assert "Reading the library" in said
    assert "No torrent yet" not in said


def test_a_hostile_instance_name_is_told_apart_in_the_space() -> None:
    both = _Together(
        **{
            _HOSTILE: library_client(torrents=[_held(1, 2, category="a")]),
            "home": library_client(torrents=[_held(2, 1, category="a")]),
        }
    )

    said = _mapped(both)

    _point(both, _HOSTILE, 1)
    said += screen(both.shell)

    assert "\x1b" not in said and "\u202e" not in said
    assert _labels(both) == ["a"]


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


# -- trackers -----------------------------------------------------------------

_ALPHA = "https://alpha.example/announce"
_BRAVO = "https://bravo.example/announce"
_NEW = "https://delta.example/announce"


def _tracked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, away: str = "attic"
) -> _Together:
    """Two torrents on alpha at home; one on alpha and one on bravo in the
    attic, the first with the hash home has too."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))

    def client(*held: tuple[int, str]) -> FakeQbitClient:
        return library_client(
            torrents=[
                torrent(number, state="uploading", upspeed=200 * 1024)
                for number, _ in held
            ],
            trackers_by_hash={
                torrent(number)["hash"]: [{"url": url, "status": 2, "msg": ""}]
                for number, url in held
            },
        )

    both = _Together(
        home=client((1, _ALPHA), (2, _ALPHA)),
        **{away: client((1, _ALPHA), (7, _BRAVO))},
    )
    for port, each in enumerate(both.clients.values(), 1):
        each.host = f"http://127.0.0.1:{port}"  # type: ignore[attr-defined]
    for controller in both.controllers.values():
        controller.apply_trackers(controller.collect_trackers())
    wait(both.shell, 1)
    return both


def _tracker_line(said: str, host: str) -> str:
    """The line of a tracker in the list, empty when it has none."""
    listed = said.split("\n")[4:12]
    return next((line for line in listed if line[3:].startswith(host)), "")


def test_the_trackers_of_every_instance_make_one_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _tracked(monkeypatch, tmp_path)

    said = both.press("3")

    assert re.search(r" 3 ", _tracker_line(said, "alpha.example"))
    assert re.search(r" 1 ", _tracker_line(said, "bravo.example"))
    # What moves on an instance is counted on its trackers.
    assert "600 K" in _tracker_line(said, "alpha.example")
    assert "200 K" in _tracker_line(said, "bravo.example")
    assert not any(both.writes().values())

    _lose(both, "attic")
    wait(both.shell, 0.2)
    said = screen(both.shell)

    assert re.search(r" 2 ", _tracker_line(said, "alpha.example"))
    assert not _tracker_line(said, "bravo.example")


def test_an_unregistered_torrent_is_marked_on_the_instance_it_is_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _tracked(monkeypatch, tmp_path)
    refused = {"url": _ALPHA, "status": 4, "msg": "unregistered torrent"}
    both.clients["attic"].trackers_by_hash[_ONE] = [refused]
    attic = both.controllers["attic"]
    attic.apply_trackers(attic.collect_trackers())

    said = both.press("3")

    marks = [line for line in said.split("\n") if "! Unregistered" in line]
    assert len(marks) == 1 and re.search(r"! Unregistered +1 ", marks[0])


def _on_alpha(
    both: _Together,
    *keys: str,
    paste: str = "",
    host: str = "alpha.example",
) -> str:
    """The keys on the line of alpha, or of `host`, each once what the one
    before asked for is there."""
    both.press("3")
    page = both.shell.pages[2]
    assert isinstance(page, TrackersPage)
    page.open_on(host)
    for key in keys:
        both.press(key)
        wait(both.shell, 1)
    if paste:
        both.shell.paste(paste)
        wait(both.shell, 1)
    return _read_through(both)


def _sent_to_trackers(both: _Together) -> dict[str, list[tuple[Any, ...]]]:
    return {
        name: sorted(
            [
                *client.edited_trackers,
                *client.added_trackers,
                *client.removed_trackers,
            ]
        )
        for name, client in both.clients.items()
    }


@pytest.mark.parametrize(
    ("keys", "paste", "choose", "written"),
    [
        (("a", "r"), _NEW, (), (_ALPHA, _NEW)),
        (("a", "s"), _NEW, (), (_NEW,)),
        (("a", "d"), "", ("down",), ([_ALPHA],)),
    ],
    ids=["replace", "add", "remove"],
)
def test_a_tracker_change_reaches_each_instance_with_its_own_torrents(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    keys: tuple[str, ...],
    paste: str,
    choose: tuple[str, ...],
    written: tuple[Any, ...],
) -> None:
    both = _tracked(monkeypatch, tmp_path)

    said = _on_alpha(both, *keys, paste=paste)

    assert "On home: 2 torrents" in said and "On attic: 1 torrent" in said
    assert not any(both.writes().values())

    both.press(*choose, "enter")
    wait(both.shell, 1)

    one, two = f"{1:040x}", f"{2:040x}"
    assert _sent_to_trackers(both) == {
        "home": [(one, *written), (two, *written)],
        "attic": [(one, *written)],
    }


@pytest.mark.parametrize("change", ["replace", "add", "passkey", "remove"])
def test_a_change_one_instance_alone_receives_counts_no_instance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str
) -> None:
    both = _tracked(monkeypatch, tmp_path)
    old, new = "UNMISTAKABLE-0LD0A1B2", "UNMISTAKABLE-N3W0E5F6"
    if change == "passkey":
        attic = both.controllers["attic"]
        bravo = both.clients["attic"].trackers_by_hash[f"{7:040x}"]
        bravo[0]["url"] = f"{_BRAVO}/{old}"
        attic.apply_trackers(attic.collect_trackers())
        wait(both.shell, 1)
        _on_alpha(both, "a", "k", paste=old, host="bravo.example")
        both.press("down")
        both.shell.paste(new)
        wait(both.shell, 1)
        said = _read_through(both)
    else:
        keys = {"replace": "r", "add": "s", "remove": "d"}[change]
        paste = "" if change == "remove" else _NEW
        said = _on_alpha(both, "a", keys, paste=paste, host="bravo.example")

    assert not re.search(r"On attic: \d", said)
    if change == "remove":
        both.press("down")
        _read_through(both)
    both.press("enter")
    wait(both.shell, 1)
    sent = _sent_to_trackers(both)
    assert not sent["home"] and sent["attic"]


def test_an_instance_not_read_is_said_when_one_alone_receives(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _tracked(monkeypatch, tmp_path)
    _down(both.clients["home"])

    said = _on_alpha(both, "a", "d")

    assert "On home: no answer" in said
    assert not re.search(r"On attic: \d", said)

    both.press("down")
    _read_through(both)
    _confirmed(both)

    palette = both.shell.stage.palette
    assert _colour(both, "On home: no answer") == palette.warning
    assert both.shell.stage.window is not None


def test_a_passkey_change_reaches_each_instance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _tracked(monkeypatch, tmp_path)
    old, new = "UNMISTAKABLE-0LD0A1B2", "UNMISTAKABLE-N3W0E5F6"
    for client in both.clients.values():
        for entries in client.trackers_by_hash.values():
            if entries[0]["url"] == _ALPHA:
                entries[0]["url"] = f"{_ALPHA}/{old}"
    for controller in both.controllers.values():
        controller.apply_trackers(controller.collect_trackers())
    wait(both.shell, 1)

    _on_alpha(both, "a", "k", paste=old)
    both.press("down")
    both.shell.paste(new)
    wait(both.shell, 1)
    said = _read_through(both)
    assert "On home: 2 torrents" in said and "On attic: 1 torrent" in said
    assert "unmistakable" not in said.lower()

    both.press("enter")
    wait(both.shell, 1)

    assert {
        name: sorted(torrent_hash for torrent_hash, _, _ in sent)
        for name, sent in _sent_to_trackers(both).items()
    } == {"home": [f"{1:040x}", f"{2:040x}"], "attic": [f"{1:040x}"]}


@pytest.mark.parametrize("down", ["home", "attic"])
def test_a_tracker_change_says_the_instance_it_did_not_reach(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, down: str
) -> None:
    both = _tracked(monkeypatch, tmp_path)
    _on_alpha(both, "a", "r", paste=_NEW)
    _down(both.clients[down])

    both.press("enter")
    wait(both.shell, 1)
    said = screen(both.shell)

    other = "attic" if down == "home" else "home"
    assert f"On {down}:" in said
    sent = _sent_to_trackers(both)
    assert not sent[down] and sent[other]


def _asked_to_change(both: _Together, change: str, down: str) -> None:
    """The change of alpha, `replace`, `add`, `passkey` or `remove`, with
    the instance `down` silent: its preview read and, to remove, chosen."""
    if change != "passkey":
        _down(both.clients[down])
    if change == "passkey":
        old, new = "UNMISTAKABLE-0LD0A1B2", "UNMISTAKABLE-N3W0E5F6"
        for client in both.clients.values():
            for entries in client.trackers_by_hash.values():
                if entries[0]["url"] == _ALPHA:
                    entries[0]["url"] = f"{_ALPHA}/{old}"
        for controller in both.controllers.values():
            controller.apply_trackers(controller.collect_trackers())
        wait(both.shell, 1)
        _down(both.clients[down])
        _on_alpha(both, "a", "k", paste=old)
        both.press("down")
        both.shell.paste(new)
        wait(both.shell, 1)
        _read_through(both)
    elif change == "remove":
        _on_alpha(both, "a", "d")
        both.press("down")
        _read_through(both)
    else:
        keys = {"replace": "r", "add": "s"}[change]
        _on_alpha(both, "a", keys, paste=_NEW)


@pytest.mark.parametrize("back", [False, True], ids=["silent", "back"])
@pytest.mark.parametrize("down", ["home", "attic"])
@pytest.mark.parametrize(
    "change",
    ["torrents", "files", "pause", "category", "tags", "limits", "undo"],
)
def test_an_instance_not_read_is_written_nothing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    change: str,
    down: str,
    back: bool,
) -> None:
    both = _journalled(
        monkeypatch,
        tmp_path,
        **{
            name: library_client(
                torrents=[torrent(1, state="stalledUP")], tags=["kept"]
            )
            for name in ("home", "attic")
        },
    )
    for client in both.clients.values():
        client.categories["films"] = {"savePath": "/films"}
        # Settings read: nothing else here says it could not be.
        client.preferences.update(
            save_path="/data", torrent_changed_tmm_enabled=True
        )
    if change == "undo":
        _pause(both, "example-1")
        for client in both.clients.values():
            client.calls.clear()
        _down(both.clients[down])
        _asked_to_undo(both)
    else:
        both.press("2", "/", *"example-1", "enter", "ctrl+a")
        _down(both.clients[down])
        if change in ("torrents", "files"):
            _asked_to_delete(both, 1 if change == "torrents" else 2)
        elif change == "pause":
            _asked_to_pause(both)
        else:
            opens = {"category": "c", "tags": "t", "limits": "l"}[change]
            both.press("a", opens)
            wait(both.shell, 0.5)
            keys = {"category": ("up", "space"), "tags": ("space",)}
            both.press(*keys.get(change, ("right",)))
            _read_through(both)

    lost = f"On {down}: no answer"
    warning = both.shell.stage.palette.warning
    # A delete says it on the row of the instance, in its card.
    carded = change in ("torrents", "files")

    def inked() -> object:
        if carded:
            return _beside(both, down, "no answer")
        return _colour(both, lost)

    assert inked() == warning

    if back:
        # It answers again: what is confirmed is what was read without it.
        del both.clients[down].torrents_info  # type: ignore[method-assign]
    _confirmed(both)
    said = _read_through(both)

    other = "attic" if down == "home" else "home"
    written = both.writes()
    assert not written[down] and written[other]
    if back:
        return
    # Read again, it is said once, by the report or by the preview.
    assert said.count("no answer" if carded else "nothing changes") == 1
    assert inked() == warning


def _beside(
    both: _Together,
    name: str,
    why: str,
    size: tuple[int, int] = (120, 36),
) -> object:
    """How `why` is inked on the row of the instance `name`, a pattern."""
    frame = both.shell.draw(*size)
    ((row, line),) = [
        (row, line)
        for row, line in enumerate(frame.text().split("\n"))
        if re.search(rf"On {name} +{why} ", line)
    ]
    return frame.rows[row][line.index(why)].ink


#: One failure for each reason said of an instance not read.
_REASONS = {
    "access refused": Forbidden403Error("Forbidden"),
    "login refused": LoginFailed("Fails."),
    "no answer": APIConnectionError("cut"),
    "could not be read": InternalServerError500Error("It broke."),
}
_FAR = "seedbox-of-the-attic-upstairs-behind-the-water-tank"


def _failing(client: FakeQbitClient, method: str, why: str) -> None:
    def fails(*args: Any, **kwargs: Any) -> Any:
        raise _REASONS[why]

    setattr(client, method, fails)


def _asked_of_one_failing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    window: str,
    why: str,
    away: str,
) -> _Together:
    """The window of `window`, over two instances, `away` failing."""
    if window in ("replace", "remove"):
        both = _tracked(monkeypatch, tmp_path, away)
        _failing(both.clients[away], "torrents_info", why)
        if window == "replace":
            _on_alpha(both, "a", "r", paste=_NEW)
        else:
            _on_alpha(both, "a", "d")
            both.press("down")
            _read_through(both)
        return both
    state = "stoppedUP" if window == "resume" else "stalledUP"
    both = _journalled(
        monkeypatch,
        tmp_path,
        **{
            name: library_client(
                torrents=[torrent(1, state=state)], tags=["kept"]
            )
            for name in ("home", away)
        },
    )
    for client in both.clients.values():
        client.categories["films"] = {"savePath": "/films"}
    if window == "undo":
        _pause(both, "example-1")
        _failing(both.clients[away], "torrents_info", why)
        _asked_to_undo(both)
        return both
    both.press("2", "/", *"example-1", "enter", "ctrl+a")
    lists = window == "lists"
    _failing(
        both.clients[away], "torrents_tags" if lists else "torrents_info", why
    )
    if window == "delete":
        _asked_to_delete(both)
        return both
    opens = {"pause": "p", "resume": "r", "reannounce": "n", "category": "c"}
    both.press("a", opens.get(window, {"limits": "l"}.get(window, "t")))
    wait(both.shell, 0.5)
    keys = {"category": ("up", "space"), "tags": ("space",)}
    keys["limits"] = ("right",)
    both.press(*keys.get(window, ()))
    _read_through(both)
    return both


@pytest.mark.parametrize("away", ["attic", _FAR], ids=["ordinary", "long"])
@pytest.mark.parametrize("why", _REASONS)
@pytest.mark.parametrize(
    "window",
    [
        "pause",
        "resume",
        "reannounce",
        "category",
        "tags",
        "lists",
        "limits",
        "undo",
        "replace",
        "remove",
    ],
)
def test_why_an_instance_was_not_read_is_said_on_one_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    window: str,
    why: str,
    away: str,
) -> None:
    both = _asked_of_one_failing(monkeypatch, tmp_path, window, why, away)

    rows = screen(both.shell, 80, 24).split("\n")

    (row,) = [row for row in rows if "nothing changes" in row]
    # A long name is cut, never why.
    name = r"se[\w-]*…" if away == _FAR else away
    assert re.search(rf"On {name}: {why}, nothing changes\.", row), row


@pytest.mark.parametrize("size", [(80, 24), (100, 30), (120, 36)])
@pytest.mark.parametrize(
    "window",
    [
        "pause",
        "resume",
        "reannounce",
        "category",
        "tags",
        "lists",
        "limits",
        "undo",
        "replace",
        "remove",
    ],
)
def test_a_long_name_leaves_the_margin_of_its_window(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    window: str,
    size: tuple[int, int],
) -> None:
    both = _asked_of_one_failing(
        monkeypatch, tmp_path, window, "could not be read", _FAR
    )

    rows = screen(both.shell, *size)

    ((left, right),) = re.findall(
        r"│( +)On se[\w-]*…: could not be read, nothing changes\.( *)│",
        rows,
    )
    assert len(right) >= len(left), (left, right)


@pytest.mark.parametrize("away", ["attic", _FAR], ids=["ordinary", "long"])
@pytest.mark.parametrize("why", _REASONS)
def test_a_delete_says_why_beside_the_name_of_an_instance_not_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, why: str, away: str
) -> None:
    both = _asked_of_one_failing(monkeypatch, tmp_path, "delete", why, away)

    said = screen(both.shell, 80, 24)

    # A long name is cut, never why, and nothing else says it again.
    name = r"seed[\w-]*…" if away == _FAR else away
    warning = both.shell.stage.palette.warning
    assert _beside(both, name, why, (80, 24)) == warning
    assert said.count(why) == 1
    assert "nothing changes" not in said
    # What goes is only what was read.
    assert re.search(r"On home +1 torrent, ", said)
    assert re.search(r"Delete example-1\S*\?", said)


@pytest.mark.parametrize("window", ["pause", "delete"])
def test_an_instance_gone_since_it_was_read_is_said_to_give_no_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, window: str
) -> None:
    both = _journalled(
        monkeypatch,
        tmp_path,
        home=library_client(torrents=[torrent(1, state="stalledUP")]),
        attic=library_client(torrents=[torrent(1, state="stalledUP")]),
    )
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with socket.socket() as freed:
        freed.bind(("127.0.0.1", 0))
        closed = f"http://127.0.0.1:{freed.getsockname()[1]}"
    client, gone = both.clients["attic"], False

    def attic() -> Any:
        """The client it was read with, then a sign-in nothing answers."""
        if not gone:
            return client
        return create_qbit_client(QbitConfig(closed, "someone", "other"))

    both.controllers["attic"] = TuiController(
        client_factory=attic, host=HOST, name="attic"
    )
    both.controllers["attic"].refresh()
    both.press("2", "/", *"example-1", "enter", "ctrl+a")
    gone = True
    # A refresh that fails drops the client: the window signs in again.
    _lose(both, "attic")

    if window == "delete":
        _asked_to_delete(both)
        warning = both.shell.stage.palette.warning
        assert _beside(both, "attic", "no answer", (80, 24)) == warning
        return
    both.press("a", "p")
    wait(both.shell, 0.5)
    _read_through(both)

    said = screen(both.shell, 80, 24)

    assert "On attic: no answer, nothing changes." in said


def test_a_delete_no_instance_was_read_for_says_why_of_each(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _journalled(
        monkeypatch,
        tmp_path,
        home=library_client(torrents=[torrent(1)]),
        attic=library_client(torrents=[torrent(1)]),
    )
    both.press("2", "/", *"example-1", "enter", "ctrl+a")
    _failing(both.clients["home"], "torrents_info", "access refused")
    _failing(both.clients["attic"], "torrents_info", "no answer")

    _asked_to_delete(both)

    said = screen(both.shell, 80, 24)
    assert re.search(r"On home +access refused ", said)
    assert re.search(r"On attic +no answer ", said)
    assert "Delete Torrent" not in said


@pytest.mark.parametrize("change", ["replace", "add", "passkey", "remove"])
def test_an_instance_not_read_keeps_a_tracker_change_from_succeeding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str
) -> None:
    both = _tracked(monkeypatch, tmp_path)
    _asked_to_change(both, change, down="attic")

    # It answers again: the question confirmed is the one which was read.
    del both.clients["attic"].torrents_info  # type: ignore[method-assign]
    _confirmed(both)

    palette = both.shell.stage.palette
    assert _colour(both, "On attic: no answer") == palette.warning
    assert _colour(both, "On home: ") == palette.soft
    assert both.shell.stage.window is not None
    assert both.shell.stage.notice is None
    sent = _sent_to_trackers(both)
    assert sent["home"] and not sent["attic"]


@pytest.mark.parametrize(
    "change, after",
    [("replace", "move to"), ("add", "also announce"), ("passkey", "/<key>")],
)
def test_an_instance_not_read_leads_what_a_tracker_sheet_says(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str, after: str
) -> None:
    both = _tracked(monkeypatch, tmp_path)

    _asked_to_change(both, change, down="attic")

    said = screen(both.shell)
    assert said.index("On attic: no answer") < said.index(after)


@pytest.mark.parametrize("key", ["p", "t"], ids=["pause", "tags"])
def test_an_instance_not_read_leads_the_lines_of_a_preview(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str
) -> None:
    both, _ = _retagging(monkeypatch, tmp_path)
    _down(both.clients["attic"])
    both.press("2", "ctrl+a", "a", key)
    wait(both.shell, 0.5)
    if key == "t":
        both.press("space")

    said = _read_through(both)

    assert said.index("On attic: no answer") < said.index("On home:")


def test_an_instance_not_read_leads_what_u_would_put_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both, _ = _retagging(monkeypatch, tmp_path)
    _retagged(both)
    both.press("escape")
    # Listed after `attic`, which was sent to last.
    _down(both.clients["home"])

    said = _asked_to_undo(both)

    assert said.index("On home: no answer") < said.index("On attic:")


def test_u_puts_back_a_tracker_change_on_every_instance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _tracked(monkeypatch, tmp_path)
    for client in both.clients.values():
        _really_removes(client)
    _on_alpha(both, "a", "d")
    both.press("down", "enter")
    wait(both.shell, 1)

    said = _asked_to_undo(both)
    assert "On home:" in said and "On attic:" in said
    _confirmed(both)

    assert {
        name: sorted(torrent_hash for torrent_hash, _ in client.added_trackers)
        for name, client in both.clients.items()
    } == {"home": [f"{1:040x}", f"{2:040x}"], "attic": [f"{1:040x}"]}


def _really_removes(client: FakeQbitClient) -> None:
    """A removal is seen by the next reading."""
    remove = client.torrents_remove_trackers

    def removing(torrent_hash: str, urls: list[str]) -> None:
        remove(torrent_hash, urls)
        client.trackers_by_hash[torrent_hash] = []

    client.torrents_remove_trackers = removing  # type: ignore[method-assign]


@pytest.mark.parametrize("attic_saw_it", [True, False])
def test_a_silence_is_dated_from_the_instance_it_began_on_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, attic_saw_it: bool
) -> None:
    both = _tracked(monkeypatch, tmp_path)
    for client in both.clients.values():
        for entries in client.trackers_by_hash.values():
            if entries[0]["url"] == _ALPHA:
                entries[0].update(status=4, msg="Connection timed out")
    for controller in both.controllers.values():
        controller.apply_trackers(controller.collect_trackers())
    now = datetime.now().astimezone()
    began = {}
    for name, ago in (("home", 240), ("attic", 120)):
        answered = name == "home" or attic_saw_it
        state = None
        for seconds, answers in (
            (ago + 30, answered),
            (ago, False),
            (0, False),
        ):
            reading = library_reading(
                [],
                at=now - timedelta(seconds=seconds),
                tracker_answers={"alpha.example": answers},
            )
            state = advance(state, reading).state
        assert state is not None
        history = Reading(RecordedHistory(state=state))
        both.controllers[name].state.history = history
        silence = state.silent_trackers["alpha.example"]
        began[name] = datetime.fromtimestamp(silence.since).astimezone()

    both.press("3")
    page = both.shell.pages[2]
    assert isinstance(page, TrackersPage)
    page.open_on("alpha.example")
    said = both.press()

    dated = f", since {began['home']:%H:%M}" in said
    assert dated is attic_saw_it
    assert f", since {began['attic']:%H:%M}" not in said


@pytest.mark.parametrize("down", ["", "attic"], ids=["both", "one-down"])
def test_a_reannounce_asks_each_instance_for_its_own_torrents(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, down: str
) -> None:
    both = _tracked(monkeypatch, tmp_path)
    both.press("3")
    page = both.shell.pages[2]
    assert isinstance(page, TrackersPage)
    page.open_on("alpha.example")
    both.press("a")
    if down:
        _down(both.clients[down])

    both.press("n")
    wait(both.shell, 1)
    said = screen(both.shell)

    asked = {
        name: client.reannounced_hashes for name, client in both.clients.items()
    }
    home = [[f"{1:040x}", f"{2:040x}"]]
    if down:
        assert asked == {"home": home, "attic": []}
        assert "Reannounced 2 torrents" in said and "On attic:" in said
    else:
        assert asked == {"home": home, "attic": [[f"{1:040x}"]]}
        assert "Reannounced 3 torrents of alpha.example" in said


@pytest.mark.parametrize("key", ["", "home"], ids=["all", "one"])
def test_the_sort_window_offers_instance_only_with_all_of_them(
    key: str,
) -> None:
    both = _Together()
    both.current = key
    both.press("2", "s")
    wait(both.shell, 0.6)

    said = screen(both.shell).split("Sort By", 1)[1]
    listed = re.findall(r"\b(Activity|Name|Instance|Category)  ", said)

    third = ["Instance"] if key == "" else []
    assert listed[:4] == ["Activity", "Name", *third, "Category"][:4]


def _holding(gib: int) -> FakeQbitClient:
    """One torrent, the same hash wherever it is, which holds `gib`."""
    size = gib * GIB
    held = torrent(
        1,
        state="stalledUP",
        size=size,
        total_size=size,
        completed=size,
        content_path="/data/one",
    )
    return library_client(torrents=[held])


def _by_space_freed() -> _Together:
    both = _Together(home=_holding(1), attic=_holding(3))
    both.press("2")
    page = both.torrents
    page.sort_by(next(o for o in page.orders if o.field == "freed"))
    return both


def _estimate_read(both: _Together, name: str) -> None:
    controller = both.controllers[name]
    controller.apply_estimate(controller.collect_estimate(now=0.0))


def _freed_said(both: _Together) -> list[tuple[str, str]]:
    """The space freed and the instance of each line, in the order listed."""
    wait(both.shell, 0.2)
    figure = r"(\d\.0 GiB|unknown|not read yet)\s+[\d.]+\s+\S+\s+(home|attic)\b"
    return [
        (found[1], found[2])
        for line in screen(both.shell).split("\n")[:27]
        if "example-1.iso" in line
        and (found := re.search(rf"  {figure}", line.split("Idle")[1]))
    ]


def test_each_torrent_is_sized_by_its_own_instance() -> None:
    both = _by_space_freed()

    _estimate_read(both, "home")
    _estimate_read(both, "attic")

    assert _freed_said(both) == [("3.0 GiB", "attic"), ("1.0 GiB", "home")]


def test_an_estimate_one_instance_fails_leaves_the_other_its_figure() -> None:
    both = _by_space_freed()
    _estimate_read(both, "home")

    both.controllers["attic"].apply_read_failure(
        "estimate", APIConnectionError("gone")
    )

    assert _freed_said(both) == [("1.0 GiB", "home"), ("unknown", "attic")]


def test_instances_all_silent_before_an_estimate_say_unknown() -> None:
    both = _Together(home=_holding(1), attic=_holding(3))
    both.press("2")
    _lose(both, "attic")
    wait(both.shell, 0.2)
    _lose(both, "home")
    page = both.torrents
    page.sort_by(next(o for o in page.orders if o.field == "freed"))

    assert _freed_said(both) == [("unknown", "home")]


#: The tags writes, in the order the instances received them.
type _Writes = list[tuple[str, str]]


def _tagging(client: FakeQbitClient, name: str, writes: _Writes) -> None:
    """Tags written to `client` are seen by the next reading."""
    for kind in ("add", "remove"):
        call = getattr(client, f"torrents_{kind}_tags")

        def tagging(
            torrent_hashes: list[str],
            tags: list[str],
            call: Any = call,
            kind: str = kind,
        ) -> None:
            call(torrent_hashes=torrent_hashes, tags=tags)
            writes.append((name, kind))
            for each in client.torrents:
                held = {tag.strip() for tag in each["tags"].split(",") if tag}
                held = held | set(tags) if kind == "add" else held - set(tags)
                each["tags"] = ", ".join(sorted(held))

        setattr(client, f"torrents_{kind}_tags", tagging)


def _retagging(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[_Together, _Writes]:
    """The torrent of two instances, tagged "old", with "new" to give it."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    both = _Together(
        **{
            name: library_client(
                torrents=[torrent(1, tags="old")], tags=["new", "old"]
            )
            for name in ("home", "attic")
        }
    )
    writes: _Writes = []
    for port, (name, client) in enumerate(both.clients.items(), 1):
        client.host = f"http://127.0.0.1:{port}"  # type: ignore[attr-defined]
        _tagging(client, name, writes)
    return both, writes


def _retagged(both: _Together) -> None:
    """One confirmation which takes "old" off and puts "new" on."""
    both.press("2", "ctrl+a", "a", "t")
    wait(both.shell, 0.5)
    both.press("space", "down", "space")
    _read_through(both)
    _confirmed(both)


def _tags_held(both: _Together) -> dict[str, str]:
    return {
        name: client.torrents[0]["tags"]
        for name, client in both.clients.items()
    }


def test_a_preview_of_tags_counts_each_torrent_of_an_instance_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both, _ = _retagging(monkeypatch, tmp_path)
    home = both.clients["home"]
    # The one gets "new", the other loses "old": two torrents in two plans.
    home.torrents = [torrent(1, tags="new, old"), torrent(2, tags="")]
    both.read()
    both.press("2", "ctrl+a", "a", "t")
    wait(both.shell, 0.5)
    # "new" on; "old", carried by some only, on then off.
    both.press("space", "down", "space", "space")

    said = _read_through(both)

    assert said.count("On home: 2 of 2 will change.") == 1
    assert said.count("On attic: 1 of 1 will change.") == 1
    assert "will get" not in said
    assert "will lose" not in said
    assert "tagged" not in said
    assert "without" not in said


def test_a_preview_of_tags_counts_nothing_where_tags_change_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both, _ = _retagging(monkeypatch, tmp_path)
    both.clients["home"].torrents = [torrent(1, tags="new")]
    both.clients["attic"].torrents = [torrent(1, tags="")]
    both.read()
    both.press("2", "ctrl+a", "a", "t")
    wait(both.shell, 0.5)
    both.press("space")

    said = _read_through(both)

    assert said.count("On home: 0 of 1 will change.") == 1
    assert said.count("On attic: 1 of 1 will change.") == 1
    assert "tagged" not in said


def test_u_puts_back_every_plan_of_a_confirmation_last_sent_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both, writes = _retagging(monkeypatch, tmp_path)
    _retagged(both)
    assert _tags_held(both) == {"home": "new", "attic": "new"}
    both.press("escape")
    del writes[:]

    said = _asked_to_undo(both)
    # Each of the two changes is named, for each instance.
    assert said.count("On home: ") == said.count("On attic: ") == 2
    _confirmed(both)

    assert _tags_held(both) == {"home": "old", "attic": "old"}
    # A confirmation adds before it removes, on "home" before "attic".
    assert writes == [
        ("attic", "add"),
        ("attic", "remove"),
        ("home", "add"),
        ("home", "remove"),
    ]
    assert both.shell.stage.window is None


def _unanswered(*args: Any, **kwargs: Any) -> None:
    raise APIConnectionError("gone")


@pytest.mark.parametrize("failure", [_refuse, _unanswered])
def test_u_puts_back_what_went_before_a_confirmation_stopped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: Any
) -> None:
    both, _ = _retagging(monkeypatch, tmp_path)
    attic = both.clients["attic"]
    remove = attic.torrents_remove_tags
    attic.torrents_remove_tags = failure  # type: ignore[method-assign]
    _retagged(both)
    assert _tags_held(both) == {"home": "new", "attic": "new, old"}
    attic.torrents_remove_tags = remove  # type: ignore[method-assign]
    both.press("escape", "escape")
    assert both.shell.stage.window is None

    _asked_to_undo(both)
    _confirmed(both)

    assert _tags_held(both) == {"home": "old", "attic": "old"}
    assert both.shell.stage.window is None


@pytest.mark.parametrize("carried_out", [False, True])
def test_an_undo_tried_again_ends_once_everything_is_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, carried_out: bool
) -> None:
    """`carried_out`: the call which failed had reached the instance."""
    both = _journalled(monkeypatch, tmp_path)
    _pause(both, "example-1")
    attic = both.clients["attic"]
    start, resume = attic.torrents_start, attic.torrents_resume

    def failing(torrent_hashes: Any) -> None:
        if not carried_out:
            raise RuntimeError("Forbidden")
        for each in attic.torrents:
            if each["hash"] in torrent_hashes:
                each["state"] = "stalledUP"
        raise APIConnectionError("gone")

    attic.torrents_start = attic.torrents_resume = failing  # type: ignore[method-assign]
    _asked_to_undo(both)
    _confirmed(both)
    assert both.shell.stage.window is not None
    attic.torrents_start, attic.torrents_resume = start, resume  # type: ignore[method-assign]

    # Try Again, then confirm what is left, if anything is.
    both.press("enter")
    said = _read_through(both)
    if not carried_out:
        soft = both.shell.draw(120, 36).palette.soft
        assert _colour(both, "On home: Already undone.") == soft
        said = _confirmed(both)

    assert both.shell.stage.window is None, said
    assert both.shell.stage.notice is not None
    home = _resumed(both)["home"]
    assert home == [_ONE]


def test_a_reannounce_with_nothing_left_to_ask_still_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _tracked(monkeypatch, tmp_path)
    both.press("3")
    page = both.shell.pages[2]
    assert isinstance(page, TrackersPage)
    page.open_on("alpha.example")
    both.press("a")
    # Removed since the page was read.
    for client in both.clients.values():
        client.torrents = []

    both.press("n")
    wait(both.shell, 1)

    notice = both.shell.stage.notice
    assert notice is not None
    assert "0 torrents" in notice.text


@pytest.mark.parametrize("action", ["pause", "delete"])
def test_an_instance_sent_nothing_keeps_an_earlier_journal_note_to_itself(
    action: str,
) -> None:
    both = _two_of_each()
    _select_ones(both)
    if action == "pause":
        _asked_to_pause(both)
    else:
        _asked_to_delete(both)
    # Left by an earlier change of the one which now reads otherwise.
    both.controllers["attic"].state.journal_failure = "an earlier note"
    both.clients["attic"].torrents = []

    said = _confirmed(both)

    assert both.shell.stage.window is not None
    assert "On attic:" in said
    assert "an earlier note" not in said

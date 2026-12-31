"""Disks, Settings, the instance's setup and the peers of a country."""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from textual.pilot import Pilot
from typer.testing import CliRunner

from qbit_core.features.history import HistoryEvent, RecordedHistory
from qbit_core.features.peers import PeerGroup
from qbit_core.features.stats import aggregate_library_stats
from qbit_ops import history_store
from qbit_ops.cli.app import app
from qbit_ops.history_store import Visit, history_path, load_history
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.canvas.frame import width_of
from qbit_ops.tui.canvas.pages import overview
from qbit_ops.tui.canvas.pages.overview_data import (
    client_rows,
    read_country,
    short_paths,
)
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.windows import statistics
from qbit_ops.tui.canvas.windows.instances import InstancesWindow
from qbit_ops.tui.canvas.windows.settings import SettingsWindow
from qbit_ops.tui.data import Reading
from qbit_ops.tui_preferences import (
    TuiPreferences,
    load_tui_preferences,
    save_tui_preferences,
    tui_preferences_path,
)
from tests.canvas_library import (
    HOST,
    figures,
    library_client,
    moved,
    read_again,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.support import FakeQbitClient

pytestmark = pytest.mark.tui


@pytest.fixture(autouse=True)
def settings_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Each test has its own settings and history: the suite shares one."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return tmp_path


def _press(shell: Shell, keys: str) -> None:
    for key in keys.split():
        shell.press_key(key)


TIB = 2**40
PATHS = ("/data", "/mnt/disk1/torrents", "/mnt/disk2/torrents", "/ssd")


def _disks_shell(free: dict[str, Any], **fields: Any) -> Shell:
    """A shell whose free space has been read, one torrent on each path."""
    default, *others = free
    client = library_client(
        torrents=[
            torrent(number, save_path=path, state="stalledUP")
            for number, path in enumerate(others, start=1)
        ],
        **{"api_version": "2.15.2", **fields},
    )
    client.default_save_path, client.free_space_at = default, dict(free)
    shell = shell_on(client)
    controller = shell.stage.controller
    controller.apply_free_space(controller.collect_free_space())
    wait(shell, 3)
    return shell


def _right_column(shell: Shell, width: int = 120, height: int = 36) -> str:
    lines = screen(shell, width, height).split("\n")
    return "\n".join(line[width - 30 :] for line in lines)


def test_disks_gives_a_line_to_every_disk() -> None:
    free = {path: number * TIB for number, path in enumerate(PATHS, 1)}
    said = _right_column(_disks_shell(free))

    under = said.split("Disks")[1].split("\n")[2:6]
    assert [line.count("TiB free") for line in under] == [1] * 4
    assert "/data" in said and "/ssd" in said
    assert "k1/torrents" in said and "k2/torrents" in said
    assert "Main disk" not in said


def test_the_folders_of_one_disk_take_one_line() -> None:
    free = {f"/srv/data/{number:02}": TIB for number in range(40)}
    said = _right_column(_disks_shell({"/ssd": 2 * TIB, **free}))

    under = said.split("Disks")[1].split("\n")[2:5]
    assert [line.split() for line in under] == [
        ["/ssd", "2.0", "TiB", "free"],
        ["/srv/data", "1.0", "TiB", "free"],
        [],
    ]


def test_an_unknown_free_space_is_said_and_never_zero() -> None:
    said = _right_column(_disks_shell({"/data": TIB, "/ssd": -1}))

    line = next(line for line in said.split("\n") if "/ssd" in line)
    assert "unknown" in line
    assert not re.search(r"\b0 ?B", said)


def test_the_disks_left_out_are_counted() -> None:
    free = {f"/disk{number:02}": TIB for number in range(9)}

    small = _right_column(_disks_shell(free))
    tall = _right_column(_disks_shell(free), 120, 45)

    shown = len(re.findall(r"/disk\d\d", small))
    assert f"+{9 - shown} more" in small
    assert len(re.findall(r"/disk\d\d", tall)) == 9
    assert " more" not in tall


def test_the_message_line_stays_clear_of_the_disks() -> None:
    shell = _disks_shell({f"/disk{number:02}": TIB for number in range(9)})

    def disks() -> list[str]:
        return [
            line[-30:]
            for line in screen(shell).split("\n")
            if "TiB free" in line or " more" in line
        ]

    before = disks()
    shell.stage.tell("Done")

    assert disks() == before
    assert " more" in before[-1]


@pytest.mark.parametrize(
    "paths",
    [
        PATHS,
        ("/disk1/very/long/common/suffix", "/disk2/very/long/common/suffix"),
        ("/mnt/pool-a/downloads/films", "/mnt/pool-b/downloads/films"),
        ("/media/library/films-a", "/media/library/films-b"),
        ("/a" * 40 + "/1" + "/b" * 40, "/a" * 40 + "/2" + "/b" * 40),
        tuple(f"/x{a}/common/common/common/y{b}" for a in "12" for b in "12"),
        ("/q" * 30 + "1" + "/r" * 30, "/q" * 30 + "2" + "/r" * 30),
        (
            "/" + "k" * 30 + "1" + "m" * 30 + "1" + "n" * 30,
            "/" + "k" * 30 + "1" + "m" * 30 + "2" + "n" * 30,
            "/" + "k" * 30 + "2" + "m" * 30 + "1" + "n" * 30,
        ),
        ("D:\\Torrents\\Films", "E:\\Torrents\\Films"),
        ("/data", "/data"),
        ("",),
        # Two cells to a character.
        ("/data", "/data/映画映画映画映画A", "/data/映画映画映画映画B"),
        ("/mnt/甲/映画映画映画映画", "/mnt/乙/映画映画映画映画"),
        ("/映画映画A映画映画", "/映画映画B映画映画"),
        ("映" * 40 + "a", "映" * 40 + "b"),
        # A mark takes no cell, and none is drawn.
        ("/data/cafe\u0301-films-a", "/data/cafe\u0301-films-b"),
        ("/data/e\u0301", "/data/e\u0300"),
        ("/data/" + "e\u0301" * 20 + "/a", "/data/" + "e\u0301" * 20 + "/b"),
        ("/data/films", "/data/films\u200b"),
    ],
)
@pytest.mark.parametrize("room", [8, 12, 26])
def test_a_cut_path_keeps_what_tells_it_apart(
    paths: tuple[str, ...], room: int
) -> None:
    labels = short_paths(paths, room)

    drawn = ["".join(filter(width_of, label)) for label in labels]
    assert len(labels) == len(paths)
    assert len(set(drawn)) == len(set(paths))
    assert all(width_of(label) <= room for label in labels)


def test_a_path_that_fits_in_cells_is_not_cut() -> None:
    path = "/" + "e\u0301" * 11

    (label,) = short_paths((path,), 12)

    assert "…" not in label and width_of(label) == 12


@pytest.mark.parametrize(
    "paths",
    [
        ("/data", "/data/映画映画映画映画A", "/data/映画映画映画映画B"),
        ("/data", "/data/e\u0301", "/data/e\u0300"),
    ],
    ids=["wide", "marked"],
)
def test_the_disks_read_apart_beside_their_free_space(
    paths: tuple[str, ...],
) -> None:
    free = {path: number * TIB for number, path in enumerate(paths, 1)}
    shell = _disks_shell(free)

    frame = shell.draw(120, 36)
    lines = ["".join(cell.glyph for cell in row[-28:-2]) for row in frame.rows]
    disks = [line for line in lines if line.endswith("TiB free")]

    assert len(disks) == len(paths)
    assert len(set(disks)) == len(paths)
    # A space between the name and its free space: none goes under it.
    assert all(line[-len("1.0 TiB free") - 1] == " " for line in disks)


# -- Settings ----------------------------------------------------------------

#: From Theme, where Settings opens, down to Refresh Every.
_TO_REFRESH = "down down down"
#: Refresh Every, Keep History and Peers by Country, each changed once.
_CHANGES = f", {_TO_REFRESH} right down right down space"


def _listening_shell() -> tuple[Shell, list[float], list[bool]]:
    retimed: list[float] = []
    chosen: list[bool] = []
    shell = shell_on(
        library_client(), retime=retimed.append, choose_history=chosen.append
    )
    return shell, retimed, chosen


def test_done_saves_the_settings_and_applies_them() -> None:
    shell, retimed, chosen = _listening_shell()
    _press(shell, _CHANGES)
    assert not tui_preferences_path().exists()

    shell.press_key("enter")

    assert load_tui_preferences() == TuiPreferences(
        refresh_seconds=10, keep_history="3years", peers_by_country=False
    )
    assert (retimed, chosen) == ([10.0], [True])
    assert shell.stage.peers_by_country is False
    assert shell.stage.window is None


def test_escape_leaves_the_settings_as_they_were() -> None:
    shell, retimed, chosen = _listening_shell()

    _press(shell, f"{_CHANGES} escape")

    assert not tui_preferences_path().exists()
    assert (retimed, chosen) == ([], [])
    assert shell.stage.peers_by_country is True
    assert shell.stage.window is None


def test_settings_that_cannot_be_written_are_said_and_not_applied(
    settings_home: Path,
) -> None:
    (settings_home / "qbit-ops").write_text("a file where a folder goes")
    shell, retimed, chosen = _listening_shell()

    _press(shell, f"{_CHANGES} enter")

    assert (retimed, chosen) == ([], [])
    assert shell.stage.peers_by_country is True
    assert isinstance(shell.stage.window, SettingsWindow)
    (said, _), *others = shell.stage.window.notes()
    assert not others and said in screen(shell)


@pytest.mark.parametrize(
    ("saved", "moves", "warned"),
    [
        ("", "left", True),
        ("", "right", False),
        ("", "left left", False),
        ("off", "right", True),
        ("off", "left", False),
    ],
    ids=["shorter", "longer", "off", "back-short", "back-longest"],
)
def test_a_shorter_history_is_warned_about(
    saved: str, moves: str, warned: bool
) -> None:
    save_tui_preferences(TuiPreferences(keep_history=saved))
    shell, _, _ = _listening_shell()

    _press(shell, f", {_TO_REFRESH} down {moves}")

    assert isinstance(shell.stage.window, SettingsWindow)
    assert bool(shell.stage.window.notes()) is warned


def _unread_history_shell() -> Shell:
    path = tui_preferences_path()
    path.parent.mkdir(parents=True)
    path.write_text('{"keep_history": "2 years"}')
    shell, _, _ = _listening_shell()
    _press(shell, f", {_TO_REFRESH} down")
    return shell


def test_an_unread_history_setting_is_not_shown_as_one_year() -> None:
    shell = _unread_history_shell()
    assert isinstance(shell.stage.window, SettingsWindow)

    # Nothing is dropped by age: no choice that would do so is shown.
    assert "‹ No Age Limit ›" in screen(shell)
    assert not shell.stage.window.notes()

    shell.press_key("left")
    assert "‹ 3 Years ›" in screen(shell)
    assert shell.stage.window.notes()

    shell.press_key("enter")
    assert load_tui_preferences().keep_history == "3years"


def test_an_unread_history_setting_is_left_as_written() -> None:
    shell = _unread_history_shell()

    _press(shell, "down space enter")

    assert shell.stage.window is None
    assert '"2 years"' in tui_preferences_path().read_text()


def test_turning_the_history_off_erases_nothing() -> None:
    controller = shell_on(library_client()).stage.controller
    controller.history_job(controller.collect_refresh())()
    path = history_path(HOST)
    written = path.read_bytes()
    # A second reading within the minute is held, not yet written. It needs
    # a later second: the file takes an earlier one for a reading it has.
    time.sleep(1.1)
    controller.history_job(controller.collect_refresh())()
    save_tui_preferences(TuiPreferences(keep_history="off"))

    controller.choose_history(False)
    controller.close_history()
    # What was read before the choice does not undo it.
    controller.apply_history((Reading(), True, (), None))

    assert path.read_bytes() == written
    assert controller.state.history_recording is False


def test_a_history_turned_back_on_is_recorded_with_the_new_choice() -> None:
    save_tui_preferences(TuiPreferences(keep_history="off"))
    controller = shell_on(library_client()).stage.controller
    controller.history_job(controller.collect_refresh())()
    assert not history_path(HOST).exists()
    save_tui_preferences(TuiPreferences(keep_history="1year"))

    controller.choose_history(True)
    controller.history_job(controller.collect_refresh())()

    assert history_path(HOST).exists()


def test_peers_by_country_off_shows_no_country() -> None:
    def countries(shell: Shell) -> bool:
        read_again(shell)
        wait(shell, 6)
        return " countries" in screen(shell)

    assert countries(shell_on(library_client()))
    save_tui_preferences(TuiPreferences(peers_by_country=False))

    assert not countries(shell_on(library_client()))


_SWITCH_PEERS = f", {_TO_REFRESH} down down space enter"
#: The same, as the keys a pilot presses.
_PILOT_SWITCH_PEERS = _SWITCH_PEERS.replace(",", "comma").split()


def test_peers_switched_off_and_on_again_show_no_old_count() -> None:
    shell = shell_on(library_client())
    assert " countries" in screen(shell)

    _press(shell, f"{_SWITCH_PEERS} {_SWITCH_PEERS}")
    wait(shell, 6)

    assert shell.stage.peers_by_country is True
    assert shell.stage.state.peer_traffic is None
    assert " countries" not in screen(shell)


def test_the_overview_says_the_countries_are_off() -> None:
    shell = shell_on(library_client())
    assert "↑↓" in screen(shell)
    shell.press_key("down")

    _press(shell, _SWITCH_PEERS)
    wait(shell, 1)

    shown = screen(shell, 120, 36)
    # Where the count of countries was.
    assert "off" in shown.split("\n")[17]
    assert "↑↓" not in shown and "enter" not in shown
    # A line of the right column can still be chosen.
    shell.press_key("tab")
    assert "↑↓" in screen(shell)


@pytest.mark.parametrize("fails", [False, True], ids=["read", "refused"])
async def test_a_peer_read_under_way_is_dropped_once_they_are_off(
    fails: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    # However slow the machine, only switching the peers off stops the read.
    monkeypatch.setattr("qbit_ops.tui.state.PEER_READ_SECONDS", 60.0)
    client = library_client()
    read = client.sync_torrent_peers
    asked: list[str] = []
    answer = threading.Event()

    def slow(torrent_hash: str, rid: str | int = 0) -> dict[str, Any]:
        asked.append(torrent_hash)
        answer.wait(5)
        if fails:
            raise ConnectionError("refused")
        return read(torrent_hash, rid)

    client.sync_torrent_peers = slow  # type: ignore[method-assign]
    canvas = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=60.0
    )
    async with canvas.run_test(size=(120, 36)) as pilot:
        await _until(pilot, lambda: bool(asked))
        await pilot.press(*_PILOT_SWITCH_PEERS)
        answer.set()
        await canvas.workers.wait_for_complete()
        await pilot.pause()

        state = canvas.controller.state
        assert (state.peer_traffic, state.peers_unread) == (None, False)
        # Three torrents had peers to ask: the two left are not asked.
        assert len(asked) == 1


async def test_peers_switched_off_forget_every_instance() -> None:
    first, second = library_client(), library_client()
    canvas = CanvasApp(
        client_factory=lambda: first,
        host=HOST,
        refresh_interval=60.0,
        connect=lambda name: (lambda: second, HOST),
    )
    async with canvas.run_test(size=(120, 36)) as pilot:
        former = canvas.controller
        await _until(pilot, lambda: former.state.peer_traffic is not None)
        canvas.show_instance("other")

        await pilot.press(*_PILOT_SWITCH_PEERS)

        assert former.state.peer_traffic is None


@pytest.mark.parametrize(
    ("asked", "seconds"),
    [([], 10), (["--interval", "7"], 7), (["--interval", "5"], 5)],
)
def test_a_refresh_asked_on_the_command_line_comes_first(
    asked: list[str], seconds: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    save_tui_preferences(TuiPreferences(refresh_seconds=10))
    opened: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "qbit_ops.tui.canvas.app.run_canvas",
        lambda **settings: opened.append(settings),
    )

    result = CliRunner().invoke(app, ["tui", *asked])

    assert result.exit_code == 0, result.output
    assert [each["refresh_interval"] for each in opened] == [seconds]


def test_the_command_opens_on_the_kept_theme_and_keeps_the_next_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    save_tui_preferences(TuiPreferences(theme="nord", refresh_seconds=10))
    opened: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "qbit_ops.tui.canvas.app.run_canvas",
        lambda **settings: opened.append(settings),
    )

    result = CliRunner().invoke(app, ["tui"])

    assert result.exit_code == 0, result.output
    (settings,) = opened
    assert settings["theme"] == "nord"
    assert settings["keep_theme"]("dracula")
    assert load_tui_preferences() == TuiPreferences(
        theme="dracula", refresh_seconds=10
    )


async def _until(pilot: Pilot[None], reached: Callable[[], bool]) -> None:
    for _ in range(300):
        if reached():
            return
        await pilot.pause(0.02)
    raise AssertionError("never reached")


async def test_another_refresh_takes_effect_at_once() -> None:
    client = library_client()
    canvas = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=60.0
    )
    async with canvas.run_test(size=(120, 36)) as pilot:
        await _until(pilot, lambda: client.sync_maindata_calls > 0)
        before = client.sync_maindata_calls

        # Past 60 s the values start again, at one second.
        await pilot.press("comma", *_TO_REFRESH.split(), "right", "enter")

        await _until(pilot, lambda: client.sync_maindata_calls > before)


async def test_the_refresh_asked_for_is_the_one_the_settings_offer() -> None:
    client = library_client()
    canvas = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=7.0
    )
    async with canvas.run_test(size=(120, 36)) as pilot:
        await pilot.press("comma", *_TO_REFRESH.split())

        assert "‹ 7 s ›" in screen(canvas.shell)


async def test_the_history_choice_reaches_the_history_being_read() -> None:
    client = library_client()
    canvas = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=60.0
    )
    async with canvas.run_test(size=(120, 36)) as pilot:
        state = canvas.controller.state
        await _until(pilot, lambda: state.history_recording is True)

        await pilot.press(
            "comma", *_TO_REFRESH.split(), "down", "left", "left", "enter"
        )

        assert state.history_recording is False


async def test_a_shorter_history_leaves_the_history_page_right() -> None:
    day = 86_400
    now = int(time.time())
    events = [
        HistoryEvent(at=now - 200 * day, kind="arrived", subject="old.iso"),
        HistoryEvent(at=now - 2 * day, kind="arrived", subject="recent.iso"),
    ]
    path = history_path(HOST)
    path.parent.mkdir(parents=True)
    path.write_text(history_store._encode(RecordedHistory(events=events)))
    # Left three days ago: the recent arrival is new, the old one is not.
    left = now - 3 * day
    history_store.note_visit(HOST, Visit(left, left, left))
    client = library_client()
    canvas = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=0.05
    )

    def line(name: str) -> str:
        rows = screen(canvas.shell).split("\n")
        return next((row for row in rows if name in row), "")

    async with canvas.run_test(size=(120, 36)) as pilot:
        await _until(
            pilot, lambda: canvas.controller.state.history_seen is not None
        )
        await pilot.press("5")
        await _until(pilot, lambda: bool(line("old.iso")))
        assert "new" in line("recent.iso").split()
        # The cursor on what the shorter history no longer holds.
        await pilot.press("down", "down")
        # A reading of the second the file dates to would not be written.
        await pilot.pause(1.1)

        await pilot.press(
            "comma", *_TO_REFRESH.split(), "down", "left", "enter"
        )
        await _until(
            pilot,
            lambda: canvas.shell.stage.window is None and not line("old.iso"),
        )

        kept = [event.subject for event in load_history(path).events]
        assert kept == ["recent.iso"]
        assert "new" in line("recent.iso").split()


async def test_no_peer_is_read_while_peers_by_country_is_off() -> None:
    save_tui_preferences(TuiPreferences(peers_by_country=False))
    client = library_client()
    canvas = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=0.05
    )

    def peers_read() -> int:
        return sum(name == "sync_torrent_peers" for name, *_ in client.calls)

    async with canvas.run_test(size=(120, 36)) as pilot:
        await _until(pilot, lambda: client.sync_maindata_calls > 4)
        assert peers_read() == 0

        await pilot.press(*_PILOT_SWITCH_PEERS)

        await _until(pilot, lambda: peers_read() > 0)


def _click(shell: Shell, said: str) -> None:
    lines = screen(shell).split("\n")
    row = next(row for row, line in enumerate(lines) if said in line)
    shell.press(lines[row].index(said), row)


@pytest.mark.parametrize("leaving", ["escape", "Cancel"])
def test_a_theme_is_tried_at_once_and_given_back_on_leaving(
    leaving: str,
) -> None:
    shell, _, _ = _listening_shell()
    before = shell.stage.palette.name

    _press(shell, ", right")
    assert shell.stage.palette.name != before
    if leaving == "escape":
        shell.press_key(leaving)
    else:
        _click(shell, leaving)

    assert shell.stage.window is None
    assert shell.stage.palette.name == before
    assert not tui_preferences_path().exists()


def test_the_theme_kept_by_done_is_saved() -> None:
    shell, _, _ = _listening_shell()

    _press(shell, ", right")
    tried = shell.stage.palette.name
    _press(shell, "enter")

    assert shell.stage.palette.name == tried
    assert load_tui_preferences() == TuiPreferences(theme=tried)


def test_ctrl_r_undoes_no_setting() -> None:
    shell, retimed, _ = _listening_shell()
    # Another theme, first page and refresh.
    _press(shell, ", right down down right down right enter")
    theme = shell.stage.palette.name

    for number in range(1, len(shell.pages) + 1):
        _press(shell, f"{number} ctrl+r")
        assert shell.current == number - 1

    assert load_tui_preferences() == TuiPreferences(
        theme=theme, open_on="torrents", refresh_seconds=10
    )
    assert (shell.stage.palette.name, shell.stage.interval) == (theme, 10.0)
    assert retimed == [10.0]


def test_ctrl_r_leaves_the_open_settings_as_they_are() -> None:
    shell, _, _ = _listening_shell()
    _press(shell, f", right {_TO_REFRESH} right")
    before = screen(shell)

    shell.press_key("ctrl+r")

    assert screen(shell) == before
    assert isinstance(shell.stage.window, SettingsWindow)


@pytest.mark.parametrize("moves", [True, False], ids=["moving", "still"])
def test_motion_holds_the_page_on_screen_still_at_once(moves: bool) -> None:
    shell, _, _ = _listening_shell()

    _press(shell, ", down" + ("" if moves else " space") + " enter")
    wait(shell, 20)
    before = screen(shell)
    wait(shell, 5)

    # The globe drifts for as long as something may move.
    assert (screen(shell) != before) is moves
    kept = load_tui_preferences()
    assert kept == TuiPreferences(motion=None if moves else False)


@pytest.mark.parametrize(
    ("kept", "asked", "still"),
    [
        (None, False, False),
        (None, True, True),
        (False, False, True),
        (True, True, False),
    ],
)
def test_the_motion_chosen_comes_before_what_the_terminal_asks(
    kept: bool | None, asked: bool, still: bool
) -> None:
    save_tui_preferences(TuiPreferences(motion=kept))

    assert shell_on(library_client(), calm=asked).stage.calm is still


def test_settings_announce_that_tab_walks_the_fields() -> None:
    shell = shell_on(library_client())
    shell.press_key(",")

    assert "tab/shift tab Field" in screen(shell).split("\n")[-1]


@pytest.mark.parametrize("label", ["Motion", "Peers by Country"])
def test_the_name_of_a_switch_left_on_is_in_full_ink(label: str) -> None:
    shell = shell_on(library_client())
    shell.press_key(",")

    def ink() -> object:
        lines = screen(shell).split("\n")
        y = next(y for y, line in enumerate(lines) if f"{label}  " in line)
        return shell.draw(120, 36).rows[y][lines[y].index(label)].ink

    assert ink() == shell.stage.palette.text
    _press(shell, "tab " * (1 if label == "Motion" else 5) + "space tab")
    assert ink() == shell.stage.palette.soft


def test_settings_have_the_one_button_and_the_footer_says_esc() -> None:
    shell = shell_on(library_client())
    shell.press_key(",")

    *window, footer = screen(shell).split("\n")

    assert any("Done" in line for line in window)
    assert not any("Cancel" in line for line in window)
    assert "esc Cancel" in footer


def _entry_line(shell: Shell) -> str:
    lines = screen(shell).split("\n")
    return next(line for line in lines if "Instances…" in line)


def _settings_with_entry() -> tuple[Shell, list[None]]:
    looked: list[None] = []
    shell = shell_on(library_client(), look=lambda: looked.append(None))
    shell.press_key(",")
    return shell, looked


def test_settings_end_on_the_instances_and_the_key_that_opens_them() -> None:
    shell, _looked = _settings_with_entry()

    said = screen(shell)

    assert said.index("Peers by Country") < said.index("Instances…")
    assert re.search(r"Instances… +o +│", _entry_line(shell))


@pytest.mark.parametrize("way", ["o", "up enter", "click"])
def test_the_instances_open_from_the_settings(way: str) -> None:
    shell, looked = _settings_with_entry()

    if way == "click":
        _click(shell, "Instances…")
    else:
        _press(shell, way)

    assert isinstance(shell.stage.window, InstancesWindow)
    assert looked == [None]


def test_the_footer_says_what_enter_does_on_the_instances() -> None:
    shell, _looked = _settings_with_entry()
    assert "enter Done" in screen(shell).split("\n")[-1]

    shell.press_key("up")

    footer = screen(shell).split("\n")[-1]
    assert "enter Open" in footer and "enter Done" not in footer


def test_what_was_chosen_is_kept_when_leaving_for_the_instances() -> None:
    shell, retimed, chosen = _listening_shell()
    _press(shell, _CHANGES)

    shell.press_key("o")

    assert isinstance(shell.stage.window, InstancesWindow)
    assert (retimed, chosen) == ([10.0], [True])
    assert load_tui_preferences().refresh_seconds == 10


def test_settings_that_cannot_be_written_stay_before_the_instances(
    settings_home: Path,
) -> None:
    (settings_home / "qbit-ops").write_text("a file where a folder goes")
    shell, retimed, chosen = _listening_shell()

    _press(shell, f"{_CHANGES} o")

    assert (retimed, chosen) == ([], [])
    assert isinstance(shell.stage.window, SettingsWindow)


def _offered(shell: Shell) -> list[str]:
    """Every value of "Open On", as the arrow goes round them."""
    _press(shell, ", down down")
    offered: list[str] = []
    while True:
        found = re.search(r"Open On\s+‹ (\w+) ›", screen(shell))
        assert found is not None
        if found.group(1) in offered:
            break
        offered.append(found.group(1))
        shell.press_key("right")
    shell.press_key("escape")
    return offered


def test_open_on_offers_every_page_as_the_tabs_list_them() -> None:
    shell = shell_on(library_client())
    titles = [page.title for page in shell.pages]

    assert titles == [
        "Overview",
        "Torrents",
        "Trackers",
        "Space",
        "History",
    ]
    assert _offered(shell) == titles


@pytest.mark.parametrize(
    ("way", "title"),
    [
        ("2 enter", "Torrents"),
        ("3", "Trackers"),
        ("4", "Space"),
        ("5", "History"),
    ],
    ids=["torrent", "trackers", "space", "history"],
)
def test_the_settings_opened_over_a_page_are_for_it_too(
    way: str, title: str
) -> None:
    shell, retimed, _ = _listening_shell()
    _press(shell, way)
    wait(shell, 1)
    page, keys = shell.page, screen(shell).split("\n")[-1]

    # Motion off, then Open On: this very page.
    _press(shell, ", down space down")
    for _ in shell.pages:
        if f"‹ {title} ›" in screen(shell):
            break
        shell.press_key("right")
    assert f"‹ {title} ›" in screen(shell)
    # Refresh Every, one step up.
    _press(shell, "down right enter")
    wait(shell, 10)

    assert shell.stage.window is None
    assert shell.page is page
    assert screen(shell).split("\n")[-1] == keys
    assert shell.stage.calm is True
    assert retimed == [10.0]
    again = shell_on(library_client())
    assert again.page.title == title and again.page.shown
    assert again.stage.calm is True


def test_the_tui_opens_on_the_page_kept() -> None:
    shell = shell_on(library_client())

    _press(shell, ", down down right enter")

    assert load_tui_preferences() == TuiPreferences(open_on="torrents")
    # The page on screen stays: the choice is for the next start.
    assert shell.page.title == "Overview"
    assert shell_on(library_client()).page.title == "Torrents"


@pytest.mark.parametrize(
    ("written", "opened"),
    [
        ('" Torrents "', "Torrents"),
        ('"nowhere"', "Overview"),
        ('["torrents"]', "Overview"),
        ("3", "Overview"),
        ("null", "Overview"),
    ],
)
def test_a_page_that_cannot_be_opened_leaves_the_other_settings(
    written: str, opened: str
) -> None:
    path = tui_preferences_path()
    path.parent.mkdir(parents=True)
    text = f'{{"open_on": {written}, "motion": "no", "refresh_seconds": 2}}'
    path.write_text(text)

    shell = shell_on(library_client())
    assert shell.page.title == opened
    assert shell.stage.calm is False
    assert load_tui_preferences().refresh_seconds == 2
    _press(shell, ", enter")

    assert path.read_text() == text


# -- The panel of a country ---------------------------------------------------

#: One client and one source per torrent, the source given by its flags.
_SHARES = (
    ("qBittorrent", ""),
    ("Transmission", "D H"),
    ("Deluge", "X"),
    ("rTorrent", "U L"),
    ("BiglyBT", "I E"),
    ("Tixati", ""),
)


def _country_shell(*, moving: bool = True) -> Shell:
    """France alone, on six torrents: torrent n has 7 - n peers, each at
    n KB/s, sent when n is odd and received when it is even."""
    client = library_client(
        torrents=[
            torrent(number, state="uploading", upspeed=1000, num_leechs=1)
            for number in range(1, 7)
        ]
    )
    client.peers_by_hash = {}
    for number, (name, flags) in enumerate(_SHARES, start=1):
        rate = number * 1024 if moving else 0
        peer = {
            "country_code": "fr",
            "client": f"{name}/1.0",
            "flags": flags,
            "up_speed": rate if number % 2 else 0,
            "dl_speed": 0 if number % 2 else rate,
        }
        client.peers_by_hash[f"{number:040x}"] = [peer] * (7 - number)
    shell = shell_on(client)
    shell.press_key("down")
    wait(shell, 1)
    return shell


def _under(shown: str, title: str, rows: int) -> list[str]:
    """The lines of the right column under `title` and its blank line."""
    lines = shown.split("\n")
    top = next(k for k, line in enumerate(lines) if title in line)
    return [line.strip() for line in lines[top + 2 : top + 2 + rows]]


def _shares(shown: str, title: str) -> list[tuple[str, int]]:
    found = (
        re.fullmatch(r"(.*?)\s+[━╾─]+\s+(\d+)", line)
        for line in _under(shown, title, 5)
    )
    return [(row[1], int(row[2])) for row in found if row]


@pytest.mark.parametrize("size", [(120, 36), (160, 45), (240, 60)])
def test_the_panel_of_a_country_says_what_moves_and_who(
    size: tuple[int, int],
) -> None:
    shell = _country_shell()

    width, _ = size
    column = width - 2 - (26 + min(14, (width - 120) // 6))
    shown = "\n".join(
        line[column:] for line in screen(shell, *size).split("\n")
    )

    assert "21 peers, 6 torrents" in shown
    # The four torrents with the highest rates, the strongest direction.
    assert [line.split() for line in _under(shown, "Moving Now", 4)] == [
        ["example-3.iso", "12", "K"],
        ["example-4.iso", "12", "K"],
        ["example-2.iso", "10", "K"],
        ["example-5.iso", "10", "K"],
    ]
    assert _shares(shown, "Clients") == [
        ("qBittorrent", 6),
        ("Transmission", 5),
        ("Deluge", 4),
        ("rTorrent", 3),
        ("Other", 3),
    ]
    # Every source is counted, local discovery among them.
    assert _shares(shown, "How They Found You") == [
        ("Tracker/Other", 7),
        ("DHT", 5),
        ("Peer Exchange", 4),
        ("Local Discovery", 3),
        ("Incoming", 2),
    ]


def test_a_country_with_nothing_moving_still_says_who() -> None:
    shell = _country_shell(moving=False)

    shown = _right_column(shell)

    assert "Nothing moving" in shown and "Moving Now" not in shown
    assert _shares(shown, "Clients")[0] == ("qBittorrent", 6)


def _exchanging(*hosts: tuple[str, ...], clients: int = 1) -> FakeQbitClient:
    """Torrents exchanged with France, each on the trackers of `hosts`, and
    one on another tracker with nobody there."""
    client = library_client(
        torrents=[
            torrent(number, state="uploading", upspeed=1000, num_leechs=1)
            for number in range(1, len(hosts) + 1)
        ]
        + [torrent(99)]
    )
    client.peers_by_hash = {}
    for number, each in enumerate([*hosts, ("elsewhere.example",)], start=1):
        torrent_hash = client.torrents[number - 1]["hash"]
        client.trackers_by_hash[torrent_hash] = [
            {"url": f"https://{host}/announce", "status": 2, "msg": ""}
            for host in each
        ]
    for number in range(1, len(hosts) + 1):
        client.peers_by_hash[f"{number:040x}"] = _french(1, clients=clients)
    return client


def _french(rate: int, *, clients: int = 1) -> list[dict[str, Any]]:
    return [
        {
            "country_code": "fr",
            "client": f"client{number}/1.0",
            "up_speed": rate * 1024,
            "dl_speed": 0,
        }
        for number in range(clients)
    ]


def _in_france(client: FakeQbitClient) -> Shell:
    shell = shell_on(client)
    controller = shell.stage.controller
    controller.apply_trackers(controller.collect_trackers())
    shell.press_key("down")
    wait(shell, 1)
    return shell


def _parts(shown: str) -> dict[str, int]:
    """The titles of the view of a country, and the row of each."""
    rows = [line.strip() for line in shown.split("\n")]
    titles = ("Moving Now", "Clients", "How They Found You", "Trackers")
    return {
        title: number
        for number, row in enumerate(rows)
        for title in titles
        if row.startswith(title)
    }


def test_a_country_counts_the_torrents_of_each_tracker() -> None:
    both, one = ("a.example", "b.example"), ("b.example",)

    shown = _right_column(_in_france(_exchanging(both, one, one)))

    top = _parts(shown)["Trackers"]
    lines = [line.split() for line in shown.split("\n")]
    assert lines[top] == ["Trackers", "torrents"]
    # That of a torrent nobody there exchanges is not among them.
    assert lines[top + 2 : top + 5] == [
        ["b.example", "3"],
        ["a.example", "1"],
        [],
    ]


def test_one_blank_line_parts_each_thing_said_of_a_country() -> None:
    shown = _right_column(_in_france(_exchanging(("a.example",), clients=2)))

    rows = [line.strip() for line in shown.split("\n")]
    parts = _parts(shown)
    assert len(parts) == 4
    for title, top in parts.items():
        assert rows[top - 1] == rows[top + 1] == "", title
        assert title == "Moving Now" or rows[top - 2], title


@pytest.mark.parametrize(
    ("height", "said"),
    [
        (36, []),
        # "+4 more" alone would say nothing.
        (38, []),
        (39, ["host1.example 4", "+3 more"]),
        (40, ["host1.example 4", "host2.example 3", "+2 more"]),
    ],
)
def test_the_trackers_of_a_country_take_the_lines_left(
    height: int, said: list[str]
) -> None:
    hosts = [f"host{number}.example" for number in range(1, 5)]
    client = _exchanging(*(tuple(hosts[:count]) for count in (4, 3, 2, 1)))
    sources = ["", "H", "X", "L", "I"]
    client.peers_by_hash[f"{1:040x}"] = [
        {**peer, "flags": flag}
        for peer, flag in zip(_french(1, clients=5), sources, strict=True)
    ]

    shell = _in_france(client)
    lines = screen(shell, 120, height).split("\n")

    shown = [" ".join(line[92:].split()) for line in lines[:-2]]
    assert ("Trackers torrents" in shown) is bool(said)
    if said:
        top = shown.index("Trackers torrents")
        assert shown[top + 2 : top + 2 + len(said)] == said


def test_what_is_said_of_a_country_holds_still_over_the_readings() -> None:
    hosts = [("a.example",)] * 4
    client = _exchanging(*hosts, clients=3)
    shell = _in_france(client)
    before = _parts(_right_column(shell))

    # Torrents stop and clients leave, then come back.
    for moving, clients in ((1, 3), (0, 1), (2, 2), (4, 3)):
        for number in range(1, 5):
            client.peers_by_hash[f"{number:040x}"] = _french(
                int(number <= moving), clients=clients
            )
        read_again(shell)
        wait(shell, 1)
        assert _parts(_right_column(shell)) == before, (moving, clients)

    # Another country, or this one chosen again: as tall as it is now.
    client.peers_by_hash[f"{1:040x}"] = _french(1)
    for number in range(2, 5):
        del client.peers_by_hash[f"{number:040x}"]
    read_again(shell)
    shell.press_key("escape")
    wait(shell, 1)
    shell.press_key("down")
    wait(shell, 1)
    assert _parts(_right_column(shell))["Clients"] == before["Clients"] - 3


def test_a_country_is_read_once_per_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def read(country: Any, sources: Any) -> Any:
        calls.append(country.code)
        return read_country(country, sources)

    monkeypatch.setattr(overview, "read_country", read)
    shell = _in_france(_exchanging(("a.example",)))
    for _ in range(3):
        wait(shell, 0.1)
        screen(shell)
    assert calls == ["FR"]

    read_again(shell)
    wait(shell, 0.1)
    screen(shell)

    assert calls == ["FR", "FR"]


@pytest.mark.parametrize(
    ("clients", "rows"),
    [
        (("a", "b", "c", "d", "e"), "a b c d e"),
        (("a", "b", "c", "d", "e", "f"), "a b c d Other"),
        (("Other", "a", "b"), "a b Other"),
        (("a", "Other", "b", "c", "d", "e"), "a b c d Other"),
        (("", "a"), "Unknown a"),
        ((), ""),
    ],
)
def test_the_clients_fit_five_lines_and_count_every_peer(
    clients: tuple[str, ...], rows: str
) -> None:
    groups = [
        PeerGroup(name, len(clients) - number, 1, 0, 0)
        for number, name in enumerate(clients)
    ]

    shown = client_rows(groups)

    assert " ".join(name for name, _ in shown) == rows
    assert sum(count for _, count in shown) == sum(g.peers for g in groups)


# -- The peers of a country ---------------------------------------------------

#: Addresses kept for documentation: none may be read back from anywhere.
ADDRESSES = ("203.0.113.41", "198.51.100.23", "2001:db8::41")


def _french_client(*peers: tuple[str, int, int]) -> Any:
    """Every peer of torrent 4 in France, as (client, up, down)."""
    client = library_client()
    client.peers_by_hash = {
        f"{4:040x}": [
            {
                "ip": ADDRESSES[number % len(ADDRESSES)],
                "country_code": "fr",
                "client": name,
                "up_speed": up,
                "dl_speed": down,
            }
            for number, (name, up, down) in enumerate(peers)
        ]
    }
    return client


def _cells(shown: str, name: str) -> list[str]:
    """What stands after `name` on its line of the window, column by column."""
    line = next(line for line in shown.split("\n") if name in line)
    return re.split(r"\s{2,}", line.split(name)[1].split("│")[0].strip())


@pytest.mark.parametrize("size", [(120, 36), (200, 50)])
def test_enter_lists_the_peers_of_the_chosen_country_one_a_line(
    size: tuple[int, int],
) -> None:
    client = _french_client(
        ("qBittorrent/5.1.0", 0, 0),
        ("Transmission 4.0.6", 0, 51_200),
        ("qBittorrent/4.6.0", 204_800, 1_024),
        ("", 0, 0),
    )
    extras: list[dict[str, Any]] = [
        {"progress": 0.999, "flags": "D H"},
        {"progress": 1, "flags": "I"},
        {"progress": 0.25},
        {},
    ]
    for peer, extra in zip(
        client.peers_by_hash[f"{4:040x}"], extras, strict=True
    ):
        peer.update(extra)
    shell = shell_on(client)
    shell.press_key("down")
    assert re.search(r"enter\s+Its Peers", screen(shell, *size))

    shell.press_key("enter")
    shown = screen(shell, *size)

    assert "Peers in France" in shown and "4 connected" in shown
    assert _cells(shown, "Has") == ["Found By", "Speed"]
    # The window alone: a wide screen still shows the panel beside it.
    left = (size[0] - 100) // 2
    window = [line[left : left + 100] for line in shown.split("\n")]
    assert [_peer_cells(line) for line in window if "example-4" in line] == [
        ["qBittorrent", "25%", "Tracker/Other", "↑", "200", "K"],
        ["Transmission", "100%", "Incoming", "↓", "50", "K"],
        # Nothing moves: no rate is written. A share not told is not 0.
        ["Unknown", "?", "Tracker/Other"],
        ["qBittorrent", "99%", "DHT"],
    ]
    shell.press_key("enter")
    assert shell.stage.window is None


def _peer_cells(line: str) -> list[str]:
    """A line of the window without its border and the torrent's name."""
    client, rest = line.strip("│ ").split("example-4.iso")
    has, *others = re.split(r"\s{2,}", rest.strip())
    return [client.strip(), has, others[0], *" ".join(others[1:]).split()]


def test_no_address_of_a_peer_is_shown_or_kept() -> None:
    client = _french_client(
        ("qBittorrent/5.1.0", 100_000, 0),
        (ADDRESSES[1], 1_000, 0),
        (f"client {ADDRESSES[0]}", 500, 0),
    )
    shell = shell_on(client)
    controller = shell.stage.controller
    _press(shell, "down enter")
    assert "Peers in France" in screen(shell)

    def said() -> str:
        return screen(shell) + repr(controller.state)

    listed = said()
    client.peers_error = ConnectionError(f"no answer from {ADDRESSES[0]}")
    with pytest.raises(ConnectionError):
        controller.collect_peer_traffic()
    controller.apply_peer_failure()

    assert "Peers could not be read" in screen(shell)
    for address in ADDRESSES:
        assert address not in listed + said()


#: Thirty clients, each slower than the one before it.
_THIRTY = [f"Client {a}{b}" for a in "ABC" for b in "ABCDEFGHIJ"]


def _thirty_peers_shell() -> Shell:
    peers = [(name, 99_000 - 1000 * k, 0) for k, name in enumerate(_THIRTY)]
    shell = shell_on(_french_client(*peers))
    _press(shell, "down enter")
    # Drawn once, as the app does: the window then knows how many lines fit.
    screen(shell)
    return shell


def test_more_peers_than_the_window_holds_are_scrolled() -> None:
    shell = _thirty_peers_shell()

    shown = screen(shell)
    assert "1 to 14 of 30" in shown and re.search(r"↑↓\s+Scroll", shown)
    assert _THIRTY[13] in shown and _THIRTY[14] not in shown
    assert "1 to 19 of 30" in screen(shell, 160, 46)
    for keys, said in (
        ("up", "1 to 14"),
        ("down down", "3 to 16"),
        ("pagedown", "13 to 26"),
        ("pagedown pagedown", "17 to 30"),
        ("up", "16 to 29"),
        ("pageup", "6 to 19"),
    ):
        # A key held down is read several times between two images.
        _press(shell, keys)
        assert f"{said} of 30" in screen(shell), keys
    shell.press_key("escape")
    assert shell.stage.window is None


def test_a_refresh_leaves_the_list_of_peers_where_it_was() -> None:
    shell = _thirty_peers_shell()
    controller = shell.stage.controller
    _press(shell, "pagedown")
    assert "11 to 24 of 30" in screen(shell)

    read_again(shell)
    assert "11 to 24 of 30" in screen(shell)
    controller.apply_peer_failure()
    assert "Peers could not be read" in screen(shell)
    assert "Scroll" not in screen(shell)
    shell.press_key("down")
    read_again(shell)

    assert "11 to 24 of 30" in screen(shell)


def test_peers_that_all_fit_announce_no_scroll() -> None:
    shell = shell_on(_french_client(*[(name, 0, 0) for name in _THIRTY[:14]]))
    _press(shell, "down enter down")

    shown = screen(shell)

    assert "14 connected" in shown and _THIRTY[13] in shown
    assert "Scroll" not in shown and " of 14" not in shown


# -- Statistics ---------------------------------------------------------------


_QUEUE: dict[str, Any] = {
    "queueing_enabled": True,
    "max_active_downloads": 5,
    "max_active_uploads": 20,
}


def _statistics(client: Any) -> str:
    shell = shell_on(client)
    shell.press_key("i")
    wait(shell, 0.1)
    return screen(shell)


def _said(shown: str, label: str) -> str:
    """What stands after `label` on its line, up to the next column."""
    line = next(line for line in shown.split("\n") if label in line)
    said = line.split(label)[1].split("│")[0].strip()
    return re.split(r" {3,}", said)[0]


def test_statistics_tells_how_the_instance_is_set_up() -> None:
    client = library_client(
        alt_speed_limits=True,
        queueing=True,
        download_rate_limit=2**20,
        upload_rate_limit=0,
    )
    client.preferences.update(_QUEUE)
    client.engine_load = {
        "queued_tracker_announces": 7,
        "request_latency": 4200,
    }

    shown = _statistics(client)

    assert _said(shown, "Alternative Limits") == "On"
    assert _said(shown, "Upload Limit") == "Unlimited"
    assert _said(shown, "Download Limit") == "1.0 MiB/s"
    assert _said(shown, "Queueing") == "5 down, 20 up"
    assert _said(shown, "Tracker Announces Queued") == "7"
    assert _said(shown, "Disk Read Latency") == "4.2 ms"
    assert "Done" in shown


@pytest.mark.parametrize(
    ("listed", "said"),
    [
        ((None, None), "unknown"),
        ((0, 0), "nothing"),
        ((0, 3 * 2**20), "3.0 MiB"),
    ],
    ids=["not listed", "none wasted", "wasted"],
)
def test_statistics_always_says_what_was_wasted(
    listed: tuple[int | None, int | None], said: str
) -> None:
    torrents = [
        torrent(number, **({} if count is None else {"total_wasted": count}))
        for number, count in enumerate(listed, start=1)
    ]

    shown = _statistics(library_client(torrents=torrents))

    assert moved(shown, "Torrents You Have")[3] == said


def test_statistics_shows_no_load_that_is_not_reported() -> None:
    shown = _statistics(library_client())

    assert "Announces" not in shown and "Latency" not in shown


#: The sizes the window is laid out for: narrow, short, low, then whole.
_SIZES = [(80, 24), (80, 40), (120, 30), (120, 34), (120, 37), (200, 60)]


def _full_statistics(size: tuple[int, int], **fields: Any) -> str:
    """Every group filled, with figures as wide as they get."""
    gib = 2**30
    held = [
        torrent(
            number,
            category=f"category-{number}",
            tags=f"tag-{number}, kept",
            size=1000 * gib,
            uploaded=999 * gib,
            downloaded=1000 * gib,
            total_wasted=123 * gib,
            seeding_time=86400 * 1234,
        )
        for number in range(1, 9)
    ]
    settings = {
        "torrents": held,
        "all_time_uploaded": 1001 * gib,
        "all_time_downloaded": 1002 * gib,
        **fields,
    }
    client = library_client(**settings)
    client.preferences.update(_QUEUE | {"max_active_downloads": -1})
    client.engine_load = {
        "queued_tracker_announces": 1234,
        "request_latency": 4200,
    }
    return _sized(shell_on(client), *size)


@pytest.mark.parametrize("size", _SIZES)
def test_statistics_keeps_the_library_at_every_size(
    size: tuple[int, int],
) -> None:
    shown = _full_statistics(size)

    assert figures(shown) == {
        "Torrents": "8",
        "Size": "7.8 TiB",
        "Average": "1000.0 GiB",
        "Largest": "1000.0 GiB",
        "Median Seeding": "1\u00a0234 days",
    }
    have = moved(shown, "Torrents You Have")
    assert have == ["7.8 TiB", "7.8 TiB", "1.00", "984.0 GiB"]
    whole = "Deleted Ones Included"
    ever = moved(shown, whole if size[0] > 100 else "With Deleted Ones")
    assert ever == ["1001.0 GiB", "1002.0 GiB", "3.00"]
    # The others of each make up a line of their own.
    assert 5 <= len(_box(shown, "Categories")) <= 6
    assert _box(shown, "Categories")[-1].startswith(("3 others", "4 others"))
    assert _tag_rows(shown)[-1] == ("No tag", "0")
    lines = shown.split("\n")
    foot = max(n for n, line in enumerate(lines) if "╰───" in line)
    assert foot <= size[1] - 3


@pytest.mark.parametrize("size", [each for each in _SIZES if each[1] > 30])
def test_statistics_adds_the_instance_where_it_has_the_room(
    size: tuple[int, int],
) -> None:
    shown = _full_statistics(size)

    assert _said(shown, "Queueing") == "no limit down, 20 up"
    assert _said(shown, "Tracker Announces Queued") == "1\u00a0234"
    assert _said(shown, "Disk Read Latency") == "4.2 ms"
    assert _said(shown, "Upload Limit") == "Unlimited"
    assert "Done" in shown.split("╭")[-1]


def test_a_low_window_leaves_the_instance_out() -> None:
    assert "Queueing" not in _full_statistics((120, 30))


def test_statistics_names_its_scope_and_spaces_its_groups() -> None:
    lines = _statistics(library_client()).split("\n")

    def row(label: str) -> int:
        return next(n for n, line in enumerate(lines) if label in line)

    title = row("Statistics")
    assert "Whole library" in lines[title + 1]
    # A blank line above each, not the foot of the box before it.
    for name in ("Traffic", "Categories", "Instance"):
        at = lines[row(name)].index(name)
        assert lines[row(name) - 1][at : at + 7] == " " * 7


def test_the_categories_and_the_tags_are_two_boxes_of_one_height() -> None:
    client = _tagged("a-tag, other", "a-tag", "")
    for one, category in zip(client.torrents, ("iso", "a", "iso"), strict=True):
        one["category"] = category

    shown = _sized(shell_on(client), 120, 37)

    title = next(line for line in shown.split("\n") if "Categories" in line)
    categories, tags = _box(shown, "Categories"), _box(shown, "Tags")
    assert "Tags" in title
    assert len(categories) == len(tags) == 3 and categories[-1] == ""
    assert len({len(_bar(row)[0]) for row in [*tags, *categories[:2]]}) == 1


def test_statistics_sizes_each_category() -> None:
    held = [("iso", 3), ("books", 1), ("", 2), ("iso", 2), ("", 1)]
    torrents = [
        torrent(number, category=category, size=gib * 2**30)
        for number, (category, gib) in enumerate(held, start=1)
    ]

    shown = _statistics(library_client(torrents=torrents))

    rows = [
        re.fullmatch(r"(.*?)\s+[━╾─]+\s+(.+)", line)
        for line in _box(shown, "Categories")
    ]
    assert [(row[1], row[2]) for row in rows if row] == [
        ("iso", "5.0 GiB"),
        ("none", "3.0 GiB"),
        ("books", "1.0 GiB"),
    ]


def test_an_empty_library_still_tells_how_the_instance_is_set_up() -> None:
    client = library_client(torrents=[])
    client.preferences.update(_QUEUE)

    shown = _statistics(client)

    assert "No torrent" in shown
    assert _said(shown, "Queueing") == "5 down, 20 up"


@pytest.mark.parametrize(
    ("preferences", "said"),
    [
        (_QUEUE, "5 down, 20 up"),
        (_QUEUE | {"queueing_enabled": False}, "Off"),
        (_QUEUE | {"max_active_downloads": -1}, "no limit down, 20 up"),
        (_QUEUE | {"max_active_uploads": 0}, "5 down, 0 up"),
        ({}, "unknown"),
        ({"queueing_enabled": True, "max_active_uploads": 20}, "unknown"),
        (_QUEUE | {"max_active_uploads": "many"}, "unknown"),
        (_QUEUE | {"queueing_enabled": "yes"}, "unknown"),
    ],
    ids=[
        "counts",
        "off",
        "no limit",
        "none at once",
        "not listed",
        "one missing",
        "not a number",
        "not a switch",
    ],
)
def test_statistics_says_how_many_torrents_the_queue_runs(
    preferences: dict[str, Any], said: str
) -> None:
    client = library_client()
    client.preferences.update(preferences)

    assert _said(_statistics(client), "Queueing") == said


def test_a_queue_that_cannot_be_read_is_unknown() -> None:
    client = library_client()
    client.transfer_settings_error = RuntimeError("UNMISTAKABLE-refused")

    shown = _statistics(client)

    assert _said(shown, "Queueing") == "unknown"
    assert "UNMISTAKABLE" not in shown


def test_the_queue_is_read_once_while_the_window_stays() -> None:
    client = library_client()
    client.preferences.update(_QUEUE)
    shell = shell_on(client)
    reads = client.calls
    before = sum(call[0] == "app_preferences" for call in reads)
    shell.press_key("i")

    wait(shell, 3)

    assert sum(call[0] == "app_preferences" for call in reads) == before + 1


# -- the tags of Statistics ---------------------------------------------------


def _tagged(*tags: str, **fields: Any) -> Any:
    """A library of one torrent for each of `tags`."""
    torrents = [
        torrent(number, tags=each) for number, each in enumerate(tags, start=1)
    ]
    return library_client(torrents=torrents, **fields)


#: Six tags: `Beta` and `alpha` are tied, as are `iso` and `seed`.
_SIX_TAGS = (
    "linux, seed, iso, zeta",
    "linux, seed, iso, Beta",
    "linux, seed, iso, alpha",
    "linux, seed, iso, Beta",
    "linux, alpha",
    "linux",
    "",
    "",
)


def _sized(shell: Shell, width: int, height: int) -> str:
    shell.press_key("i")
    wait(shell, 0.1)
    return screen(shell, width, height)


def _box(shown: str, title: str) -> list[str]:
    """What the box under `title` holds, a line each. None without it."""
    lines = shown.split("\n")
    titled = (n for n, line in enumerate(lines) if f" {title} " in line)
    top = next(titled, None)
    if top is None:
        return []
    edge = lines[top].index(title) - 1
    held = []
    for line in lines[top + 2 :]:
        if line[edge] != "│":
            break
        held.append(line[edge + 1 :].split("│")[0].strip())
    return held


def _tag_rows(shown: str) -> list[tuple[str, str]]:
    """Each line of the tags as its name and its figure, without its bar."""
    rows = []
    for line in _box(shown, "Tags"):
        found = re.fullmatch(r"(.*?)\s+[━╾─]+\s+(\d+)", line)
        rows.append((found[1], found[2]) if found else (line, ""))
    return rows


def _bar(line: str) -> re.Match[str]:
    """The bar of a line of figures."""
    found = re.search(r"[━╾─]+", line)
    assert found, line
    return found


def test_statistics_counts_the_torrents_of_the_most_carried_tags() -> None:
    shown = _sized(shell_on(_tagged(*_SIX_TAGS)), 120, 40)

    assert _tag_rows(shown) == [
        ("linux", "6"),
        ("iso", "4"),
        ("seed", "4"),
        ("alpha", "2"),
        ("and 2 more", ""),
        ("No tag", "2"),
    ]


def test_statistics_counts_four_tags_without_others() -> None:
    client = _tagged("d, c", "b", "a, d")

    shown = _sized(shell_on(client), 120, 36)

    assert _tag_rows(shown) == [
        ("d", "2"),
        ("a", "1"),
        ("b", "1"),
        ("c", "1"),
        ("No tag", "0"),
    ]


def test_the_bar_of_a_tag_is_read_on_all_the_torrents() -> None:
    client = _tagged("all, half", "all, half", "all", "all")

    shown = _sized(shell_on(client), 120, 40)

    every, half, none = (_bar(line)[0] for line in _box(shown, "Tags"))
    assert every == "━" * len(every)
    assert abs(half.count("━") - len(half) / 2) <= 1
    assert none == "─" * len(none)


def test_the_library_is_counted_once_per_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counted: list[int] = []

    def count(torrents: Sequence[Any], **fields: Any) -> Any:
        counted.append(len(torrents))
        return aggregate_library_stats(torrents, **fields)

    monkeypatch.setattr(statistics, "aggregate_library_stats", count)
    shell = shell_on(library_client(torrents=[torrent(1), torrent(2)]))
    shell.press_key("i")
    for _ in range(3):
        wait(shell, 0.1)
        assert figures(screen(shell))["Torrents"] == "2"
    assert counted == [2]

    shell.stage.controller.refresh()
    wait(shell, 0.1)
    screen(shell)

    assert counted == [2, 2]


def test_a_long_name_leaves_its_bar_where_the_others_start() -> None:
    carried = "seed-forever, freeleech, a-very-long-tag-name"
    torrents = [torrent(1, tags=carried, category="a-very-long-category")]

    shown = _sized(shell_on(library_client(torrents=torrents)), 120, 40)

    names = [name for name, _ in _tag_rows(shown)]
    assert names == ["a-very-long…", "freeleech", "seed-forever", "No tag"]
    bars = {_bar(line).span() for line in _box(shown, "Tags")}
    assert len(bars) == 1
    assert _box(shown, "Categories")[0].startswith("a-very-long… ")


def test_without_a_tag_the_categories_have_the_room_of_both() -> None:
    torrents = [torrent(1, category="a-very-long-category")]

    shown = _sized(shell_on(library_client(torrents=torrents)), 120, 40)

    assert _box(shown, "Categories")[0].startswith("a-very-long-category ")


def test_statistics_shows_no_tags_when_no_torrent_has_one() -> None:
    shown = _sized(shell_on(library_client()), 120, 40)

    assert _box(shown, "Traffic")
    assert "Tags" not in shown and "No tag" not in shown


@pytest.mark.parametrize(
    ("height", "said"),
    [
        (24, ["linux", "iso", "seed", "and 3 more", "No tag"]),
        (25, ["linux", "iso", "seed", "alpha", "and 2 more", "No tag"]),
        (31, ["linux", "iso", "seed", "and 3 more", "No tag"]),
        (34, ["linux", "iso", "seed", "and 3 more", "No tag"]),
        (35, ["linux", "iso", "seed", "alpha", "and 2 more", "No tag"]),
    ],
)
def test_statistics_shows_the_tags_which_fit_and_counts_the_others(
    height: int, said: list[str]
) -> None:
    shown = _sized(shell_on(_tagged(*_SIX_TAGS)), 120, height)

    assert [name for name, _ in _tag_rows(shown)] == said
    lines = shown.split("\n")
    # The window ends above the two lines of the footer.
    foot = max(n for n, line in enumerate(lines) if "╰───" in line)
    assert foot <= height - 3


def test_a_hostile_tag_is_spelled_out() -> None:
    client = _tagged("a\x1b\u202e出版社出版社出版社")

    shown = _sized(shell_on(client), 120, 40)

    assert "\x1b" not in shown and "\u202e" not in shown
    assert _tag_rows(shown)[0][1] == "1"
    hostile, none = _box(shown, "Tags")
    name = hostile.split(" ", 1)[0]
    assert name.startswith("a\\x1b") and name.endswith("…")
    # Wide cells count: the bar starts where the bar under it does.
    starts = {width_of(line[: _bar(line).start()]) for line in (hostile, none)}
    assert len(starts) == 1


def test_the_tags_come_from_the_library_already_read() -> None:
    client = _tagged("linux", "iso")
    shell = shell_on(client)
    before = len(client.calls)

    shown = _sized(shell, 120, 40)
    wait(shell, 3)

    assert _box(shown, "Tags")
    new = [call[0] for call in client.calls[before:]]
    assert [name for name in new if name.startswith("torrents_")] == []

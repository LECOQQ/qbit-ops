"""What the Space page says of the links to the files of its torrents. The
files are real ones, sparse, under a temporary folder."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from qbittorrentapi import APIConnectionError
from typer.testing import CliRunner

from qbit_core.features.hardlinks import (
    HardlinkScan,
    LinkState,
    TorrentLinks,
)
from qbit_core.features.space import MAX_FREE_SPACE_READS
from qbit_ops.cli.app import app
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.pages import space_links
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import Stage, run_now
from qbit_ops.tui.canvas.window import Window
from qbit_ops.tui.canvas.windows.delete import DeleteWindow
from qbit_ops.tui.state import ConnectionState, TuiController
from tests.canvas_library import (
    HOST,
    library_client,
    read_again,
    screen,
    shell_on,
    torrent,
    wait,
)
from tests.support import FakeQbitClient
from tests.test_tui_canvas_space import (
    GIB,
    _fact,
    _figure,
    _page,
    _read,
    _sized,
)
from tests.test_tui_canvas_together import (
    _addition,
    _down,
    _mapped,
    _point,
    _Together,
)

pytestmark = pytest.mark.tui


def _hash(number: int) -> str:
    return f"{number:040x}"


def _file(path: Path, size: int) -> None:
    """Of `size` bytes, none of them written."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        with path.open("wb") as made:
            made.truncate(size)


def _linked(path: Path) -> None:
    """`path` under a second name, outside what qBittorrent saves."""
    other = path.parent.parent / "library" / f"{path.parent.name}-{path.name}"
    other.parent.mkdir(exist_ok=True)
    os.link(path, other)


def _held(
    root: Path,
    number: int,
    gib: float,
    *,
    linked: bool = False,
    at: str = "",
    folder: str = "data",
    **fields: Any,
) -> dict[str, Any]:
    """A torrent of one file, whole on disk at `root`."""
    size = int(gib * GIB)
    path = root / folder / (at or f"example-{number}.iso")
    _file(path, size)
    if linked:
        _linked(path)
    settings = {
        "size": size,
        "completed": size,
        "save_path": str(root / folder),
        "content_path": str(path),
        "state": "stalledUP",
        "num_complete": 71,
    }
    return torrent(number, **{**settings, **fields})


def _pack(root: Path, number: int, *, linked: int) -> dict[str, Any]:
    """A torrent of two files of 4 GiB, `linked` of them linked elsewhere."""
    pack = root / "data" / f"pack-{number}"
    for part in range(2):
        _file(pack / f"part-{part}.iso", 4 * GIB)
        if part < linked:
            _linked(pack / f"part-{part}.iso")
    return torrent(
        number,
        size=8 * GIB,
        completed=8 * GIB,
        save_path=str(root / "data"),
        content_path=str(pack),
        state="stalledUP",
        num_complete=71,
    )


class _Scan:
    """What the application does of the reads of the disk: here and now, or
    when `run` is called if `held`."""

    def __init__(self, *, held: bool = False, busy: bool = False) -> None:
        self.held, self.busy = held, busy
        self.asked: list[tuple[Callable[[], Any], Callable[..., None]]] = []

    def __call__(
        self, work: Callable[[], Any], done: Callable[..., None]
    ) -> bool:
        if self.busy:
            return False
        self.asked.append((work, done))
        if not self.held:
            run_now(work, done)
        return True

    def run(self, number: int) -> None:
        run_now(*self.asked[number])


def _space(
    client: FakeQbitClient, *selected: int, scan: Any = run_now
) -> Shell:
    shell = shell_on(client, scan=scan)
    _read(shell)
    shell.press_key("4")
    shell.draw(120, 36)
    for number in selected:
        shell.stage.controller.toggle_selection(_hash(number))
    _sized(shell)
    return shell


def _of(*torrents: dict[str, Any]) -> FakeQbitClient:
    """Over a full disk, where the first of `torrents` is saved."""
    client = library_client(torrents=list(torrents), free_space=0)
    client.default_save_path = torrents[0]["save_path"]
    return client


def _witness(root: Path) -> dict[str, Any]:
    """A small linked torrent: with no file of two names on a disk, nothing
    says the disk counts them, and its torrents are unknown."""
    return _held(root, 9, 0.001, linked=True)


@pytest.mark.parametrize(
    ("linked", "said"), ((2, "yes"), (1, "partly"), (0, "no"))
)
def test_a_torrent_says_whether_its_files_are_linked(
    linked: int, said: str, tmp_path: Path
) -> None:
    pack = _pack(tmp_path, 1, linked=linked)

    shell = _space(_of(pack, _witness(tmp_path)))

    assert _fact(shell, "Hardlinked") == said


def test_files_that_are_not_found_are_unknown(tmp_path: Path) -> None:
    gone = _held(tmp_path, 1, 4)
    os.remove(gone["content_path"])

    shell = _space(_of(gone))

    assert _fact(shell, "Hardlinked") == "unknown"
    assert _figure(shell, "Deleting frees") == "+ 4.0 GiB"


def test_a_torrent_not_whole_is_unknown(tmp_path: Path) -> None:
    half = _held(tmp_path, 1, 4, linked=True, progress=0.5, state="stalledDL")

    shell = _space(_of(half))

    assert _fact(shell, "Hardlinked") == "unknown"
    assert "hardlinked unknown" in screen(shell, 80, 24)


def test_nothing_is_said_of_links_before_they_are_read(
    tmp_path: Path,
) -> None:
    client = _of(_held(tmp_path, 1, 8, linked=True))

    shell = _space(client, scan=_Scan(held=True))

    assert "Hardlinked" not in screen(shell)


# -- where the files are ------------------------------------------------------


def _elsewhere(root: Path) -> dict[str, Any]:
    """A linked torrent qBittorrent names under a folder which is not here."""
    there = _held(root, 1, 8, linked=True)
    there["save_path"] = "/not-here/data"
    there["content_path"] = "/not-here/data/example-1.iso"
    return there


def test_the_files_are_found_where_the_settings_say(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client = _of(_elsewhere(tmp_path))
    assert _fact(_space(client), "Hardlinked") == "unknown"

    monkeypatch.setenv("QBIT_PATH_MAP", f"/not-here={tmp_path}")

    assert _fact(_space(client), "Hardlinked") == "yes"


def test_a_setting_badly_written_reads_no_file_and_quotes_no_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("QBIT_PATH_MAP", f"/not-here:{tmp_path}")

    shell = _space(_of(_held(tmp_path, 1, 8, linked=True)))

    assert _fact(shell, "Hardlinked") == "unknown"
    notice = shell.stage.notice
    assert notice is not None and not notice.good
    assert "QBIT_PATH_MAP" in notice.text
    assert "not-here" not in notice.text and str(tmp_path) not in notice.text


def test_a_linked_file_frees_nothing(tmp_path: Path) -> None:
    shell = _space(_of(_held(tmp_path, 1, 8, linked=True)))

    assert _figure(shell, "Deleting frees") == "nothing, hardlinked"
    assert _figure(shell, "Free after") == "0 B"


def test_a_selection_frees_only_what_is_linked_nowhere(tmp_path: Path) -> None:
    client = _of(_held(tmp_path, 1, 8, linked=True), _held(tmp_path, 2, 3))

    shell = _space(client, 1, 2)

    assert _figure(shell, "Deleting frees") == "+ 3.0 GiB"
    assert _figure(shell, "Free after") == "3.0 GiB"
    assert _fact(shell, "Hardlinked") == "1"


@pytest.mark.parametrize(
    ("linked", "said", "frees"),
    ((False, "none", "+ 8.0 GiB"), (True, "2", "nothing, hardlinked")),
)
def test_two_torrents_of_one_file_free_it_only_unlinked(
    linked: bool, said: str, frees: str, tmp_path: Path
) -> None:
    client = _of(
        _held(tmp_path, 1, 8, at="both.iso", linked=linked),
        _held(tmp_path, 2, 8, at="both.iso"),
        _witness(tmp_path),
    )

    alone = _space(client)
    both = _space(client, 1, 2)

    assert _figure(alone, "Deleting frees") == "nothing, shared"
    assert _figure(both, "Deleting frees") == frees
    assert _fact(both, "Hardlinked") == said


def test_a_cross_seed_left_out_keeps_the_file_of_the_one_chosen(
    tmp_path: Path,
) -> None:
    client = _of(
        _held(tmp_path, 1, 8, at="both.iso"),
        _held(tmp_path, 2, 8, at="both.iso"),
        _held(tmp_path, 3, 3, linked=True),
    )

    shell = _space(client, 1, 3)

    assert _figure(shell, "Deleting frees") == "nothing, shared"


def _doubted(monkeypatch: pytest.MonkeyPatch, *numbers: int) -> None:
    """The scan leaves `numbers` unknown, their files read all the same: it
    still has a figure for them, a floor which may be 0."""
    read = space_links.scan_hardlinks

    def scan(libraries: Any) -> HardlinkScan:
        found = read(libraries)
        doubted = {
            ("", _hash(number)): TorrentLinks(LinkState.UNKNOWN)
            for number in numbers
        }
        return replace(found, torrents={**found.torrents, **doubted})

    monkeypatch.setattr(space_links, "scan_hardlinks", scan)


@pytest.mark.parametrize(
    ("chosen", "frees"),
    (((2,), "unknown"), ((1, 2), "unknown"), ((2, 3), "+ ≥ 4.0 GiB")),
)
def test_an_unknown_torrent_is_never_said_to_free_nothing(
    chosen: tuple[int, ...],
    frees: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _doubted(monkeypatch, 2)
    client = _of(
        _held(tmp_path, 1, 8, linked=True),
        _held(tmp_path, 2, 6, linked=True),
        _held(tmp_path, 3, 4),
    )

    shell = _space(client, *chosen)

    assert _figure(shell, "Deleting frees") == frees
    assert "nothing, hardlinked" not in screen(shell)


def test_a_count_short_of_an_unknown_says_so(tmp_path: Path) -> None:
    client = _of(
        _held(tmp_path, 1, 8, linked=True),
        _held(tmp_path, 2, 3, progress=0.5, state="stalledDL"),
    )

    shell = _space(client, 1, 2)

    assert _fact(shell, "Hardlinked") == "≥1"
    assert _figure(shell, "Deleting frees") == "unknown"


def test_two_folders_named_alike_but_for_case_are_given_no_figure(
    tmp_path: Path,
) -> None:
    """The listed figure counts them once, and both go."""
    torrents = [
        _held(tmp_path, number, 1, at="film.iso", folder=folder)
        for number, folder in ((1, "Rel"), (2, "rel"))
    ]
    client = _of(*torrents, _witness(tmp_path))

    shell = _space(client, 1, 2)

    assert _figure(shell, "Deleting frees") == "unknown"


@pytest.mark.parametrize(
    ("sizes", "said"),
    (((1, 1, 1), "unknown"), ((1, 2), "+ ≥ 2.0 GiB")),
    ids=["listed as exact", "listed as a minimum"],
)
def test_episodes_of_one_folder_are_given_no_figure_past_the_listed_one(
    sizes: tuple[int, ...], said: str, tmp_path: Path
) -> None:
    """The listed figure counts the folder once, and the files may be theirs
    one each."""
    folder = tmp_path / "data" / "show"
    episodes = []
    for number, gib in enumerate(sizes, start=1):
        _file(folder / f"{number}.mkv", gib * GIB)
        episodes.append(
            torrent(
                number,
                size=gib * GIB,
                completed=gib * GIB,
                save_path=str(tmp_path / "data"),
                content_path=str(folder),
                state="stalledUP",
            )
        )
    client = _of(*episodes, _witness(tmp_path))

    shell = _space(client, *range(1, len(sizes) + 1))

    assert _figure(shell, "Deleting frees") == said


def test_a_count_of_none_is_not_said_over_an_unknown(tmp_path: Path) -> None:
    client = _of(
        _held(tmp_path, 1, 8),
        _held(tmp_path, 2, 3, progress=0.5, state="stalledDL"),
    )

    shell = _space(client, 1, 2)

    assert _fact(shell, "Hardlinked") == "unknown"


def test_a_short_screen_says_it_of_a_linked_torrent_only(
    tmp_path: Path,
) -> None:
    linked = _space(_of(_held(tmp_path, 1, 8, linked=True)))
    free = _space(_of(_held(tmp_path, 2, 8), _witness(tmp_path)))

    assert _fact(free, "Hardlinked") == "no"
    assert "hardlinked yes" in screen(linked, 80, 24)
    # The fact says why: the sum beside it does not say it again.
    assert "+ nothing =" in screen(linked, 80, 24)
    assert "hardlinked" not in screen(free, 80, 24)


# -- when the files are read --------------------------------------------------


def test_the_files_are_read_once_each_time_the_page_shows(
    tmp_path: Path,
) -> None:
    scan = _Scan()
    shell = _space(_of(_held(tmp_path, 1, 8)), scan=scan)
    wait(shell, 3)
    read_again(shell)
    screen(shell)
    assert len(scan.asked) == 1

    shell.press_key("1")
    wait(shell, 3)
    assert len(scan.asked) == 1

    shell.press_key("4")
    assert len(scan.asked) == 2

    shell.stage.read_links()
    assert len(scan.asked) == 3


def test_no_file_is_read_before_the_page_shows(tmp_path: Path) -> None:
    scan = _Scan()

    shell = shell_on(_of(_held(tmp_path, 1, 8)), scan=scan)
    wait(shell, 3)

    assert scan.asked == []


def test_no_file_is_read_before_the_torrents_are_listed(
    tmp_path: Path,
) -> None:
    scan = _Scan()
    shell = shell_on(_of(_held(tmp_path, 1, 8)), read=False, scan=scan)
    shell.press_key("4")
    wait(shell, 1)
    assert scan.asked == []

    read_again(shell)
    controller = shell.stage.controller
    controller.apply_free_space(controller.collect_free_space())
    wait(shell, 1)

    assert len(scan.asked) == 1


def test_a_read_that_could_not_start_is_asked_again(tmp_path: Path) -> None:
    scan = _Scan(busy=True)
    shell = _space(_of(_held(tmp_path, 1, 8, linked=True)), scan=scan)

    scan.busy = False
    wait(shell, 1)

    assert len(scan.asked) == 1
    assert _fact(shell, "Hardlinked") == "yes"


def test_an_answer_to_an_earlier_read_is_dropped(tmp_path: Path) -> None:
    scan = _Scan(held=True)
    shell = _space(_of(_held(tmp_path, 1, 8, linked=True)), scan=scan)
    shell.stage.read_links()

    scan.run(0)
    assert shell.stage.links is None

    scan.run(1)
    assert shell.stage.links is not None


def test_what_was_read_stays_while_it_is_read_again(tmp_path: Path) -> None:
    scan = _Scan()
    shell = _space(_of(_held(tmp_path, 1, 8, linked=True)), scan=scan)
    scan.held = True

    shell.press_key("1")
    shell.press_key("4")

    assert len(scan.asked) == 2
    assert _fact(shell, "Hardlinked") == "yes"


def test_a_failed_read_is_said_and_claims_nothing(tmp_path: Path) -> None:
    scan = _Scan(held=True)
    shell = _space(_of(_held(tmp_path, 1, 8, linked=True)), scan=scan)

    scan.asked[0][1](None, OSError("refused"))

    notice = shell.stage.notice
    assert notice is not None and not notice.good
    assert shell.stage.links is None
    assert "Hardlinked" not in screen(shell)


# -- every instance together --------------------------------------------------


def _both(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Together:
    """The same hash on two instances, its file linked on the first only."""
    monkeypatch.setenv("QBIT_INSTANCES", "home,attic")
    home = [_held(tmp_path, 1, 6, linked=True, folder="home")]
    attic = [_held(tmp_path, 1, 3, folder="attic")]
    both = _Together(home=_of(*home), attic=_of(*attic))
    both.shell.stage.scan = run_now
    return both


def test_each_instance_says_the_links_of_its_own_torrent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _both(tmp_path, monkeypatch)
    _mapped(both)

    _point(both, "home", 1)
    assert _addition(both)[1] == "nothing, hardlinked"
    assert _fact(both.shell, "Hardlinked") == "yes"

    _point(both, "attic", 1)
    assert _addition(both)[1] == "+ 3.0 GiB"
    assert _fact(both.shell, "Hardlinked") == "no"


def test_no_file_is_read_while_an_instance_is_connecting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _both(tmp_path, monkeypatch)
    scan = _Scan()
    both.shell.stage.scan = scan
    # One which has not answered yet.
    attic = TuiController(
        client_factory=lambda: both.clients["attic"], host=HOST, name="attic"
    )
    both.controllers["attic"] = attic

    _mapped(both, "home")
    assert scan.asked == []

    attic.refresh()
    attic.apply_free_space(attic.collect_free_space())
    wait(both.shell, 0.5)
    assert len(scan.asked) == 1


# -- the switches -------------------------------------------------------------


def _ago(days: float) -> int:
    """When a torrent was last active, as qBittorrent says it."""
    return int((datetime.now() - timedelta(days=days)).timestamp())


def _press(shell: Shell, *keys: str) -> None:
    for key in keys:
        screen(shell)
        shell.press_key(key)
    screen(shell)


def _not_hardlinked(shell: Shell) -> None:
    _press(shell, "f", "space", "enter")


def _quiet(shell: Shell) -> None:
    _press(shell, "f", "down", "space", "enter")


def _lit(shell: Shell) -> set[str]:
    """What a selection of everything lit holds."""
    _press(shell, "ctrl+a")
    return set(shell.stage.controller.state.selected_hashes)


def _three(tmp_path: Path) -> FakeQbitClient:
    """A large linked torrent, one linked nowhere and one not whole."""
    return _of(
        _held(tmp_path, 1, 8, linked=True),
        _held(tmp_path, 2, 4),
        _held(tmp_path, 3, 2, progress=0.5, state="stalledDL"),
    )


def test_not_hardlinked_lights_what_nothing_else_links_to(
    tmp_path: Path,
) -> None:
    shell = _space(_three(tmp_path))

    _not_hardlinked(shell)

    said = screen(shell)
    assert "Not hardlinked  1 torrent, 4.0 GiB" in said
    assert "Filters 1" in said
    # The tabs say what is lit of each folder.
    assert said.split("\n")[3].split()[:2] == ["4.0", "GiB"]
    assert _lit(shell) == {_hash(2)}


def test_the_cursor_goes_to_something_lit(tmp_path: Path) -> None:
    shell = _space(_three(tmp_path))
    assert shell.page.wants_freed() == (_hash(1),)

    _not_hardlinked(shell)

    assert shell.page.wants_freed() == (_hash(2),)


def test_the_switch_and_the_command_line_pick_the_same_torrents(
    tmp_path: Path, runner: CliRunner, configure_qbit_backend
) -> None:
    paired = _held(tmp_path, 4, 2)
    # 4 and 6 only link each other.
    twin = tmp_path / "data" / "cross" / "twin.iso"
    twin.parent.mkdir()
    os.link(paired["content_path"], twin)
    gone = _held(tmp_path, 5, 1)
    os.remove(gone["content_path"])
    client = _of(
        _held(tmp_path, 1, 8, linked=True),
        _held(tmp_path, 2, 4),
        _held(tmp_path, 3, 2, progress=0.5, state="stalledDL"),
        paired,
        gone,
        _held(tmp_path, 6, 2, at="cross/twin.iso"),
        _pack(tmp_path, 7, linked=1),
    )
    configure_qbit_backend(client=client)
    shell = _space(client)

    _not_hardlinked(shell)
    result = runner.invoke(
        app, ["torrents", "list", "--not-hardlinked", "--format", "json"]
    )

    listed = json.loads(result.stdout)["torrents"]
    assert _lit(shell) == {_hash(2), _hash(4), _hash(6)}
    assert sorted(one["name"] for one in listed) == [
        f"example-{number}.iso" for number in (2, 4, 6)
    ]


def test_quiet_lights_what_nobody_asked_for_in_90_days(tmp_path: Path) -> None:
    client = _of(
        _held(tmp_path, 1, 8, last_activity=_ago(91)),
        _held(tmp_path, 2, 4, last_activity=_ago(89)),
        _held(tmp_path, 3, 3),
        _held(tmp_path, 4, 2, last_activity=_ago(200), state="stalledDL"),
        _held(tmp_path, 5, 2, last_activity=_ago(200), state="downloading"),
        _held(tmp_path, 6, 1, last_activity=_ago(200), state="stoppedUP"),
    )
    shell = _space(client)

    _quiet(shell)

    assert "Quiet for 90 days  2 torrents, 9.0 GiB" in screen(shell)
    assert _lit(shell) == {_hash(1), _hash(6)}


def test_both_switches_light_what_answers_both(tmp_path: Path) -> None:
    client = _of(
        _held(tmp_path, 1, 8, linked=True, last_activity=_ago(100)),
        _held(tmp_path, 2, 4, last_activity=_ago(100)),
        _held(tmp_path, 3, 2, last_activity=_ago(1)),
    )
    shell = _space(client)

    _press(shell, "f", "space", "down", "space", "enter")

    said = screen(shell)
    assert "Not hardlinked and quiet for 90 days  1 torrent, 4.0 GiB" in said
    assert "Filters 2" in said
    assert _lit(shell) == {_hash(2)}


def test_each_switch_says_what_it_would_light_alone(tmp_path: Path) -> None:
    client = _of(
        _held(tmp_path, 1, 8, linked=True, last_activity=_ago(100)),
        _held(tmp_path, 2, 4),
    )
    shell = _space(client)

    _press(shell, "f", "space")

    rows = screen(shell).split("\n")
    (alone,) = [row for row in rows if "Not Hardlinked" in row]
    (quiet,) = [row for row in rows if "Quiet for 90 Days" in row]
    assert "4.0 GiB" in alone and "8.0 GiB" in quiet


def test_esc_puts_the_switches_back_as_they_were(tmp_path: Path) -> None:
    shell = _space(_three(tmp_path))

    _press(shell, "f", "space", "escape")

    assert shell.stage.window is None
    assert "Not hardlinked  " not in screen(shell)


def test_the_arrows_turn_a_switch_one_way(tmp_path: Path) -> None:
    shell = _space(_three(tmp_path))

    _press(shell, "f", "right", "right", "enter")
    assert "Filters 1" in screen(shell)

    _press(shell, "f", "left", "left", "enter")
    assert "Filters 1" not in screen(shell)


def test_a_click_opens_the_switches_and_turns_one(tmp_path: Path) -> None:
    shell = _space(_three(tmp_path))

    for word in ("Filters", "Not Hardlinked"):
        rows = screen(shell).split("\n")
        (y,) = [n for n, row in enumerate(rows) if word in row]
        shell.press(rows[y].index(word), y)
        screen(shell)

    assert "Not hardlinked  1 torrent" in screen(shell)


@pytest.mark.parametrize("failed", (False, True))
def test_not_hardlinked_cannot_be_turned_before_the_files_are_read(
    failed: bool, tmp_path: Path
) -> None:
    scan = _Scan(held=True)
    shell = _space(_three(tmp_path), scan=scan)
    if failed:
        scan.asked[0][1](None, OSError("refused"))

    _press(shell, "f", "space", "right")

    assert ("files not read" if failed else "reading files…") in screen(shell)
    _press(shell, "f")
    assert "Filters 1" not in screen(shell)


def test_esc_takes_back_the_selection_the_switches_then_the_folder(
    tmp_path: Path,
) -> None:
    shell = _space(_three(tmp_path))
    _press(shell, "tab")
    _not_hardlinked(shell)
    _press(shell, "space")
    assert shell.stage.controller.state.selected_hashes

    _press(shell, "escape")
    assert not shell.stage.controller.state.selected_hashes
    assert "Filters 1" in screen(shell)

    _press(shell, "escape")
    assert "Filters 1" not in screen(shell)
    assert "esc Back" in screen(shell)

    _press(shell, "escape")
    assert "esc Back" not in screen(shell)


def test_select_lit_replaces_the_selection_and_is_announced(
    tmp_path: Path,
) -> None:
    shell = _space(_three(tmp_path), 1)
    assert "ctrl a Select Lit" not in screen(shell)
    _press(shell, "ctrl+a")
    assert shell.stage.controller.state.selected_hashes == {_hash(1)}

    _not_hardlinked(shell)

    assert "ctrl a Select Lit" in screen(shell)
    assert _lit(shell) == {_hash(2)}


def test_select_lit_leaves_out_what_torrents_hides(tmp_path: Path) -> None:
    shell = _space(
        _of(_held(tmp_path, 1, 4), _held(tmp_path, 2, 2), _witness(tmp_path))
    )
    _not_hardlinked(shell)
    shell.stage.controller.set_search("example-1")

    assert _lit(shell) == {_hash(1)}

    notice = shell.stage.notice
    assert notice is not None and "1 torrent hidden" in notice.text


def test_reset_turns_the_switches_off(tmp_path: Path) -> None:
    shell = _space(_three(tmp_path))
    _not_hardlinked(shell)

    _press(shell, "ctrl+r")

    assert "Filters 1" not in screen(shell)


def test_a_lit_block_is_full_and_the_others_are_hollow(tmp_path: Path) -> None:
    shell = _space(_three(tmp_path))
    _not_hardlinked(shell)
    frame = shell.draw(120, 36)

    def top(number: int) -> str:
        """The second cell of the first row of the block of one torrent."""
        (block,) = [
            b for b in _page(shell)._plan.blocks if _hash(number) in b.hashes
        ]
        return frame.text().split("\n")[block.tile.y][block.tile.x + 1]

    assert top(2) == "⣿"
    assert top(1) != "⣿" and top(1) != " "


def test_the_small_ones_are_lit_as_far_as_what_they_weigh(
    tmp_path: Path,
) -> None:
    small = [_held(tmp_path, n, 1, linked=n % 2 == 0) for n in range(10, 410)]
    shell = _space(_of(_held(tmp_path, 1, 2000, linked=True), *small))

    _not_hardlinked(shell)

    frame = shell.draw(120, 36)
    (rest,) = [b for b in _page(shell)._plan.blocks if b.rest]
    half = len(rest.torrents) // 2
    x, y, width, _ = rest.tile
    row = frame.text().split("\n")[y]
    assert f"{half} of {len(rest.torrents)}" in frame.text()
    assert row[x + 1] == "⣿" and row[x + width - 2] != "⣿"


@pytest.mark.parametrize(
    ("days", "upload", "said"),
    (
        (100, 0, "nobody has asked for it for 100 days."),
        (29, 0, "nobody is asking for it right now."),
        (100, 9000, "Sending"),
    ),
)
def test_a_torrent_long_unasked_says_for_how_long(
    days: int, upload: int, said: str, tmp_path: Path
) -> None:
    asked = _held(tmp_path, 1, 8, last_activity=_ago(days), upspeed=upload)

    shell = _space(_of(asked))

    assert said in screen(shell)


@pytest.mark.parametrize("size", [(80, 24), (120, 36), (140, 40), (260, 80)])
def test_every_image_with_switches_keeps_its_shape(
    size: tuple[int, int], tmp_path: Path
) -> None:
    shell = _space(_three(tmp_path))

    for keys in (("f",), ("space",), ("down", "space"), ("enter",), ("tab",)):
        _press(shell, *keys)
        rows = shell.draw(*size).text().split("\n")

        assert len(rows) == size[1]
        assert max(len(row) for row in rows) <= size[0]
    assert "Filters 2" in "\n".join(rows)


@pytest.mark.parametrize("chosen", ((), ("ctrl+a",)))
def test_no_key_is_written_over_another_with_a_switch_on(
    chosen: tuple[str, ...], tmp_path: Path
) -> None:
    client = _of(
        _held(tmp_path, 1, 8, folder="documentaries-archive"),
        _witness(tmp_path),
    )
    shell = _space(client)
    _press(shell, "f", "space", "enter", *chosen)

    for width in range(80, 121):
        foot = screen(shell, width, 24).split("\n")[-1]

        assert re.search(r"\? Help {2,}i Stats", foot), (width, foot)
        assert "ctrl a Select Lit" in foot, (width, foot)


@pytest.mark.parametrize("size", [(80, 24), (120, 36)])
def test_the_switches_hang_over_their_key_and_end_under_the_last(
    size: tuple[int, int], tmp_path: Path
) -> None:
    shell = _space(_three(tmp_path))
    _press(shell, "f")

    rows = shell.draw(*size).text().split("\n")

    # The edge, the title, a rule, two switches, the edge.
    assert "Light Up" in rows[3]
    assert "╭" in rows[2]
    assert "Quiet for 90 Days" in rows[6]
    assert "╰" in rows[7]


def test_an_empty_library_has_nothing_to_light() -> None:
    client = library_client(torrents=[])
    shell = shell_on(client, scan=run_now)
    _read(shell)

    _press(shell, "4", "f", "ctrl+a")

    assert shell.stage.window is None
    assert "Filters" not in screen(shell)


# -- files not found ----------------------------------------------------------

_NOT_HERE = "files not found here"


class _Finder(Window):
    """Stands for "Find the Files": what it was opened on."""

    width = 30

    def __init__(self, stage: Stage, instance: str) -> None:
        super().__init__(stage)
        self.instance = instance

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        return y + 1

    def hints(self) -> tuple[()]:
        return ()


@pytest.fixture(autouse=True)
def _finder(monkeypatch: pytest.MonkeyPatch) -> None:
    stand_in = ModuleType("qbit_ops.tui.canvas.windows.find_files")
    stand_in.__dict__["FindFilesWindow"] = _Finder
    monkeypatch.setitem(sys.modules, stand_in.__name__, stand_in)


def _row(shell: Shell, word: str) -> tuple[int, int]:
    rows = screen(shell).split("\n")
    (y,) = [number for number, row in enumerate(rows) if word in row]
    return rows[y].index(word), y


def _opened(shell: Shell) -> str:
    window = shell.stage.window
    assert isinstance(window, _Finder)
    return window.instance


@pytest.mark.parametrize("by", ("enter", "click"))
def test_a_switch_with_no_file_found_asks_where_they_are(
    by: str, tmp_path: Path
) -> None:
    shell = _space(_of(_elsewhere(tmp_path)))

    _press(shell, "f", "space", "right")
    said = screen(shell)
    assert _NOT_HERE in said and "Find the Files" in said
    assert "Turn On or Off" not in said
    _press(shell, "f")
    assert "Filters 1" not in screen(shell)

    _press(shell, "f")
    if by == "enter":
        _press(shell, "enter")
    else:
        shell.press(*_row(shell, "Not Hardlinked"))

    assert _opened(shell) == ""


def test_a_setting_badly_written_greys_the_switch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("QBIT_PATH_MAP", f"/not-here:{tmp_path}")
    shell = _space(_of(_held(tmp_path, 1, 8)))

    _press(shell, "f")

    assert _NOT_HERE in screen(shell)


def test_a_read_cut_short_does_not_say_the_files_are_elsewhere(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        space_links,
        "scan_hardlinks",
        lambda libraries: HardlinkScan({}, complete=False),
    )
    shell = _space(_of(_held(tmp_path, 1, 8)))

    _press(shell, "f")

    assert _NOT_HERE not in screen(shell)


def test_a_switch_is_not_left_on_over_files_no_longer_found(
    tmp_path: Path,
) -> None:
    shell = _space(_three(tmp_path))
    _not_hardlinked(shell)
    assert "Filters 1" in screen(shell)

    (tmp_path / "data").rename(tmp_path / "gone")
    _press(shell, "1", "4")

    assert "Filters 1" not in screen(shell)


def _apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *elsewhere: str
) -> _Together:
    """Two instances, the files of those of `elsewhere` not found."""
    monkeypatch.setenv("QBIT_INSTANCES", "home,attic")
    clients = {}
    for name in ("home", "attic"):
        held = _held(tmp_path, 1, 3, folder=name)
        if name in elsewhere:
            held["save_path"] = "/not-here"
            held["content_path"] = "/not-here/example-1.iso"
        clients[name] = _of(held)
    both = _Together(**clients)
    both.shell.stage.scan = run_now
    _mapped(both)
    return both


def test_the_instance_not_found_has_its_own_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _apart(tmp_path, monkeypatch, "attic")

    _press(both.shell, "f")
    rows = screen(both.shell).split("\n")
    assert [row for row in rows if _NOT_HERE in row and "attic" in row]
    assert not [row for row in rows if _NOT_HERE in row and "home" in row]
    _press(both.shell, "space", "enter")
    assert "Filters 1" in screen(both.shell)

    _press(both.shell, "f", "down", "enter")

    assert _opened(both.shell) == "attic"


def _two_disks(tmp_path: Path) -> FakeQbitClient:
    """One disk found here, and one which is not."""
    here, there = _held(tmp_path, 2, 4), _elsewhere(tmp_path)
    return _of(here, there, _witness(tmp_path))


def test_a_disk_not_found_has_a_row_beside_the_switch(tmp_path: Path) -> None:
    shell = _space(_two_disks(tmp_path))

    # The switch still turns, for the disk which is found.
    _press(shell, "f", "space", "enter")
    assert "Filters 1" in screen(shell)
    _press(shell, "f")
    said = screen(shell)
    assert "some not found here" in said and _NOT_HERE not in said
    _press(shell, "down", "enter")

    assert _opened(shell) == ""


def test_a_file_gone_from_a_disk_found_here_has_no_row(tmp_path: Path) -> None:
    gone = _held(tmp_path, 1, 8)
    Path(gone["content_path"]).unlink()
    shell = _space(_of(_held(tmp_path, 2, 4), gone, _witness(tmp_path)))

    _press(shell, "f")

    assert "not found here" not in screen(shell)


def test_a_folder_gone_from_a_disk_found_here_has_no_row(
    tmp_path: Path,
) -> None:
    gone = _held(tmp_path, 1, 8, folder="data/gone")
    Path(gone["content_path"]).unlink()
    here = _held(tmp_path, 2, 4, folder="data/here")
    client = _of(here, gone, _held(tmp_path, 9, 0.001, linked=True))
    client.api_version = "2.15.2"
    folders = [each["save_path"] for each in (here, gone)]

    for free, said in ((9, False), (5, True)):
        client.free_space_at = dict(
            zip(folders, (9 * GIB, free * GIB), strict=True)
        )
        shell = _space(client)
        _press(shell, "f")
        assert ("some not found here" in screen(shell)) is said


def test_the_row_of_a_disk_leaves_once_the_settings_say_where_it_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    shell = _space(_two_disks(tmp_path))
    monkeypatch.setenv("QBIT_PATH_MAP", f"/not-here/data={tmp_path / 'data'}")

    shell.stage.read_links()
    _press(shell, "f")

    assert "not found here" not in screen(shell)


def test_the_instance_with_a_disk_not_found_is_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("QBIT_INSTANCES", "home,attic")
    both = _Together(
        home=_of(_held(tmp_path, 1, 3, folder="home")),
        attic=_two_disks(tmp_path),
    )
    both.shell.stage.scan = run_now
    _mapped(both)

    _press(both.shell, "f")
    rows = [r for r in screen(both.shell).split("\n") if "some not" in r]
    assert len(rows) == 1 and "attic" in rows[0]
    _press(both.shell, "down", "enter")

    assert _opened(both.shell) == "attic"


def test_with_no_instance_found_the_switch_is_greyed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    both = _apart(tmp_path, monkeypatch, "home", "attic")

    _press(both.shell, "f", "space", "f")
    assert "Filters 1" not in screen(both.shell)

    _press(both.shell, "f", "down", "down", "enter")

    assert _opened(both.shell) == "attic"


# -- a selection over several save paths --------------------------------------


def _two_paths(root: Path, default: str = "data") -> FakeQbitClient:
    """Two torrents of two save paths, 10 GiB free said of `default` only."""
    client = library_client(
        torrents=[
            _held(root, 1, 4),
            _held(root, 2, 2, folder="films"),
            _witness(root),
        ],
        free_space=10 * GIB,
    )
    (root / default).mkdir(exist_ok=True)
    client.default_save_path = str(root / default)
    return client


def _on_another_disk(
    name: tuple[str, str], saved_in: str
) -> Callable[..., bool]:
    """A scan which finds the files of the torrent `name`, and the folder
    `saved_in` of its instance, on a second disk."""

    def scan(work: Callable[[], Any], done: Callable[..., None]) -> bool:
        def moved() -> Any:
            read, refused, partly = work()
            links = read.torrents[name]
            elsewhere = replace(links, disk=links.disk + 1)
            torrents = {**read.torrents, name: elsewhere}
            there = (name[0], saved_in)
            disks = {
                (instance, folder): disk
                + ((instance, Path(folder).name) == there)
                for (instance, folder), disk in read.disks.items()
            }
            found = replace(read, torrents=torrents, disks=disks)
            return found, refused, partly

        return run_now(moved, done)

    return scan


@pytest.mark.parametrize("default", ("data", "incoming"))
def test_a_selection_on_one_disk_says_what_is_free_on_it(
    default: str, tmp_path: Path
) -> None:
    shell = _space(_two_paths(tmp_path, default), 1, 2)

    assert "2 save paths" in screen(shell)
    assert _figure(shell, "Free now") == "10.0 GiB"
    assert _figure(shell, "Deleting frees") == "+ 6.0 GiB"
    assert _figure(shell, "Free after") == "16.0 GiB"
    assert "Free 10.0 GiB + 6.0 GiB = 16.0 GiB" in screen(shell, 80, 24)


def test_the_free_space_of_a_selection_is_read_where_it_is(
    tmp_path: Path,
) -> None:
    """`anime` is on a disk not mounted here: its empty mount point is on
    the disk of the others."""
    client = _two_paths(tmp_path)
    away = _held(tmp_path, 3, 1, folder="anime")
    os.remove(away["content_path"])
    client.torrents.append(away)
    client.api_version = "2.16.0"
    client.free_space_at = {
        str(tmp_path / folder): gib * GIB
        for folder, gib in (("anime", 7), ("data", 100), ("films", 100))
    }
    client.default_save_path = str(tmp_path / "anime")

    shell = _space(client, 1, 2)

    assert _figure(shell, "Free now") == "100.0 GiB"
    assert _figure(shell, "Free after") == "106.0 GiB"


def test_a_selection_on_two_disks_does_not_say_what_is_free(
    tmp_path: Path,
) -> None:
    scan = _on_another_disk(("", _hash(2)), "films")

    shell = _space(_two_paths(tmp_path), 1, 2, scan=scan)

    assert _figure(shell, "Free now") == "unknown"
    assert _figure(shell, "Free after") == "unknown"


def test_a_selection_with_a_torrent_not_read_does_not_say_what_is_free(
    tmp_path: Path,
) -> None:
    client = _two_paths(tmp_path)
    os.remove(tmp_path / "films" / "example-2.iso")

    shell = _space(client, 1, 2)

    assert _figure(shell, "Free now") == "unknown"
    assert _figure(shell, "Free after") == "unknown"


@pytest.mark.parametrize("answer", ("read", "refused", "never"))
def test_the_files_wait_for_the_folders_whose_free_space_is_known(
    answer: str, tmp_path: Path
) -> None:
    client = _two_paths(tmp_path, "incoming")
    shell = shell_on(client, scan=run_now)
    controller = shell.stage.controller
    controller.apply_space(controller.collect_space())
    shell.press_key("4")
    shell.draw(120, 36)
    wait(shell, 1)
    assert shell.stage.links is None

    if answer == "read":
        controller.apply_free_space(controller.collect_free_space())
    elif answer == "refused":
        controller.apply_read_failure("free_space", OSError("refused"))
    else:
        wait(shell, 10)
    wait(shell, 0.2)

    assert shell.stage.links is not None
    for number in (1, 2):
        controller.toggle_selection(_hash(number))
    _sized(shell)
    free = "10.0 GiB" if answer == "read" else "unknown"
    assert _figure(shell, "Free now") == free


@pytest.mark.parametrize("silent", (False, True))
def test_an_instance_without_free_space_holds_no_file_of_the_others(
    silent: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("QBIT_INSTANCES", "home,attic")
    attic = _of(_held(tmp_path, 3, 1, folder="attic"))
    both = _Together(home=_two_paths(tmp_path), attic=attic)
    both.shell.stage.scan = run_now
    if silent:
        _down(attic)
        attic.sync_maindata = attic.torrents_info  # type: ignore[method-assign]
        both.controllers["attic"].refresh()
        connection = both.controllers["attic"].state.connection
        assert connection is not ConnectionState.CONNECTED

    _mapped(both, "home")
    # A silent one is not waited for at all.
    assert (both.shell.stage.links is None) is not silent
    wait(both.shell, 10)

    assert both.shell.stage.links is not None
    for number in (1, 2):
        both.controllers["home"].toggle_selection(_hash(number))
    assert _addition(both)[:2] == ("10.0 GiB", "+ 6.0 GiB")


@pytest.mark.parametrize(("disks", "free"), ((1, "10.0 GiB"), (2, "20.0 GiB")))
def test_a_disk_read_by_two_instances_is_free_once(
    disks: int,
    free: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("QBIT_INSTANCES", "home,attic")
    attic = library_client(
        torrents=[_held(tmp_path, 3, 1, folder="attic")], free_space=10 * GIB
    )
    attic.default_save_path = str(tmp_path / "attic")
    both = _Together(home=_two_paths(tmp_path), attic=attic)
    scan = run_now
    if disks == 2:
        scan = _on_another_disk(("attic", _hash(3)), "attic")
    both.shell.stage.scan = scan
    _mapped(both)

    for name, numbers in (("home", (1, 2)), ("attic", (3,))):
        for number in numbers:
            both.controllers[name].toggle_selection(_hash(number))

    assert _addition(both)[:2] == (free, "+ 7.0 GiB")


def _under_the_default(root: Path, api_version: str) -> FakeQbitClient:
    """A torrent under the default save path, the one folder whose free space
    is known: 10 GiB."""
    default = root / "downloads"
    client = library_client(
        torrents=[_held(root, 1, 4, folder="downloads/films")],
        free_space=10 * GIB,
        api_version=api_version,
    )
    client.default_save_path = str(default)
    client.free_space_at = {str(default): 10 * GIB}
    return client


@pytest.mark.parametrize(
    "api_version", ("2.11.4", "2.15.2"), ids=["never asked", "refused"]
)
def test_a_folder_without_a_figure_does_not_take_that_of_the_one_above(
    api_version: str, tmp_path: Path
) -> None:
    shell = _space(_under_the_default(tmp_path, api_version))

    assert _figure(shell, "Free now") == "unknown"
    assert _figure(shell, "Free after") == "unknown"


def test_a_folder_without_a_figure_adds_no_disk_to_the_others(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("QBIT_INSTANCES", "home,attic")
    attic = _under_the_default(tmp_path / "attic", "2.11.4")
    both = _Together(home=_two_paths(tmp_path), attic=attic)
    both.shell.stage.scan = run_now
    _mapped(both)

    for controller in both.controllers.values():
        controller.toggle_selection(_hash(1))

    assert _addition(both) == ("≥ 10.0 GiB", "+ 8.0 GiB", "≥ 18.0 GiB")


def _many_paths(root: Path, named: str = "") -> FakeQbitClient:
    """More save paths than are asked about: that of the first torrent is
    not. 10 GiB are free on `srv/data`, 5 on `srv/ssd`. The paths begin with
    `named`, or with `root`, where the files are."""
    named = named or str(root)
    free = {f"srv/data/{number:02}": 10 for number in range(40)}
    free["srv/ssd/films"] = 5
    torrents = [
        _held(
            root,
            number,
            4 if number == 1 else 1,
            folder=folder,
            save_path=f"{named}/{folder}",
            content_path=f"{named}/{folder}/example-{number}.iso",
        )
        for number, folder in enumerate(("srv/data/zz", *free), start=1)
    ]
    client = library_client(torrents=torrents, api_version="2.15.2")
    client.default_save_path = f"{named}/srv/data/00"
    client.free_space_at = {
        f"{named}/{folder}": gib * GIB for folder, gib in free.items()
    }
    return client


def _asked_about(shell: Shell) -> int:
    read = shell.stage.controller.state.free_space.value or ()
    assert [one.over_limit for one in read if one.path.endswith("zz")] == [True]
    return sum(not one.over_limit for one in read)


def test_a_folder_not_asked_about_takes_the_figure_of_its_disk(
    tmp_path: Path,
) -> None:
    shell = _space(_many_paths(tmp_path), 1)

    assert _asked_about(shell) == MAX_FREE_SPACE_READS
    assert _figure(shell, "Free now") == "10.0 GiB"
    assert _figure(shell, "Free after") == "14.0 GiB"


@pytest.mark.parametrize(
    ("beside", "free"),
    [("films", "5.0 GiB"), ("nothing", "unknown")],
    ids=["with a folder asked about", "alone"],
)
def test_the_disk_of_the_files_comes_before_the_name_of_their_folder(
    beside: str, free: str, tmp_path: Path
) -> None:
    scan = _on_another_disk(("", _hash(1)), beside)

    shell = _space(_many_paths(tmp_path), 1, scan=scan)

    assert _figure(shell, "Free now") == free


def test_the_name_of_a_folder_tells_its_disk_when_no_file_is_found(
    tmp_path: Path,
) -> None:
    shell = _space(_many_paths(tmp_path, "/not-here"), 1)

    assert _figure(shell, "Free now") == "10.0 GiB"


def test_the_name_of_a_folder_says_nothing_of_files_gone_from_it(
    tmp_path: Path,
) -> None:
    client = _many_paths(tmp_path)
    os.remove(client.torrents[0]["content_path"])

    shell = _space(client, 1)

    assert _figure(shell, "Free now") == "unknown"


def test_a_folder_not_asked_about_waits_for_its_files_to_be_read(
    tmp_path: Path,
) -> None:
    scan = _Scan(held=True)
    shell = _space(_many_paths(tmp_path), 1, scan=scan)
    assert _figure(shell, "Free now") == "unknown"

    scan.run(0)

    assert _figure(shell, "Free now") == "10.0 GiB"


def test_the_disk_of_a_folder_not_asked_about_is_free_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("QBIT_INSTANCES", "home,attic")
    attic = _many_paths(tmp_path / "attic")
    both = _Together(home=_two_paths(tmp_path), attic=attic)
    both.shell.stage.scan = run_now
    _mapped(both)

    for controller in both.controllers.values():
        controller.toggle_selection(_hash(1))

    assert _addition(both) == ("10.0 GiB", "+ 8.0 GiB", "18.0 GiB")


# -- after a delete, and what has changed since the read ----------------------


def _really_deletes(
    client: FakeQbitClient, *, answer_lost: bool = False
) -> None:
    """A delete takes the torrents off the list, with their files if asked."""
    sent = client.torrents_delete

    def delete(delete_files: bool, torrent_hashes: Any) -> None:
        hashes = (
            [torrent_hashes]
            if isinstance(torrent_hashes, str)
            else torrent_hashes
        )
        for item in [o for o in client.torrents if o["hash"] in hashes]:
            client.torrents.remove(item)
            if delete_files:
                os.remove(item["content_path"])
        sent(delete_files, torrent_hashes)
        if answer_lost:
            raise APIConnectionError("gone")

    client.torrents_delete = delete  # type: ignore[method-assign]


def _delete_asked(shell: Shell) -> DeleteWindow:
    _press(shell, "a", "d")
    wait(shell, 0.2)
    window = shell.stage.window
    assert isinstance(window, DeleteWindow)
    return window


def _delete_with_files(shell: Shell) -> None:
    _press(shell, "down", "down")
    # A confirmation is read before it takes the key.
    wait(shell, 0.1)
    screen(shell)
    wait(shell, 1.5)
    _press(shell, "enter")
    wait(shell, 0.2)


def _files_note(window: DeleteWindow) -> str:
    return {choice: note for choice, _, note in window.choices()}["files"]


def _hardlinked_pair(root: Path) -> FakeQbitClient:
    """Two torrents whose files are two names of the same data."""
    first = _held(root, 1, 8, folder="a", at="film.iso")
    (root / "b").mkdir()
    os.link(first["content_path"], root / "b" / "film.iso")
    second = _held(root, 2, 8, folder="b", at="film.iso")
    return _of(first, second, _witness(root))


@pytest.mark.parametrize("lost", (False, True), ids=["answered", "answer lost"])
def test_the_last_copy_is_not_said_to_free_nothing_after_a_delete(
    lost: bool, tmp_path: Path
) -> None:
    client = _hardlinked_pair(tmp_path)
    _really_deletes(client, answer_lost=lost)
    shell = _space(client, 1)
    _delete_asked(shell)
    _delete_with_files(shell)
    if lost:
        _press(shell, "escape")
    assert shell.stage.window is None

    read_again(shell)
    shell.stage.controller.clear_selection()
    shell.stage.controller.toggle_selection(_hash(2))
    _sized(shell)

    assert _figure(shell, "Deleting frees") == "+ 8.0 GiB"
    window = _delete_asked(shell)
    assert "Hardlinks are not detected." not in screen(shell)
    assert _files_note(window) == "Frees 8.0 GiB"
    _delete_with_files(shell)
    notice = shell.stage.notice
    if not lost:
        assert notice is not None and notice.text.endswith("8.0 GiB freed")


def test_a_read_under_way_at_a_delete_does_not_come_back(
    tmp_path: Path,
) -> None:
    client = _hardlinked_pair(tmp_path)
    _really_deletes(client)
    scan = _Scan()
    shell = _space(client, 1, scan=scan)
    scan.held = True
    _press(shell, "1", "4")
    work, done = scan.asked[1]
    stale = work()

    _delete_asked(shell)
    _delete_with_files(shell)
    assert shell.stage.links is None
    done(stale, None)

    assert shell.stage.links is None
    scan.run(len(scan.asked) - 1)
    read_again(shell)
    shell.stage.controller.clear_selection()
    shell.stage.controller.toggle_selection(_hash(2))
    _sized(shell)
    assert _figure(shell, "Deleting frees") == "+ 8.0 GiB"


def test_a_delete_the_server_refused_has_the_links_read_again(
    tmp_path: Path,
) -> None:
    client = _hardlinked_pair(tmp_path)

    def refused(*args: Any, **kwargs: Any) -> None:
        raise APIConnectionError("gone")

    client.torrents_delete = refused  # type: ignore[method-assign]
    scan = _Scan()
    shell = _space(client, 1, scan=scan)
    _delete_asked(shell)

    _delete_with_files(shell)

    assert len(scan.asked) == 2


def _extracted(root: Path) -> dict[str, Any]:
    """An archive of two parts, and the file taken out of it, linked."""
    folder = root / "data" / "archive"
    for name, gib in (("1.r00", 1), ("2.r01", 1), ("film.mkv", 3)):
        _file(folder / name, gib * GIB)
    _linked(folder / "film.mkv")
    return torrent(
        1,
        size=2 * GIB,
        completed=2 * GIB,
        save_path=str(root / "data"),
        content_path=str(folder),
        state="stalledUP",
        num_complete=71,
    )


def test_a_stranger_linked_beside_a_torrent_leaves_what_it_frees_unknown(
    tmp_path: Path,
) -> None:
    shell = _space(_of(_extracted(tmp_path)))

    assert _figure(shell, "Deleting frees") == "unknown"


def test_a_torrent_moved_since_the_read_is_not_taken_for_read(
    tmp_path: Path,
) -> None:
    client = _two_paths(tmp_path)
    shell = _space(client, 1, 2)
    assert _figure(shell, "Free after") == "16.0 GiB"

    client.torrents[1]["content_path"] = str(tmp_path / "moved" / "film.iso")
    read_again(shell)
    wait(shell, 0.1)
    _sized(shell)

    assert _figure(shell, "Free now") == "unknown"
    assert _figure(shell, "Free after") == "unknown"
    assert _fact(shell, "Hardlinked") == "unknown"


def test_a_cross_seed_left_out_keeps_its_file_across_instances(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("QBIT_INSTANCES", "home,attic")
    home = [
        _held(tmp_path, number, 8, folder="home", at="both.iso")
        for number in (1, 2)
    ]
    attic = [_held(tmp_path, 3, 3, linked=True, folder="attic")]
    both = _Together(home=_of(*home), attic=_of(*attic))
    both.shell.stage.scan = run_now
    _mapped(both)

    for name, number in (("home", 1), ("attic", 3)):
        both.controllers[name].toggle_selection(_hash(number))

    assert _addition(both)[1].startswith("nothing")


# -- the application ----------------------------------------------------------


async def test_the_application_reads_the_files_off_the_interface_thread(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    client = _of(_held(tmp_path, 1, 8, linked=True))
    app = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=0.05
    )
    threads: list[threading.Thread] = []

    async with app.run_test(size=(120, 36)) as pilot:

        async def until(reached: Callable[[], bool]) -> None:
            for _ in range(1500):
                if reached():
                    return
                await pilot.pause(0.02)
            raise AssertionError("never happened")

        await until(lambda: app.controller.state.status is not None)
        read = app._run_scan

        def watched(work: Callable[[], Any], done: Callable[..., None]) -> bool:
            def noted() -> Any:
                threads.append(threading.current_thread())
                # An answer of the disk is kept whatever the connection does.
                app.controller.reset_connection(HOST)
                return work()

            return read(noted, done)

        app.shell.stage.scan = watched
        await pilot.press("4")
        await until(lambda: app.shell.stage.links is not None)
        links = app.shell.stage.links

    assert threads and threading.main_thread() not in threads
    assert links is not None
    assert links.torrents[("", _hash(1))].state is LinkState.LINKED


async def test_the_application_reads_for_delete_off_the_interface_thread(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    client = _of(_held(tmp_path, 1, 8, linked=True))
    app = CanvasApp(
        client_factory=lambda: client, host=HOST, refresh_interval=0.05
    )
    threads: list[threading.Thread] = []
    answers: list[tuple[Any, Exception | None]] = []

    async with app.run_test(size=(120, 36)) as pilot:

        async def until(reached: Callable[[], bool]) -> None:
            for _ in range(1500):
                if reached():
                    return
                await pilot.pause(0.02)
            raise AssertionError("never happened")

        await until(lambda: app.controller.state.status is not None)
        read = app.shell.stage.recount

        def watched(work: Callable[[], Any], done: Callable[..., None]) -> bool:
            def noted() -> Any:
                threads.append(threading.current_thread())
                return work()

            def answered(answer: Any, error: Exception | None) -> None:
                answers.append((answer, error))
                done(answer, error)

            return read(noted, answered)

        app.shell.stage.recount = watched
        await pilot.press("4")
        await until(lambda: app.shell.stage.links is not None)
        await pilot.press("a", "d")
        await until(lambda: bool(answers))

    assert threads and threading.main_thread() not in threads
    scan, error = answers[0]
    assert error is None and isinstance(scan, HardlinkScan)

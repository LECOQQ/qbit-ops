"""What the Space page says of the links to the files of its torrents. The
files are real ones, sparse, under a temporary folder."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from qbit_core.features.hardlinks import LinkState
from qbit_ops.tui.canvas.app import CanvasApp
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import run_now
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
from tests.support import FakeQbitClient
from tests.test_tui_canvas_space import (
    GIB,
    _fact,
    _figure,
    _read,
    _sized,
)
from tests.test_tui_canvas_together import (
    _addition,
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


def test_a_count_short_of_an_unknown_says_so(tmp_path: Path) -> None:
    client = _of(
        _held(tmp_path, 1, 8, linked=True),
        _held(tmp_path, 2, 3, progress=0.5, state="stalledDL"),
    )

    shell = _space(client, 1, 2)

    assert _fact(shell, "Hardlinked") == "≥1"
    assert _figure(shell, "Deleting frees") == "unknown"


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
    wait(both.shell, 0.5)
    assert len(scan.asked) == 1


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

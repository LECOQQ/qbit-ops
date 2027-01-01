from __future__ import annotations

import asyncio
import gc
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import replace
from datetime import timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from qbittorrentapi import (
    APIConnectionError,
    Forbidden403Error,
    NotFound404Error,
)
from rich.console import Console, RenderableType
from rich.segment import Segment
from textual import events
from textual._compositor import CompositorUpdate
from textual.pilot import Pilot
from textual.screen import Screen
from textual.strip import Strip
from typer.testing import CliRunner, Result

from qbit_core.features.history import LibraryReading
from qbit_core.features.space import DiskFreeSpace, free_space_by_disk
from qbit_ops.cli.app import app as cli
from qbit_ops.cli.exit_codes import ExitCode
from qbit_ops.config import ConfigError
from qbit_ops.history_store import (
    HistoryRecorder,
    HistoryWrite,
    history_path,
    load_history,
    read_visit,
)
from qbit_ops.tui import mutations, state
from qbit_ops.tui.canvas.app import CanvasApp, run_canvas
from qbit_ops.tui.canvas.frame import Frame, width_of
from qbit_ops.tui.canvas.pages.torrents import TorrentsPage
from qbit_ops.tui.canvas.pages.torrents_data import ORDERS
from qbit_ops.tui.canvas.palettes import DEFAULT_PALETTE, PALETTES
from qbit_ops.tui.canvas.screen import CanvasScreen, _Line
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.windows.delete import DeleteWindow
from tests.canvas_app import settled
from tests.canvas_app import until as _until
from tests.canvas_exit_probe import LOCAL
from tests.canvas_library import HOST, library_client, torrent
from tests.integration._bencode import bencode
from tests.support import FakeQbitClient

pytestmark = pytest.mark.tui

SIZE = (120, 36)


def _app(client: FakeQbitClient, **fields: Any) -> CanvasApp:
    settings = {"refresh_interval": 60.0, "host": HOST, **fields}
    return CanvasApp(client_factory=lambda: client, **settings)


def _screen(app: CanvasApp) -> str:
    return "\n".join(
        app.canvas.render_line(row).text for row in range(app.size.height)
    )


async def test_the_library_shows_and_the_keys_answer() -> None:
    kept: list[str] = []
    app = _app(
        library_client(), keep_theme=lambda name: kept.append(name) is None
    )
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        assert "1 download stalled" in _screen(app)

        await pilot.press("t", "down", "enter")
        assert len(kept) == 1

        await pilot.click(offset=(16, 0))
        await _until(pilot, lambda: app.shell.page.title == "Torrents")

        await pilot.press("q")
    assert app.return_code == 0


@pytest.mark.parametrize("asked", ["1", ""])
async def test_it_opens_where_the_terminal_asks_for_no_colour(
    monkeypatch: pytest.MonkeyPatch, asked: str
) -> None:
    monkeypatch.setenv("NO_COLOR", asked)
    app = _app(library_client())
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        for number in "23451":
            await pilot.press(number)
        # A larger terminal asks for lines the last image does not hold.
        await pilot.resize_terminal(160, 45)
        await pilot.press("q")
    assert app.return_code == 0


def _in_a_terminal(
    asked: dict[str, str], home: Path, awaited: bytes
) -> tuple[int, bytes]:
    """Open the canvas in a pseudo-terminal, wait for `awaited` then quit."""
    import fcntl
    import select
    import struct
    import termios

    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("QBIT_", "XDG_"))
        and name not in ("COLUMNS", "LINES", "NO_COLOR", "COLORTERM")
    }
    environment |= {"HOME": str(home), "TERM": "xterm-256color", **asked}
    # One named file, so the `.env` of the checkout is left unread.
    environment["QBIT_OPS_ENV_FILE"] = str(home / "absent.env")
    ours, theirs = os.openpty()
    fcntl.ioctl(theirs, termios.TIOCSWINSZ, struct.pack("4H", 36, 120, 0, 0))
    probe = subprocess.Popen(
        [sys.executable, "-m", "tests.canvas_terminal_probe"],
        cwd=Path(__file__).parents[1],
        env=environment,
        stdin=theirs,
        stdout=theirs,
        stderr=theirs,
        start_new_session=True,
    )
    os.close(theirs)
    shown, asked_to_leave = b"", False
    deadline = time.monotonic() + 30
    try:
        # What is printed is read to the end, or the probe blocks on writing.
        while time.monotonic() < deadline:
            if not select.select([ours], [], [], 0.1)[0]:
                if probe.poll() is not None:
                    break
                continue
            try:
                chunk = os.read(ours, 65536)
            except OSError:  # Linux, once the other end is closed
                break
            if not chunk:
                break
            shown += chunk
            if not asked_to_leave and awaited in shown:
                asked_to_leave = True
                os.write(ours, b"q")
        try:
            probe.wait(timeout=5)
        except subprocess.TimeoutExpired:  # what it showed tells why
            probe.kill()
            probe.wait()
        return probe.returncode, shown
    finally:
        probe.kill()
        os.close(ours)


@pytest.mark.skipif(sys.platform == "win32", reason="needs a pseudo-terminal")
@pytest.mark.parametrize(
    "asked",
    [{"NO_COLOR": "1"}, {"TERM": "dumb"}],
    ids=["no-colour", "dumb-terminal"],
)
def test_it_opens_in_a_terminal_that_asks_for_less(
    tmp_path: Path, asked: dict[str, str]
) -> None:
    code, shown = _in_a_terminal(asked, tmp_path, b"United States")

    assert b"United States" in shown, shown[-2000:]
    assert code == 0, shown[-2000:]


class _Terminal:
    """The characters a terminal holds, and the cells sent to it."""

    _TOKEN = re.compile(r"\x1b\[(\d+);(\d+)H|\x1b\[[\d;]*m|(.)", re.S)

    def __init__(self) -> None:
        self.cells: dict[tuple[int, int], str] = {}
        self.sent: list[tuple[int, int]] = []
        self._row = self._column = 0

    def feed(self, data: str) -> None:
        for row, column, character in self._TOKEN.findall(data):
            if row:
                self._row, self._column = int(row) - 1, int(column) - 1
            elif character == "\n":
                self._row += 1
            elif character:
                size = width_of(character)
                for part, held in enumerate((character, "")[:size]):
                    self.cells[self._row, self._column + part] = held
                    self.sent.append((self._row, self._column + part))
                self._column += size

    def line(self, row: int) -> str:
        return "".join(self.cells[row, column] for column in range(SIZE[0]))


class _ShownApp(CanvasApp):
    """The application, what it writes kept in a terminal of its own."""

    terminal: _Terminal

    def _display(
        self, screen: Screen[Any], renderable: RenderableType | None
    ) -> None:
        if isinstance(renderable, CompositorUpdate):
            self.terminal.feed(renderable.render_segments(self.console))
        super()._display(screen, renderable)


@pytest.mark.parametrize(
    ("before", "after"),
    [("1.0 MiB", "2.0 MiB"), ("日本語", "語日本"), ("a日b", "日ab")],
    ids=["figures", "wide", "wide moved"],
)
async def test_a_line_changed_in_several_places_is_sent_once(
    monkeypatch: pytest.MonkeyPatch, before: str, after: str
) -> None:
    app = _ShownApp(
        client_factory=library_client,
        refresh_interval=60.0,
        clock=lambda: 100.0,
    )
    app.terminal = _Terminal()
    images = []
    for said in (before, after):
        image = Frame(*SIZE, PALETTES[DEFAULT_PALETTE])
        for column in (4, 40, 90):
            image.write(column, 7, said)
        images.append(image)
    async with app.run_test(size=SIZE) as pilot:
        for image in images:
            monkeypatch.setattr(app.shell, "draw", lambda *size, i=image: i)
            app.terminal.sent.clear()
            app.canvas.paint()
            await _until(
                pilot,
                lambda i=image: (
                    app.terminal.line(7).rstrip() == i.text().split("\n")[7]
                ),
            )
        sent = app.terminal.sent

    assert len(sent) == len(set(sent))
    assert {row for row, _ in sent} == {7}


async def test_a_search_is_typed_and_pasted() -> None:
    app = _app(library_client())
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        await pilot.press("slash", *"q-4", "backspace", "backspace")
        await pilot.press("backspace", *"Iso", "space")
        assert "/ Iso ▏" in _screen(app)

        app.canvas.post_message(events.Paste("example-3"))
        await _until(pilot, lambda: "example-1.iso" not in _screen(app))

        assert "example-3.iso" in _screen(app)
        await pilot.press("enter", "q")
    assert app.return_code == 0


async def test_the_pause_of_a_search_starts_with_the_last_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = library_client(torrents=[torrent(k) for k in range(2_000)])
    ticks, searches = [100.0], []
    app = _app(client, clock=lambda: ticks[0])
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "seedbox" in _screen(app))
        await pilot.press("slash")
        monkeypatch.setattr(app.controller, "set_search", searches.append)
        for key, gap in (("a", 5.0), ("b", 0.1), ("c", 0.1)):
            ticks[0] += gap
            app.canvas.on_key(events.Key(key, key))
        assert searches == []

        ticks[0] += 0.2
        await _until(pilot, lambda: searches == ["abc"])


async def test_a_torrent_is_added_away_from_the_image() -> None:
    client = library_client()
    answer, add = threading.Event(), client.torrents_add

    def slow(**kwargs: Any) -> Any:
        answer.wait(5)
        return add(**kwargs)

    client.torrents_add = slow  # type: ignore[method-assign]
    app = _app(client)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        magnet = f"magnet:?xt=urn:btih:{'ab' * 20}&dn=Demo"
        app.canvas.post_message(events.Paste(magnet))
        await _until(pilot, lambda: "Demo" in _screen(app))
        reads = client.sync_maindata_calls

        await pilot.press("enter", "enter")
        await _until(pilot, lambda: "Adding" in _screen(app))
        answer.set()
        await _until(pilot, lambda: "Added Demo" in _screen(app))
        await _until(pilot, lambda: client.sync_maindata_calls > reads)

    assert [name for name, *_ in client.calls].count("torrents_add") == 1


async def test_an_addition_that_waits_ends_with_the_tui() -> None:
    client = library_client()
    answer, maindata = threading.Event(), client.sync_maindata

    def slow(rid: str | int = 0) -> dict[str, Any]:
        answer.wait(5)
        return maindata(rid)

    app = _app(client)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        magnet = f"magnet:?xt=urn:btih:{'ab' * 20}&dn=Demo"
        app.canvas.post_message(events.Paste(magnet))
        await _until(pilot, lambda: "Demo" in _screen(app))
        client.sync_maindata = slow  # type: ignore[method-assign]
        app.shell.stage.refresh()
        await pilot.press("enter")
        await _until(pilot, lambda: "Adding" in _screen(app))
        app.exit()
        answer.set()

    assert "torrents_add" not in [name for name, *_ in client.calls]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes")
async def test_a_pipe_given_to_add_does_not_hold_the_next_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipe = tmp_path / "pipe.zip"
    os.mkfifo(pipe)
    folder = tmp_path / "batch"
    folder.mkdir()
    info = {"name": "a", "length": 1, "piece length": 1, "pieces": b"0" * 20}
    (folder / "a.torrent").write_bytes(bencode({"info": info}))
    ended: list[Path] = []
    real = mutations.read_torrent_import

    def read(source: Path, **options: Any) -> Any:
        try:
            return real(source, **options)
        finally:
            ended.append(source)

    monkeypatch.setattr(mutations, "read_torrent_import", read)
    app = _app(library_client())
    async with app.run_test(size=SIZE) as pilot:
        try:
            await _until(pilot, lambda: "United States" in _screen(app))
            app.canvas.post_message(events.Paste(str(pipe)))
            await _until(pilot, lambda: ended == [pipe])
            app.canvas.post_message(events.Paste(str(folder)))
            await _until(pilot, lambda: "1 new torrent" in _screen(app))
        finally:
            if not ended:
                # A writer that comes and goes lets the reader out.
                with suppress(OSError):
                    os.close(os.open(pipe, os.O_WRONLY | os.O_NONBLOCK))


async def test_another_instance_opens_without_the_sheet_of_the_first() -> None:
    first, second = library_client(), library_client()
    app = _app(first, connect=lambda name: (lambda: second, HOST))
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        await pilot.press("+")
        former = app.shell.stage
        assert former.window is not None
        app.show_instance("other")

        # Its work asks whether it is still open before it sends anything.
        assert former.window is app.shell.stage.window is None


async def test_the_end_of_some_work_goes_to_who_asked() -> None:
    ended: list[tuple[Any, ...]] = []
    app = _app(library_client())
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        run = app.shell.stage.run
        assert run(lambda: 1, lambda *end: ended.append(("first", *end)))
        (worker,) = [work for work in app.workers if work.name == "work"]
        while not worker.is_finished:
            await asyncio.sleep(0)
        # Its thread is over, and nobody was told yet.
        assert not run(lambda: 2, lambda *end: ended.append(("second", *end)))
        await _until(pilot, lambda: bool(ended))

    assert ended[0] == ("first", 1, None)


async def test_some_work_ends_whatever_the_connection_became() -> None:
    ended: list[tuple[Any, ...]] = []
    answer = threading.Event()
    app = _app(library_client())
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        run = app.shell.stage.run
        assert run(lambda: answer.wait(5), lambda *end: ended.append(end))
        app.controller.reset_connection(HOST)
        answer.set()
        await _until(pilot, lambda: bool(ended))

        assert run(lambda: 2, lambda *end: None)


async def test_the_image_follows_the_size_of_the_terminal() -> None:
    app = _app(library_client())
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        await pilot.resize_terminal(70, 24)
        await _until(pilot, lambda: "80 x 24" in _screen(app))
        await pilot.resize_terminal(150, 44)
        await _until(pilot, lambda: "United States" in _screen(app))
        assert app.canvas.render_line(0).cell_length == 150


async def test_a_slow_instance_is_never_asked_twice_at_once() -> None:
    client = library_client()
    asked, answer = [], threading.Event()
    maindata = client.sync_maindata

    def slow(rid: str | int = 0) -> dict[str, Any]:
        asked.append(rid)
        answer.wait(5)
        return maindata(rid)

    client.sync_maindata = slow  # type: ignore[method-assign]
    app = _app(client, refresh_interval=0.02)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: bool(asked))
        await pilot.pause(0.3)
        during = len(asked)
        waiting = [worker.name for worker in app.workers]
        answer.set()
        await _until(pilot, lambda: "example-1.iso" in _screen(app))
    assert during == 1
    assert waiting == ["refresh"]


async def test_peers_are_read_only_while_they_show() -> None:
    client = library_client()
    app = _app(client, refresh_interval=0.05)

    def peers_read() -> int:
        return sum(name == "sync_torrent_peers" for name, *_ in client.calls)

    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: peers_read() > 1)
        await pilot.press("2")
        await pilot.pause(0.2)
        before, refreshes = peers_read(), client.sync_maindata_calls
        await _until(pilot, lambda: client.sync_maindata_calls > refreshes + 3)
        assert peers_read() == before


async def test_a_terminal_without_the_focus_gets_one_image_a_second(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, images = 100.0, 0
    app = _app(library_client(), clock=lambda: now)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        draw = app.shell.draw

        def counted(width: int, height: int) -> Frame:
            nonlocal images
            images += 1
            return draw(width, height)

        monkeypatch.setattr(app.shell, "draw", counted)

        def drawn(seconds: int) -> int:
            """The images of so many seconds, the globe turning."""
            nonlocal now, images
            images = 0
            for _ in range(20 * seconds):
                now += 0.05
                app.canvas.tick()
            return images

        assert drawn(5) > 12
        app.post_message(events.AppBlur())
        await _until(pilot, lambda: not app.app_focus)
        assert 4 <= drawn(5) <= 6

        # What is read meanwhile is kept, and waits for the next image.
        images, read = 0, app.controller.state.visible
        app._refresh_library()
        await _until(pilot, lambda: app.controller.state.visible is not read)
        await pilot.pause(0.05)
        assert images == 0

        app.post_message(events.AppFocus())
        await _until(pilot, lambda: app.app_focus)
        assert images
        assert drawn(5) > 12


async def test_peers_are_read_on_the_way_back_to_the_globe() -> None:
    client = library_client()
    answer, maindata = threading.Event(), client.sync_maindata

    def slow(rid: str | int = 0) -> dict[str, Any]:
        answer.wait(5)
        return maindata(rid)

    client.sync_maindata = slow  # type: ignore[method-assign]
    app = _app(client)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        answer.set()
        await _until(
            pilot, lambda: app.controller.state.instance_stats is not None
        )
        await pilot.pause(0.1)
        await pilot.press("1")
        await _until(pilot, lambda: "United States" in _screen(app))
    assert client.sync_maindata_calls == 1


async def test_quitting_does_not_wait_for_the_peers_of_every_torrent() -> None:
    client = library_client(
        torrents=[torrent(k, upspeed=9, num_leechs=1) for k in range(20)]
    )
    asked, answer = [], threading.Event()

    def slow(*, torrent_hash: str) -> dict[str, Any]:
        asked.append(torrent_hash)
        answer.wait(5)
        return {"peers": {}}

    client.sync_torrent_peers = slow  # type: ignore[method-assign]
    app = _app(client)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: bool(asked))
        await pilot.press("q")
        answer.set()
    await asyncio.sleep(0.3)
    assert len(asked) == 1


async def test_the_space_freed_is_read_while_the_list_sorts_by_it() -> None:
    # Both lie loose in one folder: only their file lists tell them apart.
    client = library_client(
        torrents=[
            torrent(
                n,
                save_path="/data",
                content_path="/data",
                completed=2048 * n,
            )
            for n in (1, 2)
        ]
    )
    client.files_by_hash = {
        one["hash"]: [one["name"]] for one in client.torrents
    }
    app = _app(client, refresh_interval=0.05)

    def files_read() -> int:
        return sum(name == "torrents_files" for name, *_ in client.calls)

    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        await _until(pilot, lambda: "example-1.iso" in _screen(app))
        assert files_read() == 0
        page = app.shell.page
        assert isinstance(page, TorrentsPage)
        order = next(order for order in ORDERS if order.field == "freed")
        page.sort_by(order)
        await _until(pilot, lambda: "4.0 KiB" in _screen(app))
        refreshes = client.sync_maindata_calls
        await _until(pilot, lambda: client.sync_maindata_calls > refreshes + 3)
        assert files_read() == 2
        page.sort_by(ORDERS[0])
        await _until(pilot, lambda: app.controller.state.estimate.value is None)


_BY_FREED = next(order for order in ORDERS if order.field == "freed")


def _loose(number: int, folder: str) -> dict[str, Any]:
    """A torrent without a root folder: only its file list says what it
    holds."""
    return torrent(
        number, save_path=folder, content_path=folder, completed=2048 * number
    )


async def _refreshes(
    pilot: Pilot[None], client: FakeQbitClient, more: int = 3
) -> None:
    seen = client.sync_maindata_calls
    await _until(pilot, lambda: client.sync_maindata_calls > seen + more)


async def _sorted_by_freed(pilot: Pilot[None], app: CanvasApp) -> None:
    await pilot.press("2")
    await _until(pilot, lambda: "example-1.iso" in _screen(app))
    page = app.shell.page
    assert isinstance(page, TorrentsPage)
    page.sort_by(_BY_FREED)


async def test_a_file_renamed_is_seen_once_its_list_has_aged() -> None:
    other = torrent(2, save_path="/data", content_path="/data/x.mkv")
    client = library_client(torrents=[_loose(1, "/data"), other])
    loose = client.torrents[0]["hash"]
    client.files_by_hash = {loose: ["x.mkv"]}
    later = [0.0]
    app = _app(
        client,
        refresh_interval=0.05,
        clock=lambda: time.monotonic() + later[0],
    )

    def files_read() -> int:
        return sum(name == "torrents_files" for name, *_ in client.calls)

    async with app.run_test(size=SIZE) as pilot:
        await _sorted_by_freed(pilot, app)
        await _until(pilot, lambda: "nothing, shared" in _screen(app))

        # The content path stays the folder: nothing listed says it.
        client.files_by_hash = {loose: ["y.mkv"]}
        await _refreshes(pilot, client)
        assert files_read() == 1
        later[0] += 240
        await _until(pilot, lambda: "nothing, shared" not in _screen(app))

        client.files_by_hash = {loose: ["x.mkv"]}
        later[0] += 240
        await _until(pilot, lambda: "nothing, shared" in _screen(app))


async def test_a_list_refused_is_asked_again_once_it_has_aged() -> None:
    client = library_client(torrents=[_loose(1, "/data"), _loose(2, "/data")])
    client.files_by_hash = {
        one["hash"]: [one["name"]] for one in client.torrents
    }
    answer, refused = client.torrents_files, client.torrents[0]["hash"]

    def refusing(torrent_hash: str) -> list[dict[str, Any]]:
        if torrent_hash == refused:
            raise NotFound404Error
        return answer(torrent_hash)

    client.torrents_files = refusing  # type: ignore[method-assign]
    later = [0.0]
    app = _app(
        client,
        refresh_interval=0.05,
        clock=lambda: time.monotonic() + later[0],
    )

    async with app.run_test(size=SIZE) as pilot:
        await _sorted_by_freed(pilot, app)
        await _until(pilot, lambda: "unknown" in _screen(app))

        client.torrents_files = answer  # type: ignore[method-assign]
        later[0] += 240
        await _until(pilot, lambda: "unknown" not in _screen(app))


async def test_an_estimate_back_after_leaving_the_order_is_dropped() -> None:
    client = library_client(torrents=[_loose(1, "/data"), _loose(2, "/data")])
    files = client.torrents_files
    asked: list[str] = []
    answer, answered = threading.Event(), threading.Event()

    def slow(torrent_hash: str) -> list[dict[str, Any]]:
        asked.append(torrent_hash)
        answer.wait(5)
        if len(asked) == 2:
            answered.set()
        return files(torrent_hash)

    client.torrents_files = slow  # type: ignore[method-assign]
    app = _app(client, refresh_interval=0.05)

    async with app.run_test(size=SIZE) as pilot:
        await _sorted_by_freed(pilot, app)
        await _until(pilot, lambda: bool(asked))
        page = app.shell.page
        assert isinstance(page, TorrentsPage)
        page.sort_by(ORDERS[0])
        await pilot.pause(0.2)
        answer.set()
        await _until(pilot, answered.is_set)
        await _refreshes(pilot, client)

        assert app.controller.state.estimate.value is None


async def test_one_list_without_an_answer_keeps_the_other_figures() -> None:
    alone = torrent(
        3, save_path="/other", content_path="/other/film", completed=4096
    )
    client = library_client(
        torrents=[_loose(1, "/data"), _loose(2, "/data"), alone]
    )
    files, silent = client.torrents_files, client.torrents[0]["hash"]

    def no_answer(torrent_hash: str) -> list[dict[str, Any]]:
        if torrent_hash == silent:
            raise APIConnectionError("cut")
        return files(torrent_hash)

    client.torrents_files = no_answer  # type: ignore[method-assign]
    app = _app(client, refresh_interval=0.05)

    async with app.run_test(size=SIZE) as pilot:
        await _sorted_by_freed(pilot, app)
        await _until(pilot, lambda: "unknown" in _screen(app))
        await _refreshes(pilot, client)

        assert "not read yet" not in _screen(app)
        estimate = app.controller.state.estimate.current
        assert estimate is not None
        assert estimate.freed[alone["hash"]] == 4096


async def test_the_space_freed_follows_each_refresh() -> None:
    client = library_client(torrents=[_loose(1, "/data"), _loose(2, "/data")])
    grown = client.torrents[0]
    for one in client.torrents:
        client.files_by_hash[one["hash"]] = [one["name"]]
    app = _app(client, refresh_interval=0.05)

    def figure() -> int | None:
        estimate = app.controller.state.estimate.current
        return None if estimate is None else estimate.freed[grown["hash"]]

    async with app.run_test(size=SIZE) as pilot:
        await _sorted_by_freed(pilot, app)
        await _until(pilot, lambda: figure() == 2048)
        grown["completed"] = 1024**3

        await _until(pilot, lambda: figure() == 1024**3)


async def test_peers_that_cannot_be_read_stop_nothing() -> None:
    client = library_client()
    app = _app(client, refresh_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        client.peers_error = ConnectionError("refused")
        await _until(pilot, lambda: "could not be read" in _screen(app))
        assert "United States" not in _screen(app)
        assert "example-1.iso" in _screen(app)
        assert "×" not in app.canvas.render_line(0).text

        client.peers_error = None
        await _until(pilot, lambda: "United States" in _screen(app))


async def test_turning_the_globe_leaves_the_clipboard_alone() -> None:
    app = _app(library_client())
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        await pilot.mouse_down(offset=(45, 12))
        await pilot.hover(offset=(70, 20))
        await pilot.mouse_up(offset=(70, 20))
        await pilot.press("ctrl+c")
        assert not app.screen.get_selected_text()
        assert app.clipboard == ""


async def test_an_instance_that_does_not_answer_is_said() -> None:
    def refuse() -> FakeQbitClient:
        raise ConnectionError("refused")

    app = CanvasApp(client_factory=refuse, host=HOST, refresh_interval=60)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "×" in app.canvas.render_line(0).text)
        await pilot.press("q")
    assert app.return_code == 0


async def test_a_defect_while_applying_a_reading_is_shown_not_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(library_client())

    def defect(result: object) -> None:
        raise RuntimeError("'str' object has no attribute 'keys'")

    monkeypatch.setattr(app.controller, "apply_refresh_success", defect)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "Restart qbit-ops." in _screen(app))
        seen = _screen(app)
        assert "Internal error  RuntimeError. Restart qbit-ops." in seen
        assert "'str'" not in seen and "no attribute" not in seen


async def test_only_reading_calls_reach_the_instance() -> None:
    client = library_client()
    app = _app(client, refresh_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "United States" in _screen(app))
        keys = "2 down right s down enter slash e enter 3 4 5 1 down i enter ?"
        await pilot.press(*keys.split())

    assert {name for name, *_ in client.calls} <= {
        "app_version",
        "app_web_api_version",
        "sync_maindata",
        "sync_torrent_peers",
        "torrents_info",
        "torrents_trackers",
        "app_default_save_path",
        "app_get_free_space_at_path",
        "transfer_info",
        "app_preferences",
    }


def _data_read(app: CanvasApp) -> bool:
    state = app.controller.state
    return all(
        reading.value is not None
        for reading in (
            state.history,
            state.changes,
            state.space,
            state.free_space,
            state.trackers,
        )
    )


@pytest.fixture
def own_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    return tmp_path


async def test_the_data_beside_the_library_enters_the_state(
    own_state: Path,
) -> None:
    app = _app(library_client(), refresh_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: _data_read(app))
        await _until(pilot, lambda: app.instances.value is not None)
        state = app.controller.state
        assert state.history_recording is True
        assert state.load is not None


async def test_a_folder_new_in_use_has_every_folder_read_again_once(
    own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Figures of two moments would show one disk as two."""
    answer = FakeQbitClient.app_get_free_space_at_path

    def slowly(client: FakeQbitClient, path: str) -> object:
        # The library is refreshed while the folders are read.
        time.sleep(0.4)
        return answer(client, path)

    client = library_client(
        api_version="2.16.0",
        torrents=[torrent(1, save_path="/data/films")],
    )
    paths = ["/data", "/data/films", "/data/new"]
    client.free_space_at = dict.fromkeys(paths, 500 * 1024**3)
    app = _app(client, refresh_interval=0.05)

    def read() -> tuple[DiskFreeSpace, ...]:
        return app.controller.state.free_space.value or ()

    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: len(read()) == 2)
        monkeypatch.setattr(
            FakeQbitClient, "app_get_free_space_at_path", slowly
        )
        client.calls.clear()
        client.free_space_at = dict.fromkeys(paths, 498 * 1024**3)
        client.torrents.append(torrent(9, save_path="/data/new"))
        await _until(pilot, lambda: len(read()) == 3)
        # Longer than what starts the reads that are due.
        await pilot.pause(1.2)

    assert free_space_by_disk(read()) == (
        DiskFreeSpace("/data", 498 * 1024**3),
    )
    asked = [
        call[2]["path"]
        for call in client.calls
        if call[0] == "app_get_free_space_at_path"
    ]
    assert sorted(asked) == paths


async def test_a_folder_new_in_use_that_is_refused_is_asked_for_once(
    own_state: Path,
) -> None:
    client = library_client(
        api_version="2.16.0", torrents=[torrent(1, save_path="/data")]
    )
    client.free_space_at = {"/data": 1, "/new": Forbidden403Error("No")}
    app = _app(client, refresh_interval=60)

    async with app.run_test(size=SIZE) as pilot:
        await _until(
            pilot, lambda: bool(app.controller.state.free_space.current)
        )
        client.calls.clear()
        client.torrents.append(torrent(9, save_path="/new"))
        app._refresh_library()
        await _until(
            pilot, lambda: app.controller.state.free_space.current is None
        )
        # Twice what starts the reads that are due.
        await pilot.pause(2.2)

    asked = [call[0] for call in client.calls]
    assert asked.count("app_default_save_path") == 1


async def test_the_history_is_recorded_and_written_on_the_way_out(
    own_state: Path,
) -> None:
    client = library_client()
    app = _app(client, refresh_interval=0.05)

    async def refreshed(pilot: Pilot[None], times: int) -> None:
        done = client.sync_maindata_calls
        await _until(pilot, lambda: client.sync_maindata_calls >= done + times)

    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: _data_read(app))
        await _until(
            pilot, lambda: app.controller.state.history_write is not None
        )
        # What the trackers answered is written as soon as it is known.
        await refreshed(pilot, 3)
        first = load_history(history_path(HOST))
        await pilot.pause(1.1)
        await refreshed(pilot, 2)
        await pilot.press("q")
    # Held back by the one write a minute, until the application leaves.
    assert load_history(history_path(HOST)) == first
    # Not the deadline of a quit, which a busy machine can spend on one write.
    app.close_history(30)
    last = load_history(history_path(HOST))
    assert last.state is not None and first.state is not None
    assert last.state.seen_at > first.state.seen_at


@pytest.fixture
def collected_again() -> Iterator[None]:
    """What `run_canvas` hides from the garbage collector is shown again."""
    gc.unfreeze()
    yield
    gc.unfreeze()


def test_the_garbage_collector_does_not_go_through_the_program(
    collected_again: None, own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[bool, bool]] = []

    def run(app: CanvasApp) -> None:
        objects = gc.get_objects()
        seen.append(
            (
                any(each is CanvasApp for each in objects),
                any(each is app for each in objects),
            )
        )

    monkeypatch.setattr(CanvasApp, "run", run)
    run_canvas(client_factory=library_client, host=HOST, refresh_interval=60)

    # What it holds of the instance still is.
    assert seen == [(False, True)]


async def test_a_line_is_freed_as_soon_as_another_replaces_it() -> None:
    """Without a pass of the garbage collector, which would stop the
    drawing to look for it."""

    def lines() -> int:
        return sum(isinstance(each, Strip) for each in gc.get_objects())

    app = _app(library_client())
    async with app.run_test(size=(120, 36)) as pilot:
        await settled(pilot, app)
        gc.collect()
        gc.disable()
        try:
            before = lines()
            for _ in range(5):
                await pilot.press("left")
                await pilot.pause(0.1)
            # One image at most is on its way out.
            assert lines() <= before + 36
        finally:
            gc.enable()


def test_what_a_later_textual_asks_of_a_cut_is_passed_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = []

    def divide(line: Strip, cuts: list[int], first: int, *, last: int) -> Any:
        asked.append((cuts, first, last))
        return [line]

    monkeypatch.setattr(Strip, "divide", divide)
    _Line([Segment("line")], 4).divide([1, 4], 2, last=3)

    assert asked == [([1, 4], 2, 3)]


def test_leaving_the_canvas_writes_the_reading_held_back(
    collected_again: None, own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held: list[int] = []

    def run(app: CanvasApp) -> None:
        controller = app.controller
        result = controller.collect_refresh()
        controller.apply_refresh_success(result)
        controller.history_job(result)()
        at = result.status.generated_at + timedelta(seconds=5)
        result = replace(result, status=replace(result.status, generated_at=at))
        # Less than a minute after the write: the recorder holds it.
        controller.history_job(result)()
        held.append(int(at.timestamp()))

    close = CanvasApp.close_history
    monkeypatch.setattr(CanvasApp, "run", run)
    # Not the deadline of a quit, which a busy machine can spend on one write.
    monkeypatch.setattr(CanvasApp, "close_history", lambda app: close(app, 30))
    run_canvas(client_factory=library_client, host=HOST, refresh_interval=60)

    written = load_history(history_path(HOST))
    assert written.state is not None
    assert written.state.seen_at == held[0]


def test_a_history_that_fails_to_close_leaves_none_of_the_others_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(library_client(), connect=lambda name: (library_client, name))
    for host in ("one.example", "two.example"):
        app._member(host)
    closed: list[str | None] = []
    raised: list[BaseException | None] = []

    def close(controller: state.TuiController) -> None:
        closed.append(controller._host)
        raise RuntimeError(controller._host)

    monkeypatch.setattr(state.TuiController, "close_history", close)
    monkeypatch.setattr(
        threading, "excepthook", lambda thread: raised.append(thread.exc_value)
    )
    app.close_history(30)

    # The instance of the launch first: what is late is left unwritten.
    assert closed == [HOST, "one.example", "two.example"]
    assert len(raised) == 1


async def test_an_instance_that_stops_answering_is_recorded(
    own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = library_client()
    app = _app(client, refresh_interval=0.05)

    def down(*args: Any, **kwargs: Any) -> Any:
        raise APIConnectionError("refused")

    def recorded() -> list[str]:
        return [e.kind for e in load_history(history_path(HOST)).events]

    async with app.run_test(size=SIZE) as pilot:
        await _until(
            pilot, lambda: app.controller.state.history_write is not None
        )
        monkeypatch.setattr(client, "transfer_info", down)
        await _until(pilot, lambda: "instance_silent" in recorded())
        await pilot.press("q")


async def test_what_the_trackers_said_waits_for_the_recording_under_way(
    own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = library_client()
    app = _app(client, refresh_interval=0.05)
    entered, release = threading.Event(), threading.Event()
    observe = HistoryRecorder.observe

    def slow(recorder: HistoryRecorder, reading: LibraryReading) -> None:
        entered.set()
        release.wait(10)
        observe(recorder, reading)

    async with app.run_test(size=SIZE) as pilot:
        state = app.controller.state
        await _until(
            pilot,
            lambda: _data_read(app) and state.history_write is not None,
        )
        monkeypatch.setattr(HistoryRecorder, "observe", slow)
        await _until(pilot, entered.is_set)
        read, history = state.trackers.current, state.history.value
        assert read is not None
        assert history is not None and history.state is not None
        gone = frozenset({next(iter(history.state.counters))})
        app.controller.apply_trackers(replace(read, unregistered=gone))
        done = client.sync_maindata_calls
        await _until(pilot, lambda: client.sync_maindata_calls >= done + 3)
        release.set()

        def told() -> bool:
            written = state.history.value
            assert written is not None and written.state is not None
            return written.state.unregistered == gone

        await _until(pilot, told)
        await pilot.press("q")


async def test_quitting_from_the_history_notes_the_visit_for_the_next_one(
    own_state: Path,
) -> None:
    app = _app(library_client(), refresh_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: _data_read(app))
        await pilot.press("5")
        await _until(pilot, lambda: "History" in _screen(app))
        assert read_visit(HOST) is None
        await pilot.press("q")
    noted = read_visit(HOST)
    assert noted is not None

    again = _app(library_client(), refresh_interval=0.05)
    async with again.run_test(size=SIZE) as pilot:
        await _until(
            pilot, lambda: again.controller.state.history_seen == noted
        )


async def test_another_instance_notes_the_visit_of_the_one_left(
    own_state: Path,
) -> None:
    other = "http://other.example:8080"
    app = _app(
        library_client(),
        refresh_interval=0.05,
        connect=lambda name: (library_client, other),
    )
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: _data_read(app))
        await pilot.press("5")
        await _until(pilot, lambda: "History" in _screen(app))

        app.show_instance("other")

        assert read_visit(HOST) is not None
        assert read_visit(other) is None


async def test_history_turned_off_writes_nothing(
    own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("qbit_ops.tui.state.chosen_keep_history", lambda: "off")
    client = library_client()
    app = _app(client, refresh_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await _until(
            pilot, lambda: app.controller.state.history_recording is False
        )
        refreshes = client.sync_maindata_calls
        await _until(pilot, lambda: client.sync_maindata_calls > refreshes + 3)
    app.close_history()
    assert app.controller.state.history_write is None


async def test_a_history_that_cannot_be_written_is_said_once(
    own_state: Path,
) -> None:
    # A file where the directory of the state should be.
    (own_state / "qbit-ops").write_text("")
    app = _app(library_client(), refresh_interval=0.05)
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, lambda: "History not recorded" in _screen(app))
        assert "example-1.iso" in _screen(app)
        state = app.controller.state
        assert state.history_write is HistoryWrite.UNWRITABLE


async def test_the_answer_of_an_instance_never_reaches_another(
    own_state: Path,
) -> None:
    first, second = library_client(), library_client(torrents=[torrent(9)])
    asked, answer = threading.Event(), threading.Event()
    trackers = first.torrents_info

    def slow(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        asked.set()
        answer.wait(5)
        return trackers(*args, **kwargs)

    first.torrents_info = slow  # type: ignore[method-assign]
    app = _app(
        first,
        refresh_interval=0.05,
        connect=lambda name: (lambda: second, "https://other.example"),
    )
    async with app.run_test(size=SIZE) as pilot:
        await _until(pilot, asked.is_set)
        former = app.controller
        app.show_instance("other")
        answer.set()
        await _until(pilot, lambda: _data_read(app))
        status = app.controller.state.status
        assert app.controller is not former
        assert status is not None and status.counts.total == 1
        # The read under way was given up: nothing more was asked for it.
        assert former.state.trackers.value is None
        status = former.state.status
        assert status is not None and status.counts.total == 5


async def test_a_crash_trace_shows_no_local_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def defect(*args: object) -> None:
        held = "local-value"
        raise RuntimeError(f"provoked by {len(held)}")

    app = _app(library_client())
    printed = StringIO()
    render_trace = app._fatal_error

    def fatal_error() -> None:
        render_trace()
        console = Console(file=printed, width=300, color_system=None)
        for renderable in app._exit_renderables:
            console.print(renderable)

    monkeypatch.setattr(app, "_fatal_error", fatal_error)
    with pytest.raises(RuntimeError, match="provoked"):
        async with app.run_test(size=SIZE) as pilot:
            monkeypatch.setattr(app.shell, "press_key", defect)
            await pilot.press("i")

    assert "provoked by 11" in printed.getvalue()
    assert "local-value" not in printed.getvalue().replace(
        'held = "local-value"', ""
    )


def _seconds_to_leave(blocked: str, home: Path) -> tuple[float, float]:
    """Quit a canvas whose `blocked` read never answers, in a process of
    its own: what leaving took, then closing the history."""
    environment = {
        **os.environ,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "config"),
        "XDG_STATE_HOME": str(home / "state"),
    }
    probe = subprocess.Popen(
        [sys.executable, "-m", "tests.canvas_exit_probe", blocked],
        cwd=Path(__file__).parents[1],
        env=environment,
        stdout=subprocess.PIPE,
        text=True,
    )
    # A read that is never reached must fail the test, not hang it.
    watchdog = threading.Timer(30, probe.kill)
    watchdog.start()
    try:
        assert probe.stdout is not None
        said = probe.stdout.readline()
        assert said, f"with `{blocked}` held, the canvas never came to its quit"
        leaving, closing = map(float, said.split())
        # A thread joined at exit would hold the process for the whole read.
        probe.wait(timeout=10)
        return leaving, closing
    finally:
        watchdog.cancel()
        probe.kill()


@pytest.mark.parametrize(
    "blocked",
    [
        "sync_maindata",
        "sync_torrent_peers",
        "transfer_info",
        "torrents_info",
        "torrents_trackers",
        "app_default_save_path",
        "app_get_free_space_at_path",
        "judge_delete_files",
        *LOCAL,
    ],
)
def test_quitting_during_a_read_that_never_answers_takes_no_second(
    blocked: str, tmp_path: Path
) -> None:
    leaving, closing = _seconds_to_leave(blocked, tmp_path)

    # Apart: a stuck last write is given its whole deadline, by design.
    assert leaving < 1.0
    assert closing < 1.0


# -- a double click never sends a delete ---------------------------------------


def _with_files(*paths: str) -> FakeQbitClient:
    """A torrent of 1 GiB per path, its files there."""
    size = 1024**3
    return library_client(
        torrents=[
            torrent(
                number,
                save_path="/data",
                content_path=f"/data/{path}",
                size=size,
                total_size=size,
                completed=size,
                added_on=number * 100,
            )
            for number, path in enumerate(paths, start=1)
        ]
    )


def _sent_deletes(client: FakeQbitClient) -> list[bool]:
    return [
        kwargs["delete_files"]
        for name, _, kwargs in client.calls
        if name == "torrents_delete"
    ]


class _Pointer:
    """The canvas, its clock held still unless it is moved on."""

    def __init__(self, client: FakeQbitClient) -> None:
        self.ticks = [100.0]
        self.app = _app(client, clock=lambda: self.ticks[0])
        self.presses = 0

    async def open_menu(
        self, pilot: Pilot[None], *numbers: int, down: int = 0
    ) -> None:
        """`a` on the torrents, the cursor `down` lines below the first."""
        app = self.app
        await pilot.press("2")
        await _until(pilot, lambda: "example-1.iso" in _screen(app))
        await pilot.press(*["down"] * down)
        if numbers:
            page = app.shell.page
            assert isinstance(page, TorrentsPage)
            page.selected = {f"{n:040x}" for n in numbers}
        press = app.shell.press

        def counted(x: int, y: int) -> None:
            self.presses += 1
            press(x, y)

        app.shell.press = counted
        await pilot.press("a")
        self.pass_time(2)

    def pass_time(self, seconds: float) -> None:
        """Move the clock on as the app ticks, one image at a time."""
        for _ in range(round(seconds / 0.05)):
            self.ticks[0] += 0.05
            self.app.canvas.paint()

    def find(self, said: str) -> tuple[int, int]:
        for row, line in enumerate(_screen(self.app).splitlines()):
            if said in line:
                return line.index(said) + 2, row
        raise AssertionError(said)

    def delete_window(self) -> DeleteWindow:
        window = self.app.shell.stage.window
        assert isinstance(window, DeleteWindow)
        return window

    async def read_delete(self, pilot: Pilot[None]) -> None:
        await _until(pilot, lambda: "Cancel" in _screen(self.app))
        await _until(
            pilot, lambda: self.delete_window().change.shown is not None
        )

    def choice_under(self, at: tuple[int, int]) -> int | None:
        window = self.delete_window()
        choices = window.zones[: len(window.choices())]
        return next(
            (n for n, zone in enumerate(choices) if zone.holds(*at)), None
        )


@pytest.mark.parametrize(
    ("size", "numbers", "down"),
    [
        ((120, 36), (), 0),
        ((120, 40), (1, 2, 3, 4, 5), 5),
        ((140, 42), (), 0),
    ],
)
async def test_a_double_click_on_delete_in_the_menu_sends_nothing(
    size: tuple[int, int], numbers: tuple[int, ...], down: int
) -> None:
    client = _with_files(*(f"{number}.iso" for number in range(1, 7)))
    pointer = _Pointer(client)
    async with pointer.app.run_test(size=size) as pilot:
        await pointer.open_menu(pilot, *numbers, down=down)
        at = pointer.find("Delete…")

        await pilot.click(offset=at)
        await pointer.read_delete(pilot)
        pointer.pass_time(0.25)
        under = pointer.choice_under(at)
        await pilot.click(offset=at)
        await pointer.app.workers.wait_for_complete()

        assert pointer.presses == 2
        # The second click does fall on a choice, once read it sends.
        assert under is not None
        assert _sent_deletes(client) == []
        pointer.pass_time(1.1)
        await pilot.click(offset=at)
        await _until(pilot, lambda: bool(_sent_deletes(client)))


async def test_a_double_click_never_takes_the_choice_that_just_appeared() -> (
    None
):
    client = _with_files("one.iso", "two.iso")
    pointer = _Pointer(client)
    async with pointer.app.run_test(size=SIZE) as pilot:
        await pointer.open_menu(pilot, 1)
        await pilot.click(offset=pointer.find("Delete…"))
        await pointer.read_delete(pilot)
        pointer.pass_time(1.1)
        at = pointer.find("Delete Torrent and Files")
        # The other torrent takes the same files before the click.
        client.torrents[1]["content_path"] = "/data/one.iso"

        await pilot.click(offset=at)
        await _until(
            pilot, lambda: "Delete Shared Files Too" in _screen(pointer.app)
        )
        pointer.pass_time(0.25)
        under = pointer.choice_under(at)
        await pilot.click(offset=at)
        await pointer.app.workers.wait_for_complete()

        assert pointer.presses == 3
        assert under == 2
        assert _sent_deletes(client) == []


# -- a defect of the program ---------------------------------------------------

_INVITATION = (
    "Found a bug? Tell us on GitHub: github.com/LECOQQ/qbit-ops/issues"
)
_SECRET = "UNMISTAKABLE-passkey"


def _boom(*args: object, **kwargs: object) -> None:
    raise RuntimeError(f"defect http://tracker.example/{_SECRET}/announce")


def _run_the_preview(
    monkeypatch: pytest.MonkeyPatch,
    client: FakeQbitClient,
    drive: Callable[[Pilot[Any]], Any] | None = None,
) -> Result:
    """`qbit-ops tui`, its application run without a terminal."""
    real = CanvasApp.run

    async def leave(pilot: Pilot[Any]) -> None:
        if drive is None:
            await pilot.pause()
            pilot.app.exit()
        else:
            await drive(pilot)

    monkeypatch.setattr(
        CanvasApp,
        "run",
        lambda app: real(app, headless=True, size=SIZE, auto_pilot=leave),
    )
    monkeypatch.setattr(
        "qbit_ops.cli.error_boundary.create_qbit_client",
        lambda **settings: client,
    )
    return CliRunner().invoke(cli, ["tui", "--interval", "0.05"])


@pytest.mark.parametrize("seeded", ["__init__", "draw", "press_key"])
def test_a_defect_that_stops_the_preview_invites_a_report(
    own_state: Path, monkeypatch: pytest.MonkeyPatch, seeded: str
) -> None:
    monkeypatch.setattr(Shell, seeded, _boom)

    async def press(pilot: Pilot[Any]) -> None:
        await pilot.press("i")

    result = _run_the_preview(
        monkeypatch,
        library_client(),
        press if seeded == "press_key" else None,
    )

    assert result.exit_code == ExitCode.INTERNAL, result.output
    said = result.output.splitlines()
    assert said[-1] == _INVITATION
    assert "Internal error: RuntimeError: defect <redacted-url>" in said[-2]
    assert _SECRET not in result.output
    assert "Traceback" not in result.output


def test_the_first_defect_is_the_one_reported(
    own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def on_the_way_out(*args: object) -> None:
        raise ValueError("second")

    monkeypatch.setattr(Shell, "draw", _boom)
    monkeypatch.setattr(
        CanvasScreen, "on_unmount", on_the_way_out, raising=False
    )

    result = _run_the_preview(monkeypatch, library_client())

    assert result.exit_code == ExitCode.INTERNAL, result.output
    said = result.output.splitlines()
    assert said.count(_INVITATION) == 1
    assert "Internal error: RuntimeError" in said[-2]
    assert "ValueError" not in result.output


def test_a_second_defect_does_not_replace_the_first(
    own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handled: list[str] = []

    async def fail_twice(pilot: Pilot[Any]) -> None:
        for defect in (RuntimeError("first"), ValueError("second")):
            # Textual's trace wants an exception being handled.
            try:
                raise defect
            except Exception as error:
                pilot.app._handle_exception(error)
            handled.append(str(defect))

    result = _run_the_preview(monkeypatch, library_client(), fail_twice)

    assert handled == ["first", "second"]
    assert result.exit_code == ExitCode.INTERNAL, result.output
    assert "Internal error: RuntimeError" in result.output.splitlines()[-2]
    assert "ValueError" not in result.output


def test_a_defect_still_has_the_history_written(
    own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    close = CanvasApp.close_history
    closed: list[bool] = []

    def watched(app: CanvasApp) -> None:
        closed.append(True)
        close(app)

    monkeypatch.setattr(CanvasApp, "close_history", watched)
    monkeypatch.setattr(Shell, "draw", _boom)

    result = _run_the_preview(monkeypatch, library_client())

    assert result.exit_code == ExitCode.INTERNAL, result.output
    assert closed == [True]


def test_a_defect_behind_a_read_leaves_the_preview_and_says_nothing(
    own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state.TuiController, "apply_refresh_success", _boom)
    halted: list[bool] = []

    async def quit_once_halted(pilot: Pilot[Any]) -> None:
        app = pilot.app
        assert isinstance(app, CanvasApp)
        await _until(
            pilot,
            lambda: app.controller.state.connection
            is state.ConnectionState.HALTED,
        )
        halted.append(app.is_running)
        await pilot.press("q")

    result = _run_the_preview(monkeypatch, library_client(), quit_once_halted)

    assert halted == [True]
    assert result.exit_code == 0, result.output
    assert "issues" not in result.output


def test_a_refusal_of_qbittorrent_invites_no_report(
    own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = library_client()

    def refused(*args: Any, **kwargs: Any) -> Any:
        raise APIConnectionError("refused")

    monkeypatch.setattr(client, "sync_maindata", refused)
    monkeypatch.setattr(client, "torrents_info", refused)

    async def quit_once_lost(pilot: Pilot[Any]) -> None:
        app = pilot.app
        assert isinstance(app, CanvasApp)
        await _until(
            pilot,
            lambda: app.controller.state.connection
            is state.ConnectionState.RECONNECTING,
        )
        # `ctrl+c` does not leave: it is `q` that does.
        await pilot.press("ctrl+c", "q")

    result = _run_the_preview(monkeypatch, client, quit_once_lost)

    assert result.exit_code == 0, result.output
    assert "issues" not in result.output


@pytest.mark.parametrize(
    ("raised", "exit_code"),
    [
        (ConfigError("a setting is wrong"), ExitCode.INVALID_USAGE),
        (KeyboardInterrupt(), 130),
    ],
    ids=["setting", "ctrl-c"],
)
def test_what_is_no_defect_invites_no_report(
    own_state: Path,
    monkeypatch: pytest.MonkeyPatch,
    raised: BaseException,
    exit_code: int,
) -> None:
    def stop(**settings: object) -> None:
        raise raised

    monkeypatch.setattr("qbit_ops.tui.canvas.app.run_canvas", stop)

    result = CliRunner().invoke(cli, ["tui"])

    assert result.exit_code == exit_code, result.output
    assert "issues" not in result.output


def test_a_defect_elsewhere_invites_no_report(
    own_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("qbit_ops.cli.error_boundary.create_qbit_client", _boom)

    result = CliRunner().invoke(cli, ["torrents", "list"])

    assert result.exit_code == ExitCode.INTERNAL, result.output
    assert "issues" not in result.output

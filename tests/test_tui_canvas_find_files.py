"""The window which asks where the files of qBittorrent are."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from qbit_ops.config import ConfigError
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.windows import find_files
from qbit_ops.tui.canvas.windows.find_files import FindFilesWindow
from qbit_ops.tui.state import TuiController
from tests.canvas_library import library_client, screen, shell_on, torrent
from tests.support import FakeQbitClient
from tests.test_tui_canvas_add import Later

pytestmark = pytest.mark.tui

SIZE = 1000


def _client(folder: str = "/downloads") -> FakeQbitClient:
    film = torrent(
        1,
        save_path=folder,
        content_path=f"{folder}/film.mkv",
        size=SIZE,
        completed=SIZE,
    )
    return library_client(torrents=[film])


@pytest.fixture
def here(tmp_path: Path) -> Path:
    """The folder of qBittorrent, as this computer holds it."""
    folder = tmp_path / "here"
    folder.mkdir()
    (folder / "film.mkv").write_bytes(b"x" * SIZE)
    return folder


@pytest.fixture
def done(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What was saved and what was read again, in order."""
    calls: list[Any] = []

    def save(name: str | None, there: str, place: str) -> None:
        calls.append((name, there, place))

    monkeypatch.setattr(find_files, "save_path_pair", save)
    return calls


def _open(
    done: list[Any], folder: str = "/downloads", instance: str = ""
) -> tuple[Shell, FindFilesWindow]:
    shell = shell_on(_client(folder))
    shell.stage.read_links = lambda: done.append("read")
    window = FindFilesWindow(shell.stage, instance)
    shell.stage.show(window)
    return shell, window


def _enter(shell: Shell, path: object) -> None:
    shell.paste(str(path))
    shell.press_key("enter")


def _held(shell: Shell) -> Later:
    later = Later()
    shell.stage.run = later
    return later


def _inks(shell: Shell, window: FindFilesWindow) -> list[Any]:
    return [ink for _, ink in window.notes()]


def test_the_folder_found_is_saved_then_the_links_are_read(
    here: Path, done: list[Any]
) -> None:
    shell, _ = _open(done)
    assert "/downloads" in screen(shell)

    _enter(shell, here)

    assert done == [(None, "/downloads", str(here)), "read"]
    assert shell.stage.window is None


def test_the_path_can_be_typed(here: Path, done: list[Any]) -> None:
    shell, _ = _open(done)

    for character in str(here):
        shell.press_key(character)
    shell.press_key("enter")

    assert done[0] == (None, "/downloads", str(here))


def test_an_instance_is_asked_of_its_own_torrents_and_saved_by_name(
    here: Path, done: list[Any]
) -> None:
    shell = shell_on(_client("/elsewhere"))
    other = TuiController(client_factory=lambda: _client(), name="other")
    other.refresh()
    shell.stage.member = lambda name: other
    shell.stage.show(FindFilesWindow(shell.stage, "other"))

    _enter(shell, here)

    assert done == [("other", "/downloads", str(here))]


def test_a_folder_without_a_known_torrent_saves_nothing(
    tmp_path: Path, here: Path, done: list[Any]
) -> None:
    shell, window = _open(done)

    _enter(shell, tmp_path)

    assert done == []
    assert shell.stage.window is window
    assert _inks(shell, window) == [shell.stage.palette.warning]
    shell.press_key("backspace")
    assert window.notes() == ()


@pytest.mark.parametrize("path", ["relative", "/a,b", "/a=b"])
def test_a_path_which_cannot_be_saved_is_not_looked_for(
    path: str, done: list[Any]
) -> None:
    shell, window = _open(done)
    later = _held(shell)

    _enter(shell, path)

    assert not later._waits
    assert len(window.notes()) == 1
    assert [hint.key for hint in window.hints()] == ["esc"]


def test_a_folder_of_qbittorrent_with_a_comma_cannot_be_saved(
    here: Path, done: list[Any]
) -> None:
    shell, window = _open(done, "/down,loads")
    later = _held(shell)

    _enter(shell, here)

    assert not later._waits
    assert len(window.notes()) == 1


def test_a_control_character_saves_nothing(here: Path, done: list[Any]) -> None:
    shell, window = _open(done)

    _enter(shell, f"{here}\tmore")

    assert done == []
    assert _inks(shell, window) == [shell.stage.palette.warning]


def test_enter_twice_looks_once(here: Path, done: list[Any]) -> None:
    shell, window = _open(done)
    later = _held(shell)

    _enter(shell, here)
    shell.press_key("enter")
    assert [hint.key for hint in window.hints()] == ["esc"]
    later.end()

    assert done == [(None, "/downloads", str(here)), "read"]


def test_the_path_stays_as_asked_during_the_check(
    tmp_path: Path, done: list[Any]
) -> None:
    shell, window = _open(done)
    later = _held(shell)

    _enter(shell, tmp_path)
    shell.press_key("x")
    shell.paste("y")
    later.end()

    # What was said of the path still stands.
    assert _inks(shell, window) == [shell.stage.palette.warning]


def test_esc_during_the_check_saves_nothing(
    here: Path, done: list[Any]
) -> None:
    shell, _ = _open(done)
    later = _held(shell)

    _enter(shell, here)
    shell.press_key("escape")
    assert shell.stage.window is None
    later.end()

    assert done == []


def test_nothing_is_saved_while_the_tui_closes(
    here: Path, done: list[Any]
) -> None:
    shell, _ = _open(done)
    later = _held(shell)

    _enter(shell, here)
    shell.stage.leaving = lambda: True
    later.end()

    assert done == []


def test_a_check_which_cannot_start_can_be_asked_again(
    here: Path, done: list[Any]
) -> None:
    shell, window = _open(done)
    run = shell.stage.run
    shell.stage.run = lambda work, taken: False

    _enter(shell, here)
    assert not window.frozen
    assert _inks(shell, window) == [shell.stage.palette.warning]
    shell.stage.run = run
    shell.press_key("enter")

    assert done == [(None, "/downloads", str(here)), "read"]


@pytest.mark.parametrize(
    ("error", "word", "shown"),
    [
        (ConfigError("the file is read-only"), "read-only", True),
        (PermissionError("denied by the disk"), "denied", True),
        (RuntimeError("boom"), "boom", False),
    ],
)
def test_a_write_which_fails_is_said_and_keeps_the_window(
    here: Path,
    done: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    word: str,
    shown: bool,
) -> None:
    def fail(name: str | None, there: str, place: str) -> None:
        raise error

    monkeypatch.setattr(find_files, "save_path_pair", fail)
    shell, window = _open(done)

    _enter(shell, here)

    assert done == []
    assert shell.stage.window is window
    assert set(_inks(shell, window)) == {shell.stage.palette.warning}
    assert (word in screen(shell, 80, 24)) is shown


def test_hostile_text_is_spelled_out(done: list[Any]) -> None:
    shell, _ = _open(done, "/down\u202eloads")

    shell.paste("/x\u202ey")

    assert "\u202e" not in screen(shell, 80, 24)


def test_a_long_folder_is_cut_from_the_start(done: list[Any]) -> None:
    shell, _ = _open(done, "/first/" + "deep/" * 30 + "last")

    said = screen(shell, 80, 24)

    assert "last" in said
    assert "/first/" not in said


def test_without_a_folder_to_look_for_nothing_can_be_done(
    here: Path, done: list[Any]
) -> None:
    shell, window = _open(done, "")

    _enter(shell, here)

    assert done == []
    assert shell.stage.window is window
    assert [hint.key for hint in window.hints()] == ["esc"]

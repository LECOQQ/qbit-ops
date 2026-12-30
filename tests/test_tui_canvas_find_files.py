"""The window which asks where the files of qBittorrent are."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from qbit_ops.config import _forget_project_env_history, load_path_map
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.windows import find_files
from qbit_ops.tui.canvas.windows.find_files import FindFilesWindow
from qbit_ops.tui.state import TuiController
from tests.canvas_library import library_client, screen, shell_on, torrent
from tests.support import FakeQbitClient
from tests.test_tui_canvas_add import Later

pytestmark = pytest.mark.tui

SIZE = 1000

_ONE = "QBIT_HOST=http://one:1\nQBIT_USER=user\nQBIT_PASSWORD=secret\n"
_TWO = (
    'QBIT_INSTANCES="main,other"\n'
    "QBIT_MAIN_HOST=http://main:1\nQBIT_MAIN_USER=user\n"
    "QBIT_MAIN_PASSWORD=secret\n"
    "QBIT_OTHER_HOST=http://other:2\nQBIT_OTHER_USER=user\n"
    "QBIT_OTHER_PASSWORD=secret\n"
)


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
def settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Path]:
    """The settings file of this computer, holding one instance."""
    for name in list(os.environ):
        if name.startswith("QBIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = tmp_path / "config" / "qbit-ops" / ".env"
    path.parent.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    _forget_project_env_history()
    path.write_text(_ONE)
    yield path
    _forget_project_env_history()


@pytest.fixture
def done(monkeypatch: pytest.MonkeyPatch, settings: Path) -> list[Any]:
    """What was written and what was read again, in order."""
    calls: list[Any] = []
    write = find_files.save_path_pair

    def save(name: str | None, there: str, place: str) -> None:
        write(name, there, place)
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
    assert load_path_map().pairs == (("/downloads", str(here)),)
    assert shell.stage.window is None


def test_the_example_in_the_empty_field_is_not_a_value(
    done: list[Any],
) -> None:
    shell, window = _open(done)
    assert "/mnt/media" in screen(shell)

    shell.press_key("enter")

    assert not window.ready()
    assert done == []
    assert shell.stage.window is window
    shell.paste("/srv")
    assert "/mnt/media" not in screen(shell)


def test_the_path_can_be_typed(here: Path, done: list[Any]) -> None:
    shell, _ = _open(done)

    for character in str(here):
        shell.press_key(character)
    shell.press_key("enter")

    assert done[0] == (None, "/downloads", str(here))


def _open_instance(name: str) -> tuple[Shell, FindFilesWindow]:
    shell = shell_on(_client("/elsewhere"))
    other = TuiController(client_factory=lambda: _client(), name=name)
    other.refresh()
    shell.stage.member = lambda asked: other
    window = FindFilesWindow(shell.stage, name)
    shell.stage.show(window)
    return shell, window


def test_an_instance_is_asked_of_its_own_torrents_and_saved_by_name(
    here: Path, done: list[Any], settings: Path
) -> None:
    settings.write_text(_TWO)
    shell, _ = _open_instance("other")

    _enter(shell, here)

    assert done == [("other", "/downloads", str(here))]
    assert load_path_map("other").pairs == (("/downloads", str(here)),)
    assert load_path_map("main").pairs == ()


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


def _refused(shell: Shell, window: FindFilesWindow) -> str:
    """The words of the one warning of a window which stayed open."""
    assert shell.stage.window is window
    ((said, ink),) = window.notes()
    assert ink == shell.stage.palette.warning
    # No error is quoted: each names the settings file.
    assert os.sep not in said
    return said


def _badly_written(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path.write_text(f"{_ONE}QBIT_PATH_MAP=nonsense\n")


def _not_text(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path.write_bytes(b"\xff\n")


def _set_by_the_shell(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("QBIT_PATH_MAP", "/x=/y")


@pytest.mark.parametrize(
    ("spoil", "names_the_variable"),
    [(_badly_written, False), (_not_text, False), (_set_by_the_shell, True)],
)
def test_a_file_which_cannot_take_the_path_stays_as_it_was(
    here: Path,
    done: list[Any],
    settings: Path,
    monkeypatch: pytest.MonkeyPatch,
    spoil: Any,
    names_the_variable: bool,
) -> None:
    spoil(settings, monkeypatch)
    before = settings.read_bytes()
    shell, window = _open(done)

    _enter(shell, here)

    assert ("QBIT_PATH_MAP" in _refused(shell, window)) is names_the_variable
    assert settings.read_bytes() == before
    assert done == []


def test_an_instance_gone_from_the_file_is_not_written(
    here: Path, done: list[Any], settings: Path
) -> None:
    settings.write_text(_TWO)
    shell, window = _open_instance("gone")

    _enter(shell, here)

    _refused(shell, window)
    assert settings.read_text() == _TWO


def test_an_unexpected_failure_of_the_write_is_not_quoted(
    here: Path, done: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(name: str | None, there: str, place: str) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(find_files, "save_path_pair", fail)
    shell, window = _open(done)

    _enter(shell, here)

    assert "boom" not in _refused(shell, window)


def test_a_write_the_shell_hides_is_not_called_a_success(
    here: Path,
    done: list[Any],
    settings: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("QBIT_HOST", "http://elsewhere:9")
    shell, window = _open(done)

    _enter(shell, here)

    # Written, and left unread: the file names another server.
    assert f"/downloads={here}" in settings.read_text()
    assert load_path_map().pairs == ()
    assert shell.stage.window is window
    assert "read" not in done
    assert _inks(shell, window) == [shell.stage.palette.warning]


def test_hostile_text_is_spelled_out(done: list[Any]) -> None:
    shell, _ = _open(done, "/down\u202eloads")

    # The frame drops a character without width: it has to be written out.
    assert "down\\u202eloads" in screen(shell, 80, 24)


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

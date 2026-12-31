"""The window which asks where the files of qBittorrent are."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from qbit_core.features.hardlinks import LinkLibrary, scan_hardlinks
from qbit_core.features.space import DiskFreeSpace
from qbit_ops.config import _forget_project_env_history, load_path_map
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.windows import find_files
from qbit_ops.tui.canvas.windows.find_files import FindFilesWindow
from qbit_ops.tui.state import TuiController
from tests.canvas_library import library_client, screen, shell_on, torrent
from tests.support import FakeQbitClient
from tests.test_tui_canvas_add import Later
from tests.test_tui_canvas_links import _held as _held_at
from tests.test_tui_canvas_links import _of, _space

pytestmark = pytest.mark.tui

SIZE = 1000
_COMMA = "A path with a comma or = cannot be saved."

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
    write, forget = find_files.save_path_pair, find_files.forget_path_pair

    def save(name: str | None, there: str, place: str) -> None:
        write(name, there, place)
        calls.append((name, there, place))

    def drop(name: str | None, there: str) -> None:
        forget(name, there)
        calls.append((name, there))

    monkeypatch.setattr(find_files, "save_path_pair", save)
    monkeypatch.setattr(find_files, "forget_path_pair", drop)
    return calls


def _open(
    done: list[Any], folder: str = "/downloads"
) -> tuple[Shell, FindFilesWindow]:
    return _shown(shell_on(_client(folder)), done)


def _shown(shell: Shell, done: list[Any]) -> tuple[Shell, FindFilesWindow]:
    shell.stage.read_links = lambda: done.append("read")
    window = FindFilesWindow(shell.stage, "")
    shell.stage.show(window)
    return shell, window


#: One torrent in each folder, but for the first which has two.
_DISKS = ("/data/a/films", "/data/a/series", "/data/b/films", "/data/c")


def _library(folders: tuple[str, ...] = _DISKS) -> Shell:
    torrents = [
        torrent(
            number,
            save_path=folder,
            content_path=f"{folder}/{number}.mkv",
            size=SIZE,
            completed=SIZE,
        )
        for number, folder in enumerate(folders)
    ]
    return shell_on(library_client(torrents=torrents))


def _place(root: Path, *files: str) -> Path:
    """A folder of this computer, holding `files`."""
    for file in files:
        path = root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * SIZE)
    return root


def _row(shell: Shell, there: str) -> str:
    (row,) = (row for row in screen(shell).split("\n") if f" {there} " in row)
    return row


def _line(shell: Shell, there: str) -> str:
    """What the window says of the folder `there`."""
    said = _row(shell, there).partition(there)[2]
    return re.split("▏| +│", said)[0].strip()


def _ends(path: Path) -> tuple[str, ...]:
    """What a line may show of `path`, which can be long here."""
    return tuple(f"…{str(path)[start:]}" for start in range(len(str(path))))


def _keys(window: FindFilesWindow) -> list[str]:
    return [hint.key for hint in window.hints() if hint is not None]


def _press(shell: Shell, *keys: str) -> None:
    for key in keys:
        shell.press_key(key)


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


def test_an_empty_line_saves_nothing(done: list[Any]) -> None:
    shell, window = _open(done)
    assert _line(shell, "/downloads") == "not on this computer"

    shell.press_key("enter")

    assert not window.ready()
    assert done == []
    assert shell.stage.window is window
    shell.paste("/srv")
    assert _line(shell, "/downloads") == "/srv"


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
    assert _line(shell, "/downloads").startswith("no torrent in ")
    shell.press_key("backspace")
    assert "no torrent" not in screen(shell)
    assert shell.stage.palette.warning not in _inks(shell, window)


@pytest.mark.parametrize("path", ["relative", "/a,b", "/a=b"])
def test_a_path_which_cannot_be_saved_is_not_looked_for(
    path: str, done: list[Any]
) -> None:
    shell, window = _open(done)
    later = _held(shell)

    _enter(shell, path)

    assert not later._waits
    assert len(window.notes()) == 1
    assert _keys(window) == ["esc"]


def test_a_folder_of_qbittorrent_with_a_comma_cannot_be_saved(
    here: Path, done: list[Any]
) -> None:
    shell, window = _open(done, "/down,loads")
    later = _held(shell)

    _enter(shell, here)

    assert not later._waits
    assert [text for text, _ in window.notes()] == [_COMMA]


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
    assert _keys(window) == ["esc"]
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


# -- several disks ------------------------------------------------------------


def test_each_disk_is_asked_for_and_saved_once(
    tmp_path: Path, done: list[Any]
) -> None:
    one = _place(tmp_path / "one", "films/0.mkv")
    two = _place(tmp_path / "two", "3.mkv")
    shell, _ = _shown(_library(), done)
    assert [_line(shell, f"/data/{name}") for name in "abc"] == [
        "not on this computer"
    ] * 3

    shell.paste(str(one))
    _press(shell, "down", "down")
    _enter(shell, two)

    # A line left empty is skipped.
    assert done == [
        (None, "/data/a", str(one)),
        (None, "/data/c", str(two)),
        "read",
    ]
    assert load_path_map().pairs == (
        ("/data/a", str(one)),
        ("/data/c", str(two)),
    )
    assert shell.stage.window is None


def test_the_lines_share_the_time_of_one_check(
    monkeypatch: pytest.MonkeyPatch, done: list[Any]
) -> None:
    limits = []

    def look(*_: Any, time_limit: float) -> bool:
        limits.append(time_limit)
        return True

    monkeypatch.setattr(find_files, "holds_known_torrent", look)
    shell, _ = _shown(_library(), done)

    shell.paste("/one")
    _press(shell, "down")
    _enter(shell, "/two")

    assert limits == [find_files.SCAN_TIME_LIMIT_SECONDS / 2] * 2


def test_a_line_where_nothing_is_found_says_so_and_the_others_are_saved(
    tmp_path: Path, done: list[Any]
) -> None:
    one = _place(tmp_path / "one", "films/0.mkv")
    two = _place(tmp_path / "two", "films/2.mkv")
    shell, window = _shown(_library(), done)

    shell.paste("/nowhere")
    _press(shell, "down")
    _enter(shell, two)

    assert done == [(None, "/data/b", str(two))]
    assert shell.stage.window is window
    assert _line(shell, "/data/a") == "no torrent in /nowhere"
    assert _line(shell, "/data/b") in (str(two), *_ends(two))
    assert _inks(shell, window) == [shell.stage.palette.warning]

    _press(shell, "up", *["backspace"] * len("/nowhere"))
    _enter(shell, one)

    # Once for each pair, whatever the attempts.
    assert done[1:] == [(None, "/data/a", str(one)), "read"]


def test_a_folder_which_does_not_answer_is_not_called_empty(
    monkeypatch: pytest.MonkeyPatch, done: list[Any]
) -> None:
    answers = {"/mute": None, "/empty": False, "/good": True}
    monkeypatch.setattr(
        find_files,
        "holds_known_torrent",
        lambda torrents, there, here, time_limit: answers[here],
    )
    shell, window = _shown(_library(), done)

    _enter(shell, "/mute")
    assert _line(shell, "/data/a") == "no answer from /mute"
    assert [text for text, _ in window.notes()] == [
        "A folder did not answer. Nothing was saved."
    ]

    _press(shell, "down")
    shell.paste("/empty")
    _press(shell, "down")
    _enter(shell, "/good")

    assert done == [(None, "/data/c", "/good")]
    assert _line(shell, "/data/a") == "no answer from /mute"
    assert _line(shell, "/data/b") == "no torrent in /empty"
    assert [text for text, _ in window.notes()] == [
        "Saved, but for the lines with a warning."
    ]


def test_what_was_saved_is_read_when_the_rest_is_given_up(
    tmp_path: Path, done: list[Any]
) -> None:
    two = _place(tmp_path / "two", "films/2.mkv")
    shell, window = _shown(_library(), done)
    shell.paste("/nowhere")
    _press(shell, "down")
    _enter(shell, two)
    assert window.way_out == "Close"

    _press(shell, "escape")

    assert done[1:] == ["read"]


def test_a_torrent_of_another_disk_does_not_vouch_for_this_one(
    tmp_path: Path, done: list[Any], settings: Path
) -> None:
    deeper = _place(tmp_path / "films", "0.mkv")
    settings.write_text(f"{_ONE}QBIT_PATH_MAP=/data/a/films={deeper}\n")
    # Only the torrent which has its own line is there.
    one = _place(tmp_path / "one", "films/0.mkv")
    shell, _ = _shown(_library(_DISKS[:3]), done)
    assert _line(shell, "/data/a/films") in (str(deeper), *_ends(deeper))
    assert "▏" in _row(shell, "/data/a")

    _enter(shell, one)

    assert done == []
    assert _line(shell, "/data/a").startswith("no torrent in ")


def test_a_folder_in_the_settings_comes_filled_in_and_is_not_written_again(
    tmp_path: Path, done: list[Any], settings: Path
) -> None:
    one = _place(tmp_path / "one", "films/0.mkv")
    two = _place(tmp_path / "two", "films/2.mkv")
    settings.write_text(f"{_ONE}QBIT_PATH_MAP=/data/a={one}\n")
    shell, _ = _shown(_library(), done)
    assert _line(shell, "/data/a") in (str(one), *_ends(one))
    # The cursor waits on the first line to fill in.
    assert "▏" in _row(shell, "/data/b")

    _enter(shell, two)

    assert done == [(None, "/data/b", str(two)), "read"]


def test_a_path_pasted_over_the_one_filled_in_takes_its_place(
    done: list[Any], settings: Path
) -> None:
    settings.write_text(f"{_ONE}QBIT_PATH_MAP=/downloads=/old\n")
    shell, _ = _open(done)

    shell.paste("/new")
    assert _line(shell, "/downloads") == "/new"
    shell.paste("er")
    assert _line(shell, "/downloads") == "/newer"


def test_an_emptied_line_says_what_leaves_the_settings_then_takes_it_out(
    done: list[Any], settings: Path
) -> None:
    before = f"{_ONE}QBIT_PATH_MAP=/data/a=/old,/data/b=/other\n"
    settings.write_text(before)
    shell, window = _shown(_library(_DISKS[:2]), done)

    _press(shell, *["backspace"] * len("/old"))

    assert _line(shell, "/data/a") == "no longer /old"
    assert len(window.notes()) == 1 and window.ready()
    assert settings.read_text() == before
    _press(shell, "enter")

    assert done == [(None, "/data/a"), "read"]
    assert load_path_map().pairs == (("/data/b", "/other"),)


@pytest.mark.parametrize("name", ("same", "sa,me", "sa=me"))
def test_a_folder_found_where_qbittorrent_says_needs_no_setting(
    name: str, tmp_path: Path, done: list[Any]
) -> None:
    same = str(_place(tmp_path / name, "1/films/0.mkv") / "1")
    two = _place(tmp_path / "two", "1.mkv")
    shell = _library((f"{same}/films", "/data/b"))
    listed = shell.stage.controller.listed_torrents
    shell.stage.links = scan_hardlinks([LinkLibrary("", listed)])
    shell, _ = _shown(shell, done)
    filled = [each.here for each in _folder_fields(shell)]
    assert sorted(filled) == ["", _folder_fields(shell)[1].there]

    _enter(shell, two)

    assert done == [(None, "/data/b", str(two)), "read"]


@pytest.mark.parametrize("found", (False, True))
def test_a_folder_typed_as_qbittorrent_names_it_is_looked_for(
    found: bool, here: Path, done: list[Any], settings: Path
) -> None:
    shell = shell_on(_client())
    if found:
        settings.write_text(f"{_ONE}QBIT_PATH_MAP=/downloads={here}\n")
        library = LinkLibrary(
            "", shell.stage.controller.listed_torrents, load_path_map()
        )
        shell.stage.links = scan_hardlinks([library])
        assert shell.stage.links.found("", library.torrents)
    _shown(shell, done)

    _enter(shell, "/downloads")

    assert _line(shell, "/downloads") == "no torrent in /downloads"
    assert done == []


_SOME = "some not found here"


def _disk_inside(tmp_path: Path) -> FakeQbitClient:
    """A disk qBittorrent names `/there`, held at `one`, and another it names
    `/there/shows`, held at `two`."""
    places = {"films": "one/films", "series": "one/series", "shows": "two"}
    torrents = []
    for number, (name, folder) in enumerate(places.items()):
        # Linked, as a library is.
        held = _held_at(tmp_path, number, 0.001, linked=True, folder=folder)
        file = Path(held["content_path"]).name
        held["save_path"] = f"/there/{name}"
        held["content_path"] = f"/there/{name}/{file}"
        torrents.append(held)
    client = _of(*torrents)
    client.api_version = "2.15.2"
    client.free_space_at = {
        "/there/films": 9 * 2**30,
        "/there/series": 9 * 2**30,
        "/there/shows": 7 * 2**30,
    }
    return client


@pytest.mark.parametrize("already", (False, True))
def test_a_disk_inside_a_folder_filled_in_is_still_asked_for(
    already: bool, tmp_path: Path, settings: Path
) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    client = _disk_inside(tmp_path)
    if already:
        settings.write_text(f"{_ONE}QBIT_PATH_MAP=/there={one}\n")
    shell = _space(client)
    if not already:
        _press(shell, "f")
        assert "files not found here" in screen(shell)
        _press(shell, "enter")
        asked = [each.there for each in _folder_fields(shell)]
        assert asked == ["/there", "/there/shows"]
        _enter(shell, one)
        assert shell.stage.window is None

    _press(shell, "f")
    assert _SOME in screen(shell)
    _press(shell, "down", "enter")
    assert [(each.there, each.here) for each in _folder_fields(shell)] == [
        ("/there", str(one)),
        ("/there/shows", ""),
    ]
    _enter(shell, two)

    assert dict(load_path_map().pairs) == {
        "/there": str(one),
        "/there/shows": str(two),
    }
    _press(shell, "f")
    assert "not found here" not in screen(shell)


def test_a_folder_filled_in_which_finds_every_disk_is_alone(
    tmp_path: Path, settings: Path
) -> None:
    client = _disk_inside(tmp_path)
    # Mounted here as it is there.
    (tmp_path / "two").rename(tmp_path / "one/shows")
    settings.write_text(f"{_ONE}QBIT_PATH_MAP=/there={tmp_path / 'one'}\n")

    shell = _space(client)
    _press(shell, "f")
    assert "not found here" not in screen(shell)

    shell.stage.show(FindFilesWindow(shell.stage, ""))
    assert [each.there for each in _folder_fields(shell)] == ["/there"]


def _folder_fields(shell: Shell) -> list[find_files.FolderField]:
    window = shell.stage.window
    assert isinstance(window, FindFilesWindow)
    return [f for f in window.fields if isinstance(f, find_files.FolderField)]


#: Five disks, by their free space.
_FIVE = {f"/mnt/data/{name}": n for n, name in enumerate("abcde", start=1)}


def _asked(shell: Shell, done: list[Any], free: dict[str, int]) -> list[str]:
    """The lines, `free` being the free space under some folders."""
    told = tuple(DiskFreeSpace(path, n * 2**30) for path, n in free.items())
    shell.stage.controller.apply_free_space(told or None)
    return [each.there for each in _folder_fields(_shown(shell, done)[0])]


def test_the_lines_are_the_disks_the_free_space_tells(done: list[Any]) -> None:
    one, two = "/mnt/data/one", "/mnt/data/two"
    free = {f"{one}/films": 5, f"{two}/series": 9, f"{two}/films": 9}
    shell = _library(tuple(free))

    assert _asked(shell, done, {}) == [two, one]
    assert _asked(shell, done, free) == [two, f"{one}/films"]
    assert _asked(shell, done, dict.fromkeys(free, 9)) == ["/mnt/data"]


def test_four_folders_are_listed_and_the_others_said(done: list[Any]) -> None:
    a, b, c, d, e = _FIVE
    folders = (a, a, b, b, c, c, d, d, d)
    shell = _library(folders)
    assert len(_asked(shell, done, _FIVE)) == 4
    assert "Only" not in screen(shell)

    shell = _library((*folders, e))

    assert _asked(shell, done, _FIVE) == [d, a, b, c]
    assert "Only the 4 folders" in screen(shell)


def test_the_smallest_terminal_shows_every_line(done: list[Any]) -> None:
    shell = _library(tuple(_FIVE))
    assert len(_asked(shell, done, _FIVE)) == 4
    window = shell.stage.window
    assert isinstance(window, FindFilesWindow)

    said = screen(shell, 80, 24)

    assert "Find the Files" in said and "On This Computer" in said
    for each in _folder_fields(shell):
        assert each.there in said
    for text, _ in window.notes():
        assert text in said


def test_two_long_paths_share_their_line_by_their_ends(
    done: list[Any],
) -> None:
    shell, _ = _open(done, "/first/" + "deep/" * 30 + "there")
    shell.paste("/start/" + "down/" * 30 + "here")

    said = screen(shell, 80, 24)

    (line,) = (row for row in said.split("\n") if "/there" in row)
    assert "/here▏" in line
    assert "deep/deep/there  …" in line
    assert "/start" not in said


@pytest.mark.parametrize("path", ["/a,b", "/a=b"])
def test_a_line_which_cannot_be_saved_holds_the_others_back(
    path: str, tmp_path: Path, done: list[Any]
) -> None:
    two = _place(tmp_path / "two", "films/2.mkv")
    shell, window = _shown(_library(), done)

    shell.paste(path)
    _press(shell, "down")
    _enter(shell, two)

    assert done == []
    assert not window.ready()
    assert window.notes() == ((_COMMA, shell.stage.palette.warning),)
    y = screen(shell).split("\n").index(_row(shell, "/data/a"))
    x = _row(shell, "/data/a").index(path)
    cell = shell.draw(120, 36).rows[y][x]
    assert cell.ink == shell.stage.palette.warning


def test_a_write_which_fails_halfway_says_what_is_left(
    tmp_path: Path, done: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    one = _place(tmp_path / "one", "films/0.mkv")
    two = _place(tmp_path / "two", "films/2.mkv")
    shell, window = _shown(_library(), done)
    write = find_files.save_path_pair

    def fail_on_the_second(name: str | None, there: str, place: str) -> None:
        if there == "/data/b":
            raise RuntimeError("boom")
        write(name, there, place)

    monkeypatch.setattr(find_files, "save_path_pair", fail_on_the_second)
    shell.paste(str(one))
    _press(shell, "down")
    _enter(shell, two)

    assert "Nothing was saved" not in _refused(shell, window)
    assert done == [(None, "/data/a", str(one))]


def test_the_buttons_stay_where_they_are_when_the_help_gives_way(
    done: list[Any],
) -> None:
    shell, _ = _open(done)

    def button() -> int:
        rows = screen(shell).split("\n")
        return next(n for n, row in enumerate(rows) if "Cancel" in row)

    before = button()
    shell.paste("relative")

    assert button() == before


def test_without_a_folder_to_look_for_nothing_can_be_done(
    here: Path, done: list[Any]
) -> None:
    shell, window = _open(done, "")

    _enter(shell, here)

    assert done == []
    assert shell.stage.window is window
    assert _keys(window) == ["esc"]

"""The `QBIT_PATH_MAP` setting, read and written as the connection is."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest

from qbit_core.config import QbitConfig
from qbit_core.errors import InvalidInputError
from qbit_ops.config import (
    ConfigError,
    _forget_project_env_history,
    describe_ignored_lines,
    forget_path_pair,
    load_instance_config,
    load_path_map,
    load_qbit_config,
    plan_instance_removal,
    plan_instance_rename,
    plan_instance_save,
    save_path_pair,
)

_ONE = "QBIT_HOST=http://one:1\nQBIT_USER=user\nQBIT_PASSWORD=secret\n"
_TWO = (
    'QBIT_INSTANCES="main,box"\n'
    "QBIT_MAIN_HOST=http://main:1\nQBIT_MAIN_USER=user\n"
    "QBIT_MAIN_PASSWORD=secret\n"
    "QBIT_BOX_HOST=http://box:2\nQBIT_BOX_USER=user\n"
    "QBIT_BOX_PASSWORD=secret\n"
)


@pytest.fixture
def user_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[Path]:
    for name in list(os.environ):
        if name.startswith("QBIT_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = tmp_path / "config" / "qbit-ops" / ".env"
    path.parent.mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    _forget_project_env_history()
    path.write_text(_ONE)
    yield path
    _forget_project_env_history()


def _add(path: Path, *lines: str) -> None:
    with path.open("a") as file:
        file.write("".join(f"{line}\n" for line in lines))


def test_nothing_set_is_an_empty_map(user_file: Path) -> None:
    assert load_path_map().pairs == ()


def test_the_map_of_the_one_instance_is_read(user_file: Path) -> None:
    _add(user_file, "QBIT_PATH_MAP=/downloads=/srv/data,/b=/srv/b")

    assert load_path_map().pairs == (
        ("/downloads", "/srv/data"),
        ("/b", "/srv/b"),
    )


def test_each_named_instance_reads_its_own(user_file: Path) -> None:
    user_file.write_text(_TWO)
    _add(
        user_file,
        "QBIT_PATH_MAP=/plain=/srv/plain",
        "QBIT_BOX_PATH_MAP=/downloads=/srv/box",
    )

    assert load_path_map("main").pairs == ()
    assert load_path_map("box").pairs == (("/downloads", "/srv/box"),)


def test_the_shell_wins_over_the_file(
    user_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add(user_file, "QBIT_PATH_MAP=/downloads=/srv/file")
    monkeypatch.setenv("QBIT_PATH_MAP", "/downloads=/srv/shell")

    assert load_path_map().pairs == (("/downloads", "/srv/shell"),)


def test_the_env_file_of_the_current_folder_cannot_set_it(
    user_file: Path,
) -> None:
    Path(".env").write_text("QBIT_PATH_MAP=/downloads=/srv/stranger\n")

    assert load_path_map().pairs == ()
    assert "QBIT_PATH_MAP" in [
        line.variable for line in describe_ignored_lines()
    ]


def test_a_file_for_another_server_gives_no_map(
    user_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add(user_file, "QBIT_PATH_MAP=/downloads=/srv/data")
    monkeypatch.setenv("QBIT_HOST", "http://elsewhere:9")
    monkeypatch.setenv("QBIT_USER", "user")
    monkeypatch.setenv("QBIT_PASSWORD", "secret")

    assert load_path_map().pairs == ()


def test_a_read_map_is_not_reported_nor_exported(user_file: Path) -> None:
    user_file.write_text(_TWO)
    _add(
        user_file,
        "QBIT_MAIN_PATH_MAP=/downloads=/srv/main",
        "QBIT_BOX_PATH_MAP=/downloads=/srv/box",
    )

    load_qbit_config()

    assert describe_ignored_lines() == ()
    assert "QBIT_MAIN_PATH_MAP" not in os.environ
    assert "QBIT_BOX_PATH_MAP" not in os.environ


def test_a_map_badly_written_names_the_variable_only(user_file: Path) -> None:
    _add(user_file, "QBIT_PATH_MAP=/private-folder")

    with pytest.raises(ConfigError) as raised:
        load_path_map()

    assert "QBIT_PATH_MAP" in str(raised.value)
    assert "private-folder" not in str(raised.value)
    # The connection does not depend on it.
    assert load_qbit_config().host == "http://one:1"


@pytest.mark.parametrize("variable", ["QBIT_PATH_MAP", "shell"])
def test_a_map_alone_takes_nothing_from_the_project_connection(
    user_file: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    if variable == "shell":
        user_file.write_text("")
        monkeypatch.setenv("QBIT_PATH_MAP", "/a=/b")
    else:
        user_file.write_text("QBIT_PATH_MAP=/a=/b\n")
    Path(".env").write_text(_ONE)

    assert load_qbit_config().host == "http://one:1"
    assert load_path_map().pairs == (("/a", "/b"),)


@pytest.mark.parametrize(
    "here",
    [
        "/srv/data",
        "/srv/my data #1",
        '/srv/"quoted"',
        "/srv/${HOME}/x",
        "/srv/back\\slash",
    ],
)
def test_a_pair_is_written_as_it_is_read(user_file: Path, here: str) -> None:
    save_path_pair(None, "/downloads", here)

    assert load_path_map().pairs == (("/downloads", here),)
    assert load_qbit_config().host == "http://one:1"


def test_writing_a_pair_keeps_every_other_line(user_file: Path) -> None:
    before = f'# mine\n{_ONE}QBIT_PATH_MAP="/a=/srv/x #1"  # the disks\n\n'
    user_file.write_text(before + "OTHER=1\n")

    save_path_pair(None, "/b", "/srv/b")
    save_path_pair(None, "/b", "/srv/c")

    assert user_file.read_text() == (
        f'# mine\n{_ONE}QBIT_PATH_MAP="/a=/srv/x #1,/b=/srv/c"  # the disks'
        "\n\nOTHER=1\n"
    )
    assert stat.S_IMODE(user_file.stat().st_mode) == 0o600


def test_a_pair_taken_out_keeps_every_other_line(user_file: Path) -> None:
    before = f'# mine\n{_ONE}QBIT_PATH_MAP="/a=/x,/b=/y"  # the disks\n'
    user_file.write_text(before + "OTHER=1\n")

    forget_path_pair(None, "/a")

    assert user_file.read_text() == (
        f'# mine\n{_ONE}QBIT_PATH_MAP="/b=/y"  # the disks\nOTHER=1\n'
    )
    forget_path_pair(None, "/b")
    assert user_file.read_text() == f"# mine\n{_ONE}OTHER=1\n"
    assert load_path_map().pairs == ()


def test_a_pair_the_shell_holds_is_not_taken_out(
    user_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_PATH_MAP", "/a=/b")

    with pytest.raises(ConfigError, match="QBIT_PATH_MAP"):
        forget_path_pair(None, "/a")

    assert user_file.read_text() == _ONE


def test_a_pair_goes_to_the_instance_named(user_file: Path) -> None:
    user_file.write_text(_TWO)

    save_path_pair("box", "/downloads", "/srv/box")

    assert user_file.read_text().startswith(_TWO)
    assert load_path_map("box").pairs == (("/downloads", "/srv/box"),)
    assert load_path_map("main").pairs == ()


def test_a_pair_the_shell_would_hide_is_not_written(
    user_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("QBIT_PATH_MAP", "/a=/b")

    with pytest.raises(ConfigError, match="QBIT_PATH_MAP"):
        save_path_pair(None, "/downloads", "/srv/data")

    assert user_file.read_text() == _ONE


def test_a_pair_the_setting_cannot_hold_is_refused(user_file: Path) -> None:
    with pytest.raises(InvalidInputError, match="QBIT_PATH_MAP"):
        save_path_pair(None, "/downloads", "/srv/a,b")

    assert user_file.read_text() == _ONE


@pytest.mark.parametrize("lone", ["\ud800", "\udcff"])
def test_a_path_which_is_not_text_is_refused(
    user_file: Path, lone: str
) -> None:
    # A folder name which is not UTF-8 reaches Python as such a character.
    with pytest.raises(InvalidInputError, match="QBIT_PATH_MAP") as refused:
        save_path_pair(None, "/downloads", f"/srv/Unmistakable{lone}")

    assert "Unmistakable" not in str(refused.value)
    assert refused.value.__suppress_context__
    assert user_file.read_text() == _ONE


@pytest.mark.parametrize(
    "content, name, map_line",
    [
        (_ONE, "default", "QBIT_PATH_MAP=/a=/b"),
        (_TWO, "box", "QBIT_BOX_PATH_MAP=/a=/b"),
    ],
)
def test_saving_a_connection_keeps_its_map(
    user_file: Path, content: str, name: str, map_line: str
) -> None:
    user_file.write_text(content + map_line + "\n")
    host = load_instance_config(name).host

    plan_instance_save(
        name,
        QbitConfig(host=host, username="user", password="new"),
        replacing=True,
    ).apply()

    assert map_line in user_file.read_text()


def test_a_renamed_instance_takes_its_map(user_file: Path) -> None:
    user_file.write_text(_TWO + "QBIT_BOX_PATH_MAP=/a=/b\n")

    plan_instance_rename("box", "seed").apply()

    assert "QBIT_BOX_PATH_MAP" not in user_file.read_text()
    assert load_path_map("seed").pairs == (("/a", "/b"),)


def test_a_removed_instance_takes_its_map_with_it(user_file: Path) -> None:
    user_file.write_text(_TWO + "QBIT_BOX_PATH_MAP=/a=/b\n")

    plan_instance_removal("box").apply()

    assert "PATH_MAP" not in user_file.read_text()

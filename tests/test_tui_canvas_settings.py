"""Disks, Settings, the instance's setup and the peers of a country."""

from __future__ import annotations

import re
from typing import Any

import pytest

from qbit_ops.tui.canvas.pages.overview_data import short_paths
from qbit_ops.tui.canvas.shell import Shell
from tests.canvas_library import library_client, screen, shell_on, torrent, wait

pytestmark = pytest.mark.tui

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
    said = _right_column(_disks_shell({path: TIB for path in PATHS}))

    under = said.split("Disks")[1].split("\n")[2:6]
    assert [line.count("TiB free") for line in under] == [1] * 4
    assert "/data" in said and "/ssd" in said
    assert "k1/torrents" in said and "k2/torrents" in said
    assert "Main disk" not in said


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
        tuple(
            f"/x{a}/common/common/common/y{b}" for a in "12" for b in "12"
        ),
        ("/q" * 30 + "1" + "/r" * 30, "/q" * 30 + "2" + "/r" * 30),
        (
            "/" + "k" * 30 + "1" + "m" * 30 + "1" + "n" * 30,
            "/" + "k" * 30 + "1" + "m" * 30 + "2" + "n" * 30,
            "/" + "k" * 30 + "2" + "m" * 30 + "1" + "n" * 30,
        ),
        ("D:\\Torrents\\Films", "E:\\Torrents\\Films"),
        ("/data", "/data"),
        ("",),
    ],
)
@pytest.mark.parametrize("room", [8, 12, 26])
def test_a_cut_path_keeps_what_tells_it_apart(
    paths: tuple[str, ...], room: int
) -> None:
    labels = short_paths(paths, room)

    assert len(labels) == len(paths)
    assert len(set(labels)) == len(set(paths))
    assert all(len(label) <= room for label in labels)

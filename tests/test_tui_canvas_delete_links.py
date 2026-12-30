"""What the delete question says once the links to the files are read."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
from qbittorrentapi import APIConnectionError

from qbit_core.features.hardlinks import (
    HardlinkScan,
    LinkLibrary,
    TorrentKey,
    scan_hardlinks,
)
from qbit_core.shared.parsers import format_bytes
from qbit_ops.tui.canvas.windows.delete import DeleteWindow
from tests.canvas_library import library_client, screen, torrent, wait
from tests.test_tui_canvas_actions import _asked_to_delete, _keys, _notes
from tests.test_tui_canvas_together import _read_through, _Together

pytestmark = pytest.mark.tui

_UNREAD = "Hardlinks are not detected."
# Linked elsewhere; two cross-seeds of one file; neither.
_KEPT, _SEED, _CROSS, _PLAIN = 1, 2, 3, 4
_KEPT_SIZE, _SEED_SIZE, _PLAIN_SIZE = 3000, 2000, 5000


def _file(path: Path, size: int, *, linked: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    if linked:
        os.link(path, path.parent / f"{path.name}.elsewhere")
    return path


def _torrent(number: int, path: Path) -> dict[str, Any]:
    size = path.stat().st_size
    return torrent(
        number,
        save_path=str(path.parent),
        content_path=str(path),
        size=size,
        completed=size,
    )


def _torrents(tmp_path: Path, *, linked_seed: bool) -> list[dict[str, Any]]:
    kept = _file(tmp_path / "kept", _KEPT_SIZE, linked=True)
    seed = _file(tmp_path / "seed", _SEED_SIZE, linked=linked_seed)
    plain = _file(tmp_path / "plain", _PLAIN_SIZE)
    return [
        _torrent(_KEPT, kept),
        _torrent(_SEED, seed),
        _torrent(_CROSS, seed),
        _torrent(_PLAIN, plain),
    ]


def _scan(**libraries: Iterable[dict[str, Any]]) -> HardlinkScan:
    """What a read finds; `one` is the instance alone on screen."""
    return scan_hardlinks(
        LinkLibrary("" if name == "one" else name, listed)
        for name, listed in libraries.items()
    )


def _question(
    tmp_path: Path, *chosen: int, linked_seed: bool = False
) -> tuple[Any, DeleteWindow, list[dict[str, Any]]]:
    torrents = _torrents(tmp_path, linked_seed=linked_seed)
    client = library_client(torrents=torrents)
    shell, window = _asked_to_delete(client, *chosen)
    return shell, window, torrents


@pytest.mark.parametrize(
    ("chosen", "frees"),
    [
        (_KEPT, "Frees nothing"),
        (_PLAIN, f"Frees {format_bytes(_PLAIN_SIZE)}"),
    ],
    ids=["linked elsewhere", "not linked"],
)
def test_the_sentence_goes_once_the_links_are_read(
    tmp_path: Path, chosen: int, frees: str
) -> None:
    shell, window, torrents = _question(tmp_path, chosen)
    assert _UNREAD in screen(shell)

    shell.stage.links = _scan(one=torrents)

    said = screen(shell)
    assert _UNREAD not in said and "You can’t undo this." in said
    assert _notes(window)["files"] == frees


@pytest.mark.parametrize("why", ["nothing read", "not listed", "not known"])
def test_the_sentence_stays_while_one_torrent_chosen_is_not_read(
    tmp_path: Path, why: str
) -> None:
    shell, window, torrents = _question(tmp_path, _KEPT, _PLAIN)
    *others, plain = torrents
    if why == "not listed":
        shell.stage.links = _scan(one=others)
    elif why == "not known":
        shell.stage.links = _scan(one=[*others, {**plain, "progress": 0.5}])

    assert _UNREAD in screen(shell)
    everything = format_bytes(_KEPT_SIZE + _PLAIN_SIZE)
    assert _notes(window)["files"] == f"Frees {everything}"


@pytest.mark.parametrize(
    ("chosen", "frees"),
    [
        ((_SEED,), "Frees nothing: the files are shared"),
        ((_SEED, _CROSS), f"Frees {format_bytes(_SEED_SIZE)}"),
        # The one kept is not asked of the links, which would count it.
        ((_SEED, _KEPT), "Frees nothing: the files are shared"),
    ],
    ids=["one of two", "both", "one of two and a linked one"],
)
def test_only_the_files_which_go_are_counted(
    tmp_path: Path, chosen: tuple[int, ...], frees: str
) -> None:
    shell, window, torrents = _question(tmp_path, *chosen)

    shell.stage.links = _scan(one=torrents)

    assert _UNREAD not in screen(shell)
    assert _notes(window)["files"] == frees


@pytest.mark.parametrize(
    ("linked", "frees"),
    [(True, "Frees nothing"), (False, f"Frees {format_bytes(_SEED_SIZE)}")],
    ids=["linked elsewhere", "not linked"],
)
def test_shared_files_linked_elsewhere_give_nothing_back(
    tmp_path: Path, linked: bool, frees: str
) -> None:
    shell, window, torrents = _question(tmp_path, _SEED, linked_seed=linked)

    shell.stage.links = _scan(one=torrents)

    assert _notes(window)["shared"].startswith(f"{frees}, breaks ")


class _Claiming:
    """A scan which states what the torrents are and claims its own figure."""

    def __init__(self, scan: HardlinkScan, figure: int) -> None:
        self.torrents = scan.torrents
        self.figure = figure

    def freed_bytes(self, deleted: Iterable[TorrentKey]) -> int:
        return self.figure


def test_the_figure_never_goes_above_what_the_preview_says(
    tmp_path: Path,
) -> None:
    shell, window, torrents = _question(tmp_path, _PLAIN)

    shell.stage.links = _Claiming(_scan(one=torrents), 10**9)

    plain = format_bytes(_PLAIN_SIZE)
    assert _notes(window)["files"] == f"Frees {plain}"


def test_a_figure_given_for_a_torrent_not_known_is_not_used(
    tmp_path: Path,
) -> None:
    shell, window, torrents = _question(tmp_path, _KEPT, _PLAIN)
    *others, plain = torrents

    # The core may give a floor, down to nothing, for what it could not read.
    shell.stage.links = _Claiming(
        _scan(one=[*others, {**plain, "progress": 0.5}]), 0
    )

    assert _UNREAD in screen(shell)
    everything = format_bytes(_KEPT_SIZE + _PLAIN_SIZE)
    assert _notes(window)["files"] == f"Frees {everything}"


@pytest.mark.parametrize(
    ("chosen", "freed"),
    [
        ((_KEPT,), "nothing freed"),
        ((_PLAIN,), f"{format_bytes(_PLAIN_SIZE)} freed"),
        ((_KEPT, _PLAIN), f"{format_bytes(_PLAIN_SIZE)} freed"),
    ],
    ids=["linked elsewhere", "not linked", "one of each"],
)
def test_the_message_gives_the_figure_the_question_showed(
    tmp_path: Path, chosen: tuple[int, ...], freed: str
) -> None:
    shell, window, torrents = _question(tmp_path, *chosen)
    shell.stage.links = _scan(one=torrents)

    _keys(shell, "down", "down", "enter")

    notice = shell.stage.notice
    assert notice is not None and notice.good
    assert notice.text.endswith(f", {freed}")


def _on_two_instances(
    tmp_path: Path,
) -> tuple[_Together, DeleteWindow, dict[str, list[dict[str, Any]]]]:
    """Delete and Files under the cursor, for a linked torrent on `home` and
    a plain one on `attic`."""
    listed = {
        "home": [_torrent(1, _file(tmp_path / "home", 3000, linked=True))],
        "attic": [_torrent(1, _file(tmp_path / "attic", 2000))],
    }
    both = _Together(
        **{name: library_client(torrents=held) for name, held in listed.items()}
    )
    both.press("2", "ctrl+a", "a", "d")
    wait(both.shell, 0.5)
    both.press("down", "down")
    _read_through(both)
    window = both.shell.stage.window
    assert isinstance(window, DeleteWindow)
    return both, window, listed


def test_the_message_of_all_together_gives_the_same_figure(
    tmp_path: Path,
) -> None:
    both, _, listed = _on_two_instances(tmp_path)
    both.shell.stage.links = _scan(**listed)
    _read_through(both)

    both.press("enter")
    wait(both.shell, 0.5)

    notice = both.shell.stage.notice
    assert notice is not None and notice.good
    assert notice.text.endswith(f", {format_bytes(2000)} freed")


@pytest.mark.parametrize(
    ("failing", "freed"),
    [
        # What `home` removed is linked: no figure of the window is its own.
        ("attic", "freed space unknown"),
        ("home", f"{format_bytes(2000)} freed"),
    ],
)
def test_after_a_delete_sent_in_part_no_figure_is_guessed(
    tmp_path: Path, failing: str, freed: str
) -> None:
    both, window, listed = _on_two_instances(tmp_path)
    both.shell.stage.links = _scan(**listed)
    _read_through(both)

    def refused(*args: Any, **kwargs: Any) -> None:
        raise APIConnectionError("gone")

    both.clients[failing].torrents_delete = refused  # type: ignore[method-assign]
    both.press("enter")
    wait(both.shell, 0.5)

    said = " ".join(line.text for line in window.change.report)
    assert freed in said
    assert f"{format_bytes(3000)} freed" not in said


@pytest.mark.parametrize("read", [("home", "attic"), ("home",)])
def test_each_instance_is_looked_up_under_its_own_name(
    tmp_path: Path, read: tuple[str, ...]
) -> None:
    both, window, listed = _on_two_instances(tmp_path)

    both.shell.stage.links = _scan(**{name: listed[name] for name in read})

    everything = len(read) == 2
    assert (_UNREAD in screen(both.shell)) is not everything
    frees = format_bytes(2000 if everything else 5000)
    assert _notes(window)["files"] == f"Frees {frees}"

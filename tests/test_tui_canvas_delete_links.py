"""What the delete question says once the links to the files are read."""

from __future__ import annotations

import itertools
import os
import threading
import time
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
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.canvas.stage import run_now
from qbit_ops.tui.canvas.windows import delete
from qbit_ops.tui.canvas.windows.delete import DeleteWindow
from tests.canvas_library import library_client, screen, torrent, wait
from tests.test_tui_canvas_actions import _asked_to_delete, _keys, _notes
from tests.test_tui_canvas_links import _press, _Scan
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


def _known(shell: Shell, scan: Any) -> None:
    """The links as the page read them, then read again for the question."""
    shell.stage.links = scan
    wait(shell, 0.1)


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

    _known(shell, _scan(one=torrents))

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
        _known(shell, _scan(one=others))
    elif why == "not known":
        _known(shell, _scan(one=[*others, {**plain, "progress": 0.5}]))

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

    _known(shell, _scan(one=torrents))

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

    _known(shell, _scan(one=torrents))

    assert _notes(window)["shared"].startswith(f"{frees}, breaks ")


class _Claiming:
    """A scan which states what the torrents are and claims its own figure."""

    def __init__(self, scan: HardlinkScan, figure: int) -> None:
        self.torrents = scan.torrents
        self.figure = figure

    def freed_bytes(self, deleted: Iterable[TorrentKey]) -> int:
        return self.figure

    def since_moved(self, listed: Any) -> _Claiming:
        return self

    def only_a_floor(self, deleted: Iterable[TorrentKey]) -> bool:
        return False


def _claims(shell: Shell, scan: HardlinkScan, figure: int) -> None:
    claiming = _Claiming(scan, figure)
    shell.stage.recount = lambda work, done: run_now(lambda: claiming, done)
    _known(shell, claiming)


def test_the_figure_never_goes_above_what_the_preview_says(
    tmp_path: Path,
) -> None:
    shell, window, torrents = _question(tmp_path, _PLAIN)

    _claims(shell, _scan(one=torrents), 10**9)

    plain = format_bytes(_PLAIN_SIZE)
    assert _notes(window)["files"] == f"Frees {plain}"


def test_a_figure_given_for_a_torrent_not_known_is_not_used(
    tmp_path: Path,
) -> None:
    shell, window, torrents = _question(tmp_path, _KEPT, _PLAIN)
    *others, plain = torrents

    # The core may give a floor, down to nothing, for what it could not read.
    _claims(shell, _scan(one=[*others, {**plain, "progress": 0.5}]), 0)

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
    _known(shell, _scan(one=torrents))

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
    return *_on_both(listed), listed


def _on_both(
    listed: dict[str, list[dict[str, Any]]],
) -> tuple[_Together, DeleteWindow]:
    """Delete and Files under the cursor, for everything listed."""
    both = _Together(
        **{name: library_client(torrents=held) for name, held in listed.items()}
    )
    both.press("2", "ctrl+a", "a", "d")
    wait(both.shell, 0.5)
    both.press("down", "down")
    _read_through(both)
    window = both.shell.stage.window
    assert isinstance(window, DeleteWindow)
    return both, window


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
    # Sent in part: what was read of the links is not kept either.
    assert both.shell.stage.links is None


@pytest.mark.parametrize("read", [("home", "attic"), ("home",)])
def test_each_instance_is_looked_up_under_its_own_name(
    tmp_path: Path, read: tuple[str, ...]
) -> None:
    both, window, listed = _on_two_instances(tmp_path)

    _known(both.shell, _scan(**{name: listed[name] for name in read}))

    everything = len(read) == 2
    assert (_UNREAD in screen(both.shell)) is not everything
    frees = format_bytes(2000 if everything else 5000)
    assert _notes(window)["files"] == f"Frees {frees}"


# -- the links are read again for the question --------------------------------


def _asked_after(
    torrents: list[dict[str, Any]], *chosen: int
) -> tuple[Shell, DeleteWindow]:
    """Delete opened now, whatever has happened since a read."""
    return _asked_to_delete(library_client(torrents=torrents), *chosen)


def _says(shell: Shell, window: DeleteWindow, frees: int | None) -> None:
    """The figure of the delete with files, drawn; `None` for nothing."""
    figure = "nothing" if frees is None else format_bytes(frees)
    assert f"Frees {figure}" in screen(shell)
    assert _notes(window)["files"] == f"Frees {figure}"


def test_a_copy_erased_since_the_read_is_counted_again(tmp_path: Path) -> None:
    torrents = _torrents(tmp_path, linked_seed=True)
    scan = _scan(one=torrents)
    os.remove(tmp_path / "kept.elsewhere")
    shell, window = _asked_after(torrents, _KEPT)

    _known(shell, scan)

    assert _UNREAD not in screen(shell)
    _says(shell, window, _KEPT_SIZE)


def test_a_link_made_since_the_read_is_counted_again(tmp_path: Path) -> None:
    torrents = _torrents(tmp_path, linked_seed=True)
    scan = _scan(one=torrents)
    os.link(tmp_path / "plain", tmp_path / "plain.added")
    shell, window = _asked_after(torrents, _PLAIN)

    _known(shell, scan)

    assert _UNREAD not in screen(shell)
    _says(shell, window, None)


def test_a_file_gone_since_the_read_claims_nothing(tmp_path: Path) -> None:
    torrents = _torrents(tmp_path, linked_seed=True)
    scan = _scan(one=torrents)
    os.remove(tmp_path / "kept")
    shell, window = _asked_after(torrents, _KEPT)

    _known(shell, scan)

    assert _UNREAD in screen(shell)
    _says(shell, window, _KEPT_SIZE)


def test_a_content_moved_since_the_read_claims_nothing(tmp_path: Path) -> None:
    torrents = _torrents(tmp_path, linked_seed=True)
    scan = _scan(one=torrents)
    torrents[0]["content_path"] = str(tmp_path / "moved" / "kept")
    shell, window = _asked_after(torrents, _KEPT)

    _known(shell, scan)

    assert _UNREAD in screen(shell)
    _says(shell, window, _KEPT_SIZE)


def test_links_read_again_too_slowly_claim_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    shell, window, torrents = _question(tmp_path, _KEPT)
    scan = _scan(one=torrents)
    release = threading.Event()
    lstat = os.lstat

    def silent(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        if (
            threading.current_thread() is not threading.main_thread()
            and os.fspath(path) == torrents[0]["content_path"]
        ):
            release.wait(20)
        return lstat(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", silent)
    try:
        started = time.monotonic()
        _known(shell, scan)

        assert time.monotonic() - started < 10
        assert _UNREAD in screen(shell)
        _says(shell, window, _KEPT_SIZE)
    finally:
        release.set()


def test_nothing_is_confirmed_while_the_links_are_read_again(
    tmp_path: Path,
) -> None:
    torrents = _torrents(tmp_path, linked_seed=False)
    client = library_client(torrents=torrents)
    shell, window = _asked_to_delete(client, _KEPT)
    held = _Scan(held=True)
    shell.stage.recount = held
    _known(shell, _scan(one=torrents))

    def confirm_once_read() -> None:
        wait(shell, 0.1)
        screen(shell)
        wait(shell, 2)
        _press(shell, "enter")

    _press(shell, "down", "down")
    confirm_once_read()

    assert client.deleted_hashes == []
    assert _UNREAD in screen(shell)

    held.run(0)
    _press(shell, "enter")
    # The figure has just changed: it is read before it is confirmed.
    assert client.deleted_hashes == []
    _says(shell, window, None)

    confirm_once_read()
    assert client.deleted_hashes == [([torrents[0]["hash"]], True)]


def test_a_read_that_could_not_start_is_asked_again_by_delete(
    tmp_path: Path,
) -> None:
    shell, window, torrents = _question(tmp_path, _KEPT)
    busy = _Scan(busy=True)
    shell.stage.recount = busy
    _known(shell, _scan(one=torrents))
    assert _UNREAD in screen(shell)

    busy.busy = False
    wait(shell, 0.1)

    assert len(busy.asked) == 1
    assert _UNREAD not in screen(shell)


def test_links_read_again_for_an_earlier_read_are_dropped(
    tmp_path: Path,
) -> None:
    torrents = _torrents(tmp_path, linked_seed=True)
    shell, window = _asked_after(torrents, _KEPT)
    held = _Scan(held=True)
    shell.stage.recount = held
    _known(shell, _scan(one=torrents))
    work, done = held.asked[0]
    stale = work()

    os.remove(tmp_path / "kept.elsewhere")
    _known(shell, _scan(one=torrents))
    done(stale, None)

    assert _UNREAD in screen(shell)

    held.run(1)

    assert _UNREAD not in screen(shell)
    _says(shell, window, _KEPT_SIZE)


def test_all_together_reads_again_the_copy_erased(tmp_path: Path) -> None:
    both, window, listed = _on_two_instances(tmp_path)
    scan = _scan(**listed)
    os.remove(tmp_path / "home.elsewhere")

    both.shell.stage.links = scan
    _read_through(both)

    assert _UNREAD not in screen(both.shell)
    _says(both.shell, window, 5000)


def test_a_bigger_stranger_linked_beside_the_torrent_claims_nothing(
    tmp_path: Path,
) -> None:
    """An archive of two parts, and the file taken out of it, linked."""
    folder = tmp_path / "archive"
    for name, size in (("1.r00", 1000), ("2.r01", 1000), ("film.mkv", 3000)):
        _file(folder / name, size)
    os.link(folder / "film.mkv", tmp_path / "film.elsewhere")
    archive = torrent(
        1,
        save_path=str(tmp_path),
        content_path=str(folder),
        size=2000,
        completed=2000,
    )
    shell, window = _asked_after([archive], 1)

    _known(shell, _scan(one=[archive]))

    assert _UNREAD in screen(shell)
    _says(shell, window, 2000)


@pytest.mark.parametrize(
    ("downs", "forgotten"),
    [(1, False), (2, True)],
    ids=["torrents only", "with files"],
)
def test_the_links_read_are_forgotten_once_files_are_deleted(
    tmp_path: Path, downs: int, forgotten: bool
) -> None:
    shell, _, torrents = _question(tmp_path, _PLAIN)
    _known(shell, _scan(one=torrents))

    _keys(shell, *["down"] * downs, "enter")

    assert shell.stage.window is None
    assert (shell.stage.links is None) is forgotten


# -- the links are read once more as it is confirmed --------------------------


@pytest.mark.parametrize(
    ("chosen", "erased", "linked", "before", "after"),
    [
        ((_KEPT,), "kept.elsewhere", None, None, _KEPT_SIZE),
        ((_PLAIN,), None, "plain", _PLAIN_SIZE, None),
        (
            (_KEPT, _PLAIN),
            "kept.elsewhere",
            None,
            _PLAIN_SIZE,
            _KEPT_SIZE + _PLAIN_SIZE,
        ),
    ],
    ids=["a link gone", "a link made", "one of two changes"],
)
def test_a_figure_which_moved_since_it_was_shown_is_confirmed_again(
    tmp_path: Path,
    chosen: tuple[int, ...],
    erased: str | None,
    linked: str | None,
    before: int | None,
    after: int | None,
) -> None:
    torrents = _torrents(tmp_path, linked_seed=True)
    client = library_client(torrents=torrents)
    shell, window = _asked_to_delete(client, *chosen)
    _known(shell, _scan(one=torrents))
    _says(shell, window, before)
    if erased:
        os.remove(tmp_path / erased)
    if linked:
        os.link(tmp_path / linked, tmp_path / f"{linked}.added")
    # What the confirmation read is shown as it is, without another read.
    shell.stage.recount = _Scan(held=True)

    _keys(shell, "down", "down", "enter")

    assert client.deleted_hashes == []
    assert shell.stage.window is window
    assert [line.warns for line in window.change.report] == [True]
    assert _UNREAD not in screen(shell)
    _says(shell, window, after)
    # Nothing is left chosen: it is confirmed anew.
    assert window.cursor is None

    _keys(shell, "down", "down", "enter")

    sent = [(sorted(hashes), files) for hashes, files in client.deleted_hashes]
    held = [torrents[number - 1]["hash"] for number in chosen]
    assert sent == [(sorted(held), True)]


@pytest.mark.parametrize("why", ["a file gone", "a read which fails"])
def test_links_not_read_at_the_confirmation_are_said_and_the_next_sends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, why: str
) -> None:
    torrents = _torrents(tmp_path, linked_seed=True)
    client = library_client(torrents=torrents)
    shell, window = _asked_to_delete(client, _KEPT)
    _known(shell, _scan(one=torrents))
    _says(shell, window, None)
    if why == "a file gone":
        os.remove(tmp_path / "kept")
    else:
        # Every other read fails: one which works may be followed by one
        # which does not.
        reads = itertools.count()
        read = delete.reread_links
        monkeypatch.setattr(
            delete,
            "reread_links",
            lambda *args: read(*args) if next(reads) % 2 else None,
        )

    _keys(shell, "down", "down", "enter")

    assert client.deleted_hashes == []
    assert shell.stage.window is window
    assert _UNREAD in screen(shell)
    _says(shell, window, _KEPT_SIZE)

    # The page reads the files anew: this question counts no link any more.
    _known(shell, _scan(one=torrents))
    assert _UNREAD in screen(shell)

    _keys(shell, "down", "down", "enter")

    assert client.deleted_hashes == [([torrents[0]["hash"]], True)]


def _folder(tmp_path: Path, *, stranger: int) -> dict[str, Any]:
    """The first torrent, of 3000 bytes, in a folder holding `stranger`
    bytes more, each file linked elsewhere."""
    folder = tmp_path / "archive"
    for name, size in (("own", 3000), ("stranger", stranger)):
        os.link(_file(folder / name, size), tmp_path / f"{name}.elsewhere")
    return torrent(
        1,
        save_path=str(tmp_path),
        content_path=str(folder),
        size=3000,
        completed=3000,
    )


def test_a_folder_linked_elsewhere_hides_nothing_another_torrent_frees(
    tmp_path: Path,
) -> None:
    other = _torrent(2, _file(tmp_path / "other", 4000, linked=True))
    torrents = [_folder(tmp_path, stranger=9000), other]
    client = library_client(torrents=torrents)
    shell, window = _asked_to_delete(client, 1, 2)
    _known(shell, _scan(one=torrents))
    _says(shell, window, None)
    os.remove(tmp_path / "other.elsewhere")

    _keys(shell, "down", "down", "enter")

    assert client.deleted_hashes == []
    _says(shell, window, 4000)


def test_shared_files_too_are_held_to_their_own_figure(
    tmp_path: Path,
) -> None:
    torrents = _torrents(tmp_path, linked_seed=True)
    client = library_client(torrents=torrents)
    shell, window = _asked_to_delete(client, _SEED)
    _known(shell, _scan(one=torrents))
    assert _notes(window)["shared"].startswith("Frees nothing, breaks ")
    os.remove(tmp_path / "seed.elsewhere")

    _keys(shell, "down", "down", "down", "enter")

    assert client.deleted_hashes == []
    frees = f"Frees {format_bytes(_SEED_SIZE)}, breaks "
    assert _notes(window)["shared"].startswith(frees)


def test_a_figure_no_longer_proven_is_confirmed_again_though_the_same(
    tmp_path: Path,
) -> None:
    """With the file beside the torrent no longer linked, which of the two is
    the torrent's own is what tells whether a last copy goes."""
    torrents = [_folder(tmp_path, stranger=1000)]
    client = library_client(torrents=torrents)
    shell, window = _asked_to_delete(client, 1)
    _known(shell, _scan(one=torrents))
    _says(shell, window, None)
    os.remove(tmp_path / "stranger.elsewhere")

    _keys(shell, "down", "down", "enter")

    assert client.deleted_hashes == []
    assert _UNREAD in screen(shell)
    _says(shell, window, 3000)


def test_two_folders_named_alike_but_for_case_keep_the_sentence(
    tmp_path: Path,
) -> None:
    """The listing counts them once, and both go."""
    torrents = []
    for number, name in ((1, "Rel"), (2, "rel")):
        _file(tmp_path / name / "film", 4000)
        torrents.append(
            torrent(
                number,
                save_path=str(tmp_path),
                content_path=str(tmp_path / name),
                size=4000,
                completed=4000,
            )
        )
    torrents.append(_torrent(3, _file(tmp_path / "witness", 10, linked=True)))
    client = library_client(torrents=torrents)
    shell, window = _asked_to_delete(client, 1, 2)

    _known(shell, _scan(one=torrents))

    _says(shell, window, 4000)
    assert _UNREAD in screen(shell)


def test_two_folders_whose_older_copies_lost_their_links_are_asked_again(
    tmp_path: Path,
) -> None:
    """A film and an older version in each of two folders, hardlinked across.
    Linked elsewhere too, only the lone torrent goes; no longer so, far more
    than it goes, and the figure worked out stays the same."""
    for name, size in (("film", 4000), ("old", 5000)):
        first = _file(tmp_path / "one" / name, size, linked=False)
        (tmp_path / "two").mkdir(exist_ok=True)
        os.link(first, tmp_path / "two" / name)
        os.link(first, tmp_path / f"{name}.elsewhere")
    torrents = [
        torrent(
            number,
            save_path=str(tmp_path),
            content_path=str(tmp_path / folder),
            size=4000,
            completed=4000,
        )
        for number, folder in ((1, "one"), (2, "two"))
    ]
    torrents.append(_torrent(3, _file(tmp_path / "lone", 10)))
    client = library_client(torrents=torrents)
    shell, window = _asked_to_delete(client, 1, 2, 3)
    _known(shell, _scan(one=torrents))
    _says(shell, window, 10)
    for name in ("film", "old"):
        os.remove(tmp_path / f"{name}.elsewhere")

    _keys(shell, "down", "down", "enter")

    assert client.deleted_hashes == []
    assert _UNREAD in screen(shell)


def test_torrents_alone_are_deleted_whatever_the_links_became(
    tmp_path: Path,
) -> None:
    torrents = _torrents(tmp_path, linked_seed=True)
    client = library_client(torrents=torrents)
    shell, _ = _asked_to_delete(client, _KEPT)
    _known(shell, _scan(one=torrents))
    os.remove(tmp_path / "kept.elsewhere")

    _keys(shell, "down", "enter")

    assert client.deleted_hashes == [([torrents[0]["hash"]], False)]


def test_all_together_confirms_again_a_figure_which_moved(
    tmp_path: Path,
) -> None:
    both, window, listed = _on_two_instances(tmp_path)
    both.shell.stage.links = _scan(**listed)
    _read_through(both)
    _says(both.shell, window, 2000)
    os.remove(tmp_path / "home.elsewhere")

    both.press("enter")
    wait(both.shell, 0.5)

    assert [c.deleted_hashes for c in both.clients.values()] == [[], []]
    assert both.shell.stage.window is window
    _read_through(both)
    _says(both.shell, window, 5000)

    both.press("down", "down")
    _read_through(both)
    both.press("enter")
    wait(both.shell, 0.5)

    assert [len(c.deleted_hashes) for c in both.clients.values()] == [1, 1]


def test_all_together_reads_once_before_any_instance_is_sent(
    tmp_path: Path,
) -> None:
    """Two instances hold one file under two names: what the first removes
    changes the links of the second."""
    os.link(_file(tmp_path / "home", 3000), tmp_path / "attic")
    listed = {
        name: [_torrent(1, tmp_path / name)] for name in ("home", "attic")
    }
    both, window = _on_both(listed)
    both.shell.stage.links = _scan(**listed)
    _read_through(both)
    _says(both.shell, window, 3000)
    for name, client in both.clients.items():

        def removes(
            *args: Any,
            path: Path = tmp_path / name,
            send: Any = client.torrents_delete,
            **kwargs: Any,
        ) -> Any:
            os.remove(path)
            return send(*args, **kwargs)

        client.torrents_delete = removes  # type: ignore[method-assign]

    both.press("enter")
    wait(both.shell, 0.5)

    assert [len(c.deleted_hashes) for c in both.clients.values()] == [1, 1]


# -- while it is sent ---------------------------------------------------------


def test_what_was_confirmed_stays_on_screen_until_the_answer(
    tmp_path: Path,
) -> None:
    shell, window, torrents = _question(tmp_path, _KEPT)
    _known(shell, _scan(one=torrents))
    _keys(shell, "down", "down")
    shell.stage.run = _Scan(held=True)

    _keys(shell, "enter")

    assert window.change.sending
    assert _UNREAD not in screen(shell)
    _says(shell, window, None)


def test_all_together_keeps_what_was_confirmed_until_the_answer(
    tmp_path: Path,
) -> None:
    both, window, listed = _on_two_instances(tmp_path)
    both.shell.stage.links = _scan(**listed)
    _read_through(both)
    both.shell.stage.run = _Scan(held=True)

    both.press("enter")

    assert window.change.sending
    assert _UNREAD not in screen(both.shell)
    _says(both.shell, window, 2000)


def test_nothing_read_is_kept_while_the_delete_is_under_way(
    tmp_path: Path,
) -> None:
    shell, _, torrents = _question(tmp_path, _PLAIN)
    _known(shell, _scan(one=torrents))
    _keys(shell, "down", "down")
    held = _Scan(held=True)
    shell.stage.run = held

    _keys(shell, "enter")

    assert len(held.asked) == 1
    assert shell.stage.links is None


def test_all_together_reads_the_files_again_once_they_are_deleted(
    tmp_path: Path,
) -> None:
    listed = {
        name: [_torrent(1, _file(tmp_path / name, 2000))]
        for name in ("home", "attic")
    }
    both = _Together(
        **{name: library_client(torrents=held) for name, held in listed.items()}
    )
    both.shell.stage.scan = run_now
    # The page of Space reads the files.
    both.press("4")
    wait(both.shell, 6)
    before = both.shell.stage.links
    assert before is not None
    both.press("2", "ctrl+a", "a", "d")
    wait(both.shell, 0.5)
    both.press("down", "down")
    _read_through(both)
    # The answer comes after the confirmation, as it does off the screen.
    held = _Scan(held=True)
    both.shell.stage.run = held

    both.press("enter")
    held.run(0)
    assert [len(c.deleted_hashes) for c in both.clients.values()] == [1, 1]

    both.press("4")
    wait(both.shell, 6)

    assert both.shell.stage.links is not None
    assert both.shell.stage.links is not before

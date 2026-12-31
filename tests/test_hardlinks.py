"""Which torrents hold data that nothing outside qBittorrent links to."""

from __future__ import annotations

import builtins
import functools
import io
import itertools
import operator
import os
import threading
import time
import tracemalloc
import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from qbit_core.errors import InvalidInputError
from qbit_core.features import hardlinks
from qbit_core.features.hardlinks import (
    HardlinkScan,
    LinkLibrary,
    LinkState,
    PathMap,
    UnknownLinks,
    add_path_pair,
    holds_known_torrent,
    parse_path_map,
    qbittorrent_folders,
    reread_links,
    scan_hardlinks,
    without_path_pair,
)
from qbit_core.features.shared_files import DeleteFilesReport
from qbit_core.features.space import DiskFreeSpace, free_space_by_disk
from tests.support import make_torrent

MOVIE = 1000


def _write(path: Path, size: int = MOVIE) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def _link(source: Path, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    os.link(source, target)
    return target


def _torrent(
    name: str,
    content: Path | str,
    size: int = MOVIE,
    **extra: Any,
) -> dict[str, Any]:
    values: dict[str, Any] = {
        "hash": name,
        "name": name,
        "content_path": str(content),
        "save_path": os.path.dirname(str(content)),
        "size": size,
        "completed": size,
        "progress": 1,
        "state": "uploading",
    }
    values.update(extra)
    return make_torrent(**values)


def _scan(*torrents: dict, path_map: str = "", **options: Any) -> HardlinkScan:
    library = LinkLibrary(
        "main", torrents, parse_path_map(path_map, "QBIT_PATH_MAP")
    )
    return scan_hardlinks([library], **options)


def _states(scan: HardlinkScan) -> dict[str, LinkState]:
    return {key[1]: links.state for key, links in scan.torrents.items()}


def _why(scan: HardlinkScan, name: str) -> UnknownLinks | None:
    return scan.torrents["main", name].unknown_because


def _proof(tmp_path: Path) -> dict[str, Any]:
    """A torrent whose data a library links: the device counts links."""
    source = _write(tmp_path / "downloads/proof.mkv")
    _link(source, tmp_path / "library/proof.mkv")
    return _torrent("proof", source)


def _nothing_but(*names: str) -> dict[str, LinkState]:
    return dict.fromkeys(names, LinkState.NOT_LINKED)


def test_data_linked_into_a_library_is_told_apart_from_data_that_is_not(
    tmp_path: Path,
) -> None:
    proof = _proof(tmp_path)
    alone = _write(tmp_path / "downloads/alone.mkv")

    scan = _scan(proof, _torrent("alone", alone))

    assert _states(scan) == {
        "proof": LinkState.LINKED,
        "alone": LinkState.NOT_LINKED,
    }
    assert scan.complete


@pytest.mark.parametrize(
    ("linked", "expected"),
    [
        (("movie.nfo", "movie.srt", "sample.mkv"), LinkState.NOT_LINKED),
        # From a tenth of the largest file, a file counts.
        (("movie.mkv",), LinkState.PARTLY),
        (("extra.mkv",), LinkState.PARTLY),
        (("movie.mkv", "extra.mkv"), LinkState.LINKED),
    ],
)
def test_a_torrent_is_judged_on_its_big_files(
    tmp_path: Path, linked: tuple[str, ...], expected: LinkState
) -> None:
    folder = tmp_path / "downloads/film"
    sizes = {
        "movie.mkv": 1000,
        "extra.mkv": 100,
        "sample.mkv": 99,
        "movie.srt": 3,
        "movie.nfo": 1,
    }
    for name, size in sizes.items():
        _write(folder / name, size)
    for name in linked:
        _link(folder / name, tmp_path / "library" / name)

    scan = _scan(
        _proof(tmp_path), _torrent("film", folder, sum(sizes.values()))
    )

    assert _states(scan)["film"] is expected


def test_one_episode_of_a_pack_in_the_library_is_partly(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "downloads/season"
    for episode in range(22):
        _write(folder / f"{episode}.mkv", 100 + episode)
    _link(folder / "4.mkv", tmp_path / "library/4.mkv")

    scan = _scan(_torrent("season", folder, sum(range(100, 122))))

    assert _states(scan) == {"season": LinkState.PARTLY}


def test_two_torrents_sharing_data_are_not_a_use_of_it(
    tmp_path: Path,
) -> None:
    first = _write(tmp_path / "downloads/a/film.mkv")
    second = _link(first, tmp_path / "cross/b/film.mkv")
    torrents = [_torrent("a", first), _torrent("b", second)]

    assert _states(_scan(*torrents)) == _nothing_but("a", "b")

    _link(first, tmp_path / "library/film.mkv")
    assert _states(_scan(*torrents)) == {
        "a": LinkState.LINKED,
        "b": LinkState.LINKED,
    }


def test_two_instances_count_their_links_together(tmp_path: Path) -> None:
    first = _write(tmp_path / "one/film.mkv")
    second = _link(first, tmp_path / "two/film.mkv")

    scan = scan_hardlinks(
        [
            LinkLibrary("one", [_torrent("a", first)]),
            LinkLibrary("two", [_torrent("b", second)]),
        ]
    )

    assert {links.state for links in scan.torrents.values()} == {
        LinkState.NOT_LINKED
    }


def test_two_torrents_on_one_path_count_it_once(tmp_path: Path) -> None:
    source = _write(tmp_path / "downloads/film.mkv")
    _link(source, tmp_path / "library/film.mkv")

    scan = _scan(_torrent("a", source), _torrent("b", source))

    assert set(_states(scan).values()) == {LinkState.LINKED}


def test_one_entry_reached_through_a_linked_folder_counts_once(
    tmp_path: Path,
) -> None:
    source = _write(tmp_path / "downloads/film.mkv")
    _link(source, tmp_path / "library/film.mkv")
    (tmp_path / "alias").symlink_to(tmp_path / "downloads")

    scan = _scan(
        _torrent("a", source), _torrent("b", tmp_path / "alias/film.mkv")
    )

    assert set(_states(scan).values()) == {LinkState.LINKED}


def test_two_spellings_of_one_entry_are_one_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mount which ignores case answers to both, and lists one."""
    source = _write(tmp_path / "downloads/film.mkv")
    _link(source, tmp_path / "library/film.mkv")
    real = os.lstat
    monkeypatch.setattr(
        os,
        "lstat",
        lambda path, **options: real(
            str(path).replace("FILM", "film"), **options
        ),
    )

    scan = _scan(
        _torrent("a", source), _torrent("b", source.with_name("FILM.mkv"))
    )

    assert set(_states(scan).values()) == {LinkState.LINKED}


@pytest.mark.parametrize("one_folder", [True, False])
def test_two_names_a_folder_lists_are_two_links_though_they_differ_by_case(
    tmp_path: Path, one_folder: bool
) -> None:
    folder = tmp_path / "downloads/release"
    upper = _write(folder / "File.bin", 4000)
    lower = _link(upper, folder / "file.bin")
    torrents = (
        [_torrent("a", folder, 8000)]
        if one_folder
        else [_torrent("a", upper, 4000), _torrent("b", lower, 4000)]
    )
    scan = _scan(*torrents, _proof(tmp_path))
    removed = [("main", "a"), ("main", "b")][: len(torrents)]

    assert scan.freed_bytes(removed) == 4000
    assert not scan.only_a_floor(removed)


def _answer(
    monkeypatch: pytest.MonkeyPatch,
    changed: dict[str, Any],
    under: Path,
) -> None:
    """`os.lstat` under `under` answers with the fields of `changed`."""
    real = os.lstat
    fields = ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid", "st_gid")

    def lstat(path: Any, **options: Any) -> Any:
        found = real(path, **options)
        if not str(path).startswith(str(under)):
            return found
        values = [getattr(found, name) for name in fields]
        values += [found.st_size, 0, 0, 0]
        for name, value in changed.items():
            values[fields.index(name)] = value
        return os.stat_result(values)

    monkeypatch.setattr(os, "lstat", lstat)


def test_a_share_which_counts_one_link_proves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proof = _proof(tmp_path)
    alone = _write(tmp_path / "downloads/alone.mkv")
    _answer(monkeypatch, {"st_nlink": 1}, tmp_path)

    scan = _scan(proof, _torrent("alone", alone))

    assert set(_states(scan).values()) == {LinkState.UNKNOWN}
    assert _why(scan, "alone") is UnknownLinks.NO_LINK_COUNTS


def test_links_counted_on_one_device_prove_nothing_of_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proof = _proof(tmp_path)
    share = _write(tmp_path / "share/film.mkv")
    _answer(monkeypatch, {"st_dev": 7}, tmp_path / "share")

    scan = _scan(proof, _torrent("film", share))

    assert _states(scan)["film"] is LinkState.UNKNOWN
    assert _why(scan, "film") is UnknownLinks.NO_LINK_COUNTS


def test_a_file_system_without_inode_numbers_proves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proof = _proof(tmp_path)
    share = _write(tmp_path / "share/film.mkv")
    _answer(monkeypatch, {"st_ino": 0}, tmp_path / "share")

    scan = _scan(proof, _torrent("film", share))

    assert _why(scan, "film") is UnknownLinks.NO_LINK_COUNTS


def _disks(scan: HardlinkScan) -> dict[str, int | None]:
    return {key[1]: links.disk for key, links in scan.torrents.items()}


def test_the_disk_of_a_torrent_read_is_told_even_when_its_links_are_not(
    tmp_path: Path,
) -> None:
    film = _write(tmp_path / "downloads/film.mkv")
    half = _write(tmp_path / "downloads/half.mkv")

    scan = _scan(
        _torrent("film", film),
        _torrent("half", half, 2 * MOVIE, completed=MOVIE, progress=0.5),
    )

    assert set(_states(scan).values()) == {LinkState.UNKNOWN}
    disk = os.stat(tmp_path).st_dev
    assert _disks(scan) == {"film": disk, "half": disk}


def test_each_torrent_tells_its_disk_and_one_on_two_disks_tells_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _write(tmp_path / "downloads/home.mkv")
    away = _write(tmp_path / "share/away.mkv")
    pack = tmp_path / "downloads/pack"
    _write(pack / "a.mkv")
    _write(pack / "far/b.mkv")
    _answer(monkeypatch, {"st_dev": 7}, tmp_path / "share")
    _answer(monkeypatch, {"st_dev": 7}, pack / "far")

    scan = _scan(
        _torrent("home", home),
        _torrent("away", away),
        _torrent("pack", pack, 2 * MOVIE),
    )

    assert _disks(scan) == {
        "home": os.stat(tmp_path).st_dev,
        "away": 7,
        "pack": None,
    }


def test_a_torrent_with_a_part_not_read_tells_no_disk(tmp_path: Path) -> None:
    linked = tmp_path / "downloads/linked"
    _write(linked / "a.mkv")
    (linked / "b.mkv").symlink_to(linked / "a.mkv")
    for name in ("short", "moving", "empty"):
        _write(tmp_path / "downloads" / name / "a.mkv")
    short = tmp_path / "downloads/short"
    moving = tmp_path / "downloads/moving"
    empty = tmp_path / "downloads/empty"

    scan = _scan(
        _torrent("linked", linked),
        # Fewer bytes there than qBittorrent has on disk.
        _torrent("short", short, 3 * MOVIE, completed=2 * MOVIE, progress=0.5),
        _torrent("moving", moving, state="moving"),
        # Nothing on disk says that what is found there is its own.
        _torrent("empty", empty, completed=0, progress=0),
        _torrent("gone", tmp_path / "downloads/gone.mkv"),
    )

    assert set(_disks(scan).values()) == {None}


def test_a_folder_tells_its_disk_where_the_path_map_has_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("qb/tv", "media/tv", "downloads"):
        (tmp_path / name).mkdir(parents=True)
    _answer(monkeypatch, {"st_dev": 7}, tmp_path / "media")
    there = str(tmp_path / "qb")
    folders = (there, f"{there}/tv", str(tmp_path / "downloads"))
    library = LinkLibrary(
        "main",
        [],
        parse_path_map(f"{there}={tmp_path / 'media'}", "V"),
        folders,
    )

    scan = scan_hardlinks([library])

    disk = os.stat(tmp_path).st_dev
    # What the map covers is there, though something has qBittorrent's path.
    assert scan.disks == {
        ("main", there): disk,
        ("main", f"{there}/tv"): 7,
        ("main", str(tmp_path / "downloads")): disk,
    }
    assert str(tmp_path) not in repr((library, scan))


def test_a_folder_which_cannot_be_read_tells_no_disk(tmp_path: Path) -> None:
    (tmp_path / "media/real").mkdir(parents=True)
    _write(tmp_path / "media/file")
    (tmp_path / "media/link").symlink_to(tmp_path / "media/real")
    (tmp_path / "linked").symlink_to(tmp_path / "media/real")
    path_map = parse_path_map(f"/qb={tmp_path / 'media'}", "V")
    folders = (
        "/qb/gone",
        "/qb/file",
        "/qb/link",
        "/qb/link/below",
        str(tmp_path / "linked"),
        "relative",
        "/",
        "",
    )

    scan = scan_hardlinks([LinkLibrary("main", [], path_map, folders)])

    assert scan.disks == {}


class _Mute:
    """Paths that do not answer before the block ends.

    The time limit of a reader ends as soon as one holds it, and not by the
    clock: a loaded machine may start a reader once its limit has passed.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, start: Path) -> None:
        self.limits: list[float | None] = []
        self.held: dict[threading.Thread, str] = {}
        self._answers = threading.Event()
        real, mute = os.lstat, self

        class Reader(threading.Thread):
            def join(self, timeout: float | None = None) -> None:
                if mute._answers.is_set():
                    return super().join(timeout)
                mute.limits.append(timeout)
                while self.is_alive() and self not in mute.held:
                    super().join(0.01)

        def lstat(path: Any, **options: Any) -> os.stat_result:
            if str(path).startswith(str(start)) and not mute._answers.is_set():
                mute.held[threading.current_thread()] = str(path)
                mute._answers.wait(30)
            return real(path, **options)

        monkeypatch.setattr(threading, "Thread", Reader)
        monkeypatch.setattr(os, "lstat", lstat)

    def __enter__(self) -> _Mute:
        return self

    def __exit__(self, *_: object) -> None:
        self._answers.set()
        for reader in self.held:
            reader.join(5)


def test_a_folder_which_does_not_answer_costs_no_torrent_its_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proof = _proof(tmp_path)
    hung = tmp_path / "hung"
    hung.mkdir()
    library = LinkLibrary("main", [proof], folders=(str(hung),))

    with _Mute(monkeypatch, hung) as mute:
        scan = scan_hardlinks([library], time_limit=30)

    assert mute.limits == [30]
    assert [*mute.held.values()] == [str(hung)]
    assert scan.complete
    assert _states(scan) == {"proof": LinkState.LINKED}
    assert scan.disks == {}


def test_a_path_not_there_is_unknown(tmp_path: Path) -> None:
    scan = _scan(_torrent("gone", tmp_path / "gone.mkv"))

    assert _why(scan, "gone") is UnknownLinks.NOT_FOUND
    assert not scan.found("main")


def test_the_longest_folder_of_the_map_wins_part_by_part(
    tmp_path: Path,
) -> None:
    _write(tmp_path / "all/films/a.mkv", 10)
    _write(tmp_path / "films/a.mkv", 20)
    _write(tmp_path / "all/base/b.mkv", 30)
    path_map = (
        f"/qb-data={tmp_path / 'all'},/qb-data/films={tmp_path / 'films'}"
    )

    scan = _scan(
        _torrent("long", "/qb-data/films/a.mkv", 20),
        _torrent("short", "/qb-data/base/b.mkv", 30),
        # `/qb-data` does not hold `/qb-database`.
        _torrent("other", "/qb-database/b.mkv", 30),
        path_map=path_map,
    )

    assert _why(scan, "long") is UnknownLinks.NO_LINK_COUNTS
    assert _why(scan, "short") is UnknownLinks.NO_LINK_COUNTS
    assert _why(scan, "other") is UnknownLinks.NOT_FOUND
    assert scan.found("main")


def test_a_windows_path_is_read_under_its_folder_here(tmp_path: Path) -> None:
    _write(tmp_path / "films/a.mkv")

    scan = _scan(
        _torrent("a", "D:\\Downloads\\films\\a.mkv"),
        path_map=f"d:/downloads={tmp_path}",
    )

    assert scan.found("main")


def test_the_reported_path_is_read_before_the_map(tmp_path: Path) -> None:
    source = _write(tmp_path / "downloads/film.mkv")
    _link(source, tmp_path / "library/film.mkv")
    _write(tmp_path / "elsewhere/film.mkv")
    path_map = f"{tmp_path / 'downloads'}={tmp_path / 'elsewhere'}"

    scan = _scan(_torrent("film", source), path_map=path_map)

    assert _states(scan) == {"film": LinkState.LINKED}


@pytest.mark.parametrize("reported", [MOVIE - 1, MOVIE + 1])
def test_a_reported_path_holding_something_else_leaves_it_to_the_map(
    tmp_path: Path, reported: int
) -> None:
    # The same path exists on this machine and is another file.
    stranger = _write(tmp_path / "downloads/film.mkv", reported)
    real = _write(tmp_path / "mounted/film.mkv")
    _link(real, tmp_path / "library/film.mkv")
    path_map = f"{tmp_path / 'downloads'}={tmp_path / 'mounted'}"

    mapped = _scan(_torrent("film", stranger), path_map=path_map)
    unmapped = _scan(_torrent("film", stranger))

    assert _states(mapped) == {"film": LinkState.LINKED}
    assert _why(unmapped, "film") is UnknownLinks.OTHER_DATA
    assert unmapped.freed_bytes([("main", "film")]) is None


def test_a_folder_may_hold_more_than_its_torrent_and_never_less(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "downloads/film"
    _write(folder / "movie.mkv")

    fuller = _scan(_proof(tmp_path), _torrent("film", folder, MOVIE - 1))
    short = _scan(_proof(tmp_path / "2"), _torrent("film", folder, MOVIE + 1))

    assert _states(fuller)["film"] is LinkState.NOT_LINKED
    assert _why(short, "film") is UnknownLinks.OTHER_DATA


def test_a_download_folder_as_content_is_never_read(tmp_path: Path) -> None:
    # The library sits in the save folder of a torrent without a root folder:
    # read, its link would count as one of the torrents'. No other content is
    # in there, so only this rule keeps the folder unread.
    saved = tmp_path / "downloads"
    source = _write(tmp_path / "films/film.mkv")
    _link(source, saved / "library/film.mkv")

    for folder in ("save_path", "download_path"):
        rootless = {**_torrent("pack", saved), folder: f"{saved}/"}
        scan = _scan(_torrent("film", source), rootless)

        assert _states(scan)["film"] is LinkState.LINKED
        assert _why(scan, "pack") is UnknownLinks.SHARED_FOLDER


def test_a_folder_holding_the_content_of_another_torrent_is_never_read(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "downloads/pack"
    source = _write(folder / "inner/film.mkv")
    _link(source, folder / "library/film.mkv")

    scan = _scan(
        _torrent("film", source),
        _torrent("pack", folder, save_path=str(tmp_path)),
    )

    assert _states(scan)["film"] is LinkState.LINKED
    assert _why(scan, "pack") is UnknownLinks.SHARED_FOLDER


@pytest.mark.parametrize("folder", ["save_path", "download_path"])
def test_a_folder_a_torrent_without_a_root_folder_saves_in_is_not_anothers(
    tmp_path: Path, folder: str
) -> None:
    # Read as the pack's own, the large files of the other torrent would
    # leave the linked one out.
    saved = tmp_path / "downloads/pack"
    _link(_write(saved / "a.mkv"), tmp_path / "library/a.mkv")
    _write(saved / "b.mkv", 20 * MOVIE)
    rootless = {**_torrent("b", saved, 20 * MOVIE), folder: str(saved)}

    scan = _scan(_torrent("a", saved), rootless)

    assert set(_states(scan).values()) == {LinkState.UNKNOWN}
    assert _why(scan, "a") is UnknownLinks.SHARED_FOLDER


def test_two_contents_under_one_content_path_are_not_judged(
    tmp_path: Path,
) -> None:
    mixed = tmp_path / "downloads/season"
    _link(_write(mixed / "a.mkv"), tmp_path / "library/a.mkv")
    _write(mixed / "b.mkv", 20 * MOVIE)
    seeded = tmp_path / "downloads/film"
    _write(seeded / "film.mkv")

    scan = _scan(
        _torrent("a", mixed),
        _torrent("b", mixed, 20 * MOVIE),
        _torrent("seeded", seeded),
        # A cross-seed just added: nothing checked yet, the same content.
        _torrent(
            "added",
            seeded,
            completed=0,
            progress=0,
            state="pausedDL",
        ),
    )

    assert _why(scan, "a") is UnknownLinks.SHARED_FOLDER
    assert _why(scan, "b") is UnknownLinks.SHARED_FOLDER
    assert _states(scan)["seeded"] is LinkState.NOT_LINKED


def test_cross_seeds_which_differ_by_a_small_file_are_still_judged(
    tmp_path: Path,
) -> None:
    torrents = []
    for folder in ("alone", "linked"):
        film = tmp_path / "downloads" / folder
        _write(film / "film.mkv", 100 * MOVIE)
        _write(film / "film.nfo", 10)
        torrents.append(_torrent(f"{folder} plain", film, 100 * MOVIE))
        torrents.append(_torrent(f"{folder} with", film, 100 * MOVIE + 10))
    _link(tmp_path / "downloads/linked/film.mkv", tmp_path / "library.mkv")

    scan = _scan(*torrents)

    assert _states(scan) == {
        "alone plain": LinkState.NOT_LINKED,
        "alone with": LinkState.NOT_LINKED,
        "linked plain": LinkState.LINKED,
        "linked with": LinkState.LINKED,
    }


def test_one_content_path_found_in_two_places_is_two_contents(
    tmp_path: Path,
) -> None:
    proof = _proof(tmp_path)
    libraries = [LinkLibrary("proof", [proof])]
    for name, size in (("one", MOVIE), ("two", 2 * MOVIE)):
        _write(tmp_path / name / "film.mkv", size)
        path_map = parse_path_map(f"/qb={tmp_path / name}", "V")
        torrents = [_torrent("a", "/qb/film.mkv", size)]
        libraries.append(LinkLibrary(name, torrents, path_map))

    scan = scan_hardlinks(libraries)

    assert scan.torrents["one", "a"].state is LinkState.NOT_LINKED
    assert scan.torrents["two", "a"].state is LinkState.NOT_LINKED


def test_a_folder_holding_more_than_its_torrent_does_not_leave_a_link_out(
    tmp_path: Path,
) -> None:
    # A stranger twenty times larger leaves the movie out of the big files.
    linked = tmp_path / "downloads/linked"
    _link(_write(linked / "movie.mkv"), tmp_path / "library/movie.mkv")
    _write(linked / "added by hand.mkv", 20 * MOVIE)
    alone = tmp_path / "downloads/alone"
    _write(alone / "movie.mkv")
    _write(alone / "added by hand.mkv", 20 * MOVIE)

    scan = _scan(_torrent("linked", linked), _torrent("alone", alone))

    assert _why(scan, "linked") is UnknownLinks.OTHER_DATA
    assert _states(scan)["alone"] is LinkState.NOT_LINKED


@pytest.mark.parametrize("where", ["root", "inside", "below the map"])
def test_no_symbolic_link_is_followed(tmp_path: Path, where: str) -> None:
    real = _write(tmp_path / "real/film/movie.mkv")
    local = tmp_path / "local"
    local.mkdir()
    path_map = f"/qb={local}"
    if where == "root":
        (local / "film").symlink_to(real.parent)
        content = "/qb/film"
    elif where == "inside":
        _write(local / "film/other.mkv")
        (local / "film/movie.mkv").symlink_to(real)
        content = "/qb/film"
    else:
        (local / "sub").symlink_to(tmp_path / "real")
        content = "/qb/sub/film"

    scan = _scan(_torrent("film", content), path_map=path_map)

    assert _why(scan, "film") is UnknownLinks.SYMLINK


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="permissions do not stop this user",
)
def test_a_folder_which_cannot_be_listed_is_unknown(tmp_path: Path) -> None:
    folder = tmp_path / "downloads/film"
    _write(folder / "closed/movie.mkv")
    (folder / "closed").chmod(0)
    try:
        scan = _scan(_torrent("film", folder))
    finally:
        (folder / "closed").chmod(0o700)

    assert _why(scan, "film") is UnknownLinks.UNREADABLE


def test_a_file_gone_while_read_leaves_the_torrent_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "downloads/film"
    _write(folder / "movie.mkv")
    real = os.lstat

    def lstat(path: Any, **options: Any) -> Any:
        if str(path).endswith("movie.mkv"):
            raise FileNotFoundError(path)
        return real(path, **options)

    monkeypatch.setattr(os, "lstat", lstat)

    scan = _scan(_torrent("film", folder))

    assert _why(scan, "film") is UnknownLinks.NOT_FOUND


@pytest.mark.parametrize(
    "unfinished",
    [
        {"progress": 0.99},
        {"state": "moving"},
        {"state": "checkingUP"},
        {"state": "missingFiles"},
        {"state": ""},
        {"progress": None},
        {"completed": 0},
        {"completed": None},
    ],
)
def test_a_torrent_not_at_rest_is_unknown_and_its_links_still_count(
    tmp_path: Path, unfinished: dict[str, Any]
) -> None:
    first = _write(tmp_path / "downloads/a/film.mkv")
    second = _link(first, tmp_path / "downloads/b/film.mkv")

    scan = _scan(
        _torrent("done", first), _torrent("other", second, **unfinished)
    )

    assert _why(scan, "other") is UnknownLinks.NOT_COMPLETE
    assert _states(scan)["done"] is LinkState.NOT_LINKED


@pytest.mark.parametrize(
    ("content", "why"),
    [
        ("", UnknownLinks.NO_PATH),
        ("film.mkv", UnknownLinks.NO_PATH),
        ("/", UnknownLinks.NO_PATH),
        ("/qb/../secret/film.mkv", UnknownLinks.NO_PATH),
        ("/qb/./film.mkv", UnknownLinks.NO_PATH),
        ("/qb/film\x00.mkv", UnknownLinks.NO_PATH),
        ("/qb/film\n.mkv", UnknownLinks.NO_PATH),
        ("C:", UnknownLinks.NO_PATH),
        ("\\\\host\\..\\film.mkv", UnknownLinks.NO_PATH),
        ("C:\\films\\film.mkv", UnknownLinks.NOT_FOUND),
        ("/qb/\udcff.mkv", UnknownLinks.NOT_FOUND),
        ("/qb/" + "a" * 5000, UnknownLinks.UNREADABLE),
    ],
)
def test_a_path_which_cannot_be_followed_reads_nothing(
    tmp_path: Path, content: str, why: UnknownLinks
) -> None:
    _write(tmp_path / "secret/film.mkv")

    scan = _scan(
        _torrent("bad", content, save_path="/elsewhere"),
        path_map=f"/qb={tmp_path / 'local'}",
    )

    assert _why(scan, "bad") is why
    assert not scan.found("main")


@pytest.mark.parametrize("field", ["content_path", "save_path", "hash"])
def test_a_listing_field_of_another_type_reads_as_none(
    tmp_path: Path, field: str
) -> None:
    source = _write(tmp_path / "film.mkv")

    for value in (None, 7, ["x"]):
        scan = _scan({**_torrent("a", source), field: value})
        assert len(scan.torrents) == 1


def test_what_the_time_limit_cuts_short_is_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proof = _proof(tmp_path)
    alone = _write(tmp_path / "downloads/alone.mkv")
    hung = _write(tmp_path / "downloads/hung.mkv")

    with _Mute(monkeypatch, hung) as mute:
        scan = _scan(
            _torrent("alone", alone),
            proof,
            _torrent("hung", hung),
            _torrent("after", alone),
            time_limit=30,
        )

    assert mute.limits == [30]
    assert [reader.daemon for reader in mute.held] == [True]
    assert not scan.complete
    assert _why(scan, "hung") is UnknownLinks.TIME_LIMIT
    assert _why(scan, "after") is UnknownLinks.TIME_LIMIT
    # An unread torrent may be the other link, never a proof of one less.
    assert _why(scan, "proof") is UnknownLinks.TIME_LIMIT
    assert _states(scan)["alone"] is LinkState.NOT_LINKED


def test_a_limit_reached_in_a_torrent_not_judged_is_still_told(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _write(tmp_path / "downloads/film.mkv")
    copy = _link(source, tmp_path / "downloads/unfinished/film.mkv")
    real, clock = os.lstat, time.monotonic

    def lstat(path: Any, **options: Any) -> Any:
        if str(path) == str(copy.parent):
            # The limit is reached while this torrent is being read.
            monkeypatch.setattr(time, "monotonic", lambda: clock() + 3600)
        return real(path, **options)

    monkeypatch.setattr(os, "lstat", lstat)

    scan = _scan(
        _torrent("a", source), _torrent("b", copy.parent, progress=0.5)
    )

    assert not scan.complete
    assert _why(scan, "a") is UnknownLinks.TIME_LIMIT
    assert _why(scan, "b") is UnknownLinks.NOT_COMPLETE


def test_no_internal_value_shows_a_path() -> None:
    there = "/Unmistakable"
    values = [
        hardlinks._Place(there, there, (there,)),
        hardlinks._Read(("main", "a"), at=there),
        hardlinks._torrent("main", PathMap(), _torrent("a", there)),
    ]

    assert not any("Unmistakable" in repr(value) for value in values)


def test_rereading_a_mount_which_hangs_does_not_pile_up_readers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    film = _write(tmp_path / "hung/film.mkv")
    release, real = threading.Event(), os.lstat

    def lstat(path: Any, **options: Any) -> Any:
        if str(path) == str(film):
            release.wait(30)
        return real(path, **options)

    monkeypatch.setattr(os, "lstat", lstat)
    before = set(threading.enumerate())
    try:
        scans = [_scan(_torrent("a", film), time_limit=0.05) for _ in range(5)]
        readers = set(threading.enumerate()) - before
    finally:
        release.set()
    for reader in readers:
        reader.join(5)

    assert len(readers) <= 2
    assert not any(scan.complete for scan in scans)
    # Reading starts again once the mount answers.
    assert _scan(_torrent("a", film)).complete


def test_a_defect_of_the_reading_is_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def lstat(path: Any, **options: Any) -> Any:
        raise RuntimeError("defect")

    monkeypatch.setattr(os, "lstat", lstat)

    with pytest.raises(RuntimeError, match="defect"):
        _scan(_torrent("a", tmp_path / "film.mkv"))


def _snapshot(root: Path) -> list[tuple[str, int, int, int]]:
    return sorted(
        (str(path), found.st_size, found.st_mtime_ns, found.st_ctime_ns)
        for path in root.rglob("*")
        for found in [path.lstat()]
    )


def test_no_file_is_opened_and_nothing_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "downloads/film"
    _write(folder / "movie.mkv")
    _write(folder / "movie.nfo", 1)
    torrents = [_proof(tmp_path), _torrent("film", folder, MOVIE + 1)]
    before = _snapshot(tmp_path)

    def refuse(*args: Any, **options: Any) -> Any:
        raise AssertionError("a file was opened or changed")

    with monkeypatch.context() as patched:
        for module, name in (
            (builtins, "open"),
            (io, "open"),
            *((os, name) for name in ("open", "remove", "unlink", "rename")),
            *((os, name) for name in ("replace", "mkdir", "rmdir", "link")),
            *((os, name) for name in ("symlink", "chmod", "utime")),
            *((os, name) for name in ("truncate", "readlink")),
        ):
            patched.setattr(module, name, refuse)
        scan = _scan(*torrents)
        scan.freed_bytes([("main", "film")])

    assert _states(scan)["film"] is LinkState.NOT_LINKED
    assert _snapshot(tmp_path) == before


def test_a_delete_gives_back_only_what_no_link_holds(tmp_path: Path) -> None:
    proof = _proof(tmp_path)
    folder = tmp_path / "downloads/film"
    _link(_write(folder / "movie.mkv"), tmp_path / "library/movie.mkv")
    _write(folder / "movie.nfo", 7)
    alone = _write(tmp_path / "downloads/alone.mkv", 500)

    scan = _scan(
        proof,
        _torrent("film", folder, MOVIE + 7),
        _torrent("alone", alone, 500),
    )

    assert scan.freed_bytes([("main", "film")]) == 7
    assert scan.freed_bytes([("main", "ALONE")]) == 500
    assert scan.freed_bytes([("main", "film"), ("main", "alone")]) == 507
    assert scan.freed_bytes([]) == 0
    assert scan.freed_bytes([("main", "absent")]) is None


def test_cross_seeds_give_data_back_once_and_only_together(
    tmp_path: Path,
) -> None:
    first = _write(tmp_path / "a/film.mkv")
    second = _link(first, tmp_path / "b/film.mkv")

    scan = _scan(
        _torrent("a", first), _torrent("b", second), _torrent("c", first)
    )
    a, b, c = (("main", name) for name in "abc")

    assert scan.freed_bytes([a]) == 0
    assert scan.freed_bytes([b]) == 0
    assert scan.freed_bytes([a, b]) == MOVIE
    assert scan.freed_bytes([a, b, c]) == MOVIE


def test_what_a_folder_holds_beyond_its_torrent_is_not_counted_as_freed(
    tmp_path: Path,
) -> None:
    proof = _proof(tmp_path)
    folder = tmp_path / "downloads/film"
    _write(folder / "movie.mkv")
    _write(folder / "added by hand.mkv", 400)

    scan = _scan(proof, _torrent("film", folder, MOVIE))

    assert scan.freed_bytes([("main", "film")]) == MOVIE


def test_nothing_is_said_of_bytes_freed_without_the_link_counts(
    tmp_path: Path,
) -> None:
    alone = _write(tmp_path / "downloads/alone.mkv")

    scan = _scan(_torrent("alone", alone))

    assert scan.freed_bytes([("main", "alone")]) is None


def test_no_result_holds_a_path(tmp_path: Path) -> None:
    source = _write(tmp_path / "Unmistakable/film.mkv")
    path_map = parse_path_map(f"/qb={tmp_path}", "QBIT_PATH_MAP")
    library = LinkLibrary("main", [_torrent("a", source)], path_map)

    scan = scan_hardlinks([library])

    for shown in (repr(scan), repr(library), repr(path_map)):
        assert "Unmistakable" not in shown
        assert str(tmp_path) not in shown


def test_the_map_reads_pairs_separated_by_commas() -> None:
    assert parse_path_map("", "V") == PathMap()
    assert parse_path_map("  ", "V") == PathMap()
    assert parse_path_map("/a=/b , /c d=/e f,D:\\x=/y", "V").pairs == (
        ("/a", "/b"),
        ("/c d", "/e f"),
        ("D:\\x", "/y"),
    )


@pytest.mark.parametrize(
    "value",
    [
        "/secret",
        "/secret=",
        "=/secret",
        "secret=/b",
        "/secret=b",
        "/=/secret",
        "/a=/b=/secret",
        "/secret=/b,",
        "/secret=/b,/secret/=/c",
        "/a/../secret=/b",
        "/secret=/b\x07",
        "/a,secret=/b",
    ],
)
def test_a_badly_written_map_is_refused_without_quoting_it(
    value: str,
) -> None:
    with pytest.raises(InvalidInputError) as refused:
        parse_path_map(value, "QBIT_HOME_PATH_MAP")

    assert "QBIT_HOME_PATH_MAP" in str(refused.value)
    assert "secret" not in str(refused.value)
    assert refused.value.__cause__ is None


def test_adding_a_pair_keeps_the_others_and_replaces_its_own() -> None:
    value = add_path_pair("", "V", "/a", "/one")
    value = add_path_pair(value, "V", "/b", "/two")

    assert value == "/a=/one,/b=/two"
    assert add_path_pair(value, "V", "/a/", "/three") == "/b=/two,/a/=/three"


@pytest.mark.parametrize(
    ("there", "here"),
    [
        ("/a,b", "/c"),
        ("/a", "/c=d"),
        ("/a", "relative"),
        ("", "/c"),
        ("/a", ""),
    ],
)
def test_a_pair_the_setting_cannot_hold_is_refused(
    there: str, here: str
) -> None:
    with pytest.raises(InvalidInputError):
        add_path_pair("", "V", there, here)


def test_a_pair_is_taken_out_and_the_others_kept() -> None:
    value = "/a=/x, D:\\dl=/y ,/a/b=/z"

    assert without_path_pair(value, "V", "/a/") == "D:\\dl=/y,/a/b=/z"
    assert without_path_pair(value, "V", "d:/DL") == "/a=/x,/a/b=/z"
    assert without_path_pair(value, "V", "/b") == "/a=/x,D:\\dl=/y,/a/b=/z"
    assert without_path_pair("/a=/x", "V", "/a") == ""


def _folders(
    *saved: str,
    free: Mapping[str, int | None] | None = None,
    placed: tuple[str, ...] = (),
    missed: Sequence[str] = (),
) -> list[str]:
    """No torrent of the folders `missed` is found here."""
    torrents = [make_torrent(save_path=path) for path in saved]
    read = [
        DiskFreeSpace(path, None if gib is None else gib * 2**30)
        for path, gib in (free or {}).items()
    ]
    folders = qbittorrent_folders(
        torrents,
        free_space=read,
        placed=placed,
        missed=lambda held: all(t["save_path"] in missed for t in held),
    )
    return list(folders)


_ONE_AND_TWO = (
    "/mnt/data/one/films",
    "/mnt/data/two/series",
    "/mnt/data/two/films",
)


@pytest.mark.parametrize(
    ("saved", "folders"),
    [
        ([], []),
        (["", "relative"], []),
        (["/downloads/films"], ["/downloads/films"]),
        (_ONE_AND_TWO, ["/mnt/data/two", "/mnt/data/one"]),
        (
            ["/srv/media/films", "/srv/media/series/hd/"],
            ["/srv/media/films", "/srv/media/series"],
        ),
        (
            [f"/srv/media/{name}" for name in "abcd"],
            [f"/srv/media/{name}" for name in "abcd"],
        ),
        ([f"/srv/media/{name}" for name in "abcdef"], ["/srv/media"]),
        (
            ["/mnt/a/x", "/mnt/b/y/z", "/srv/c/d"],
            ["/mnt/a", "/mnt/b", "/srv/c/d"],
        ),
        ([f"/{name}/x" for name in "abcde"], [f"/{n}/x" for n in "abcde"]),
        (
            ["/a/1", "/a/2", "/a/3", "/b/c/1", "/b/c/2"],
            ["/a", "/b/c"],
        ),
        (["/downloads", "/downloads/x", "/downloads/y/z"], ["/downloads"]),
        (["/data/a", "/data/a/x", "/data/b/y"], ["/data/a", "/data/b"]),
        (
            ["D:\\dl\\one\\a", "D:\\dl\\two\\a", "d:/DL/Two/b"],
            ["D:/dl/two", "D:/dl/one"],
        ),
        (
            ["\\\\box\\dl\\one\\a", "\\\\box\\dl\\two\\a"],
            ["\\\\box\\dl\\one", "\\\\box\\dl\\two"],
        ),
    ],
)
def test_without_free_space_the_folders_side_by_side_are_disks(
    saved: Sequence[str], folders: list[str]
) -> None:
    assert _folders(*saved) == folders


@pytest.mark.parametrize(
    ("free", "folders"),
    [
        (
            dict(zip(_ONE_AND_TWO, (5, 9, 9), strict=True)),
            ["/mnt/data/two", "/mnt/data/one/films"],
        ),
        (
            {"/srv/media/a": 9, "/srv/media/b": 9, "/srv/media/c": 9},
            ["/srv/media"],
        ),
        # As full as each other, two disks are not told apart.
        ({"/mnt/data/one/a": 9, "/mnt/data/two/a": 9}, ["/mnt/data"]),
        (
            {"/mnt/a": 1, "/mnt/b": 2, "/mnt/c": 3, "/mnt/d": 4, "/mnt/e": 5},
            ["/mnt/a", "/mnt/b", "/mnt/c", "/mnt/d", "/mnt/e"],
        ),
        ({"/downloads": 9, "/downloads/films": 9}, ["/downloads"]),
        (
            {"/downloads": 5, "/downloads/a": 9, "/downloads/b": 9},
            ["/downloads", "/downloads/a", "/downloads/b"],
        ),
        (
            {"/data/a": 5, "/data/b": 5, "/data/c": 9, "/data/d": 9},
            ["/data/a", "/data/b", "/data/c", "/data/d"],
        ),
        (
            {"D:\\dl\\one\\a": 5, "D:\\dl\\two\\a": 9, "D:\\dl\\two\\b": 9},
            ["D:\\dl\\two", "D:\\dl\\one\\a"],
        ),
        # No setting can name a whole drive.
        ({"D:\\a": 9, "D:\\b": 9}, ["D:\\a", "D:\\b"]),
    ],
)
def test_the_free_space_tells_the_disks(
    free: dict[str, int], folders: list[str]
) -> None:
    assert _folders(*free, free=free) == folders


def test_a_disk_has_the_name_the_overview_gives_it() -> None:
    read = [
        DiskFreeSpace(path, gib * 2**30)
        for path, gib in zip(_ONE_AND_TWO, (5, 9, 9), strict=True)
    ]
    torrents = [make_torrent(save_path=path) for path in _ONE_AND_TWO]

    folders = qbittorrent_folders(torrents, free_space=read)

    assert set(folders) == {disk.path for disk in free_space_by_disk(read)}


def test_the_default_folder_alone_tells_no_disk_apart() -> None:
    beside = dict.fromkeys(_ONE_AND_TWO)

    # What an older Web API gives.
    assert _folders(*_ONE_AND_TWO, free=beside | {"/home/dl": 7}) == [
        "/mnt/data/two",
        "/mnt/data/one",
    ]
    assert _folders(*_ONE_AND_TWO, free=beside | {_ONE_AND_TWO[1]: 7}) == [
        "/mnt/data/two",
        "/mnt/data/one",
    ]


def test_a_default_folder_without_a_torrent_is_not_counted() -> None:
    saved = [f"/srv/media/{name}" for name in "abcd"]

    assert _folders(*saved, free={"/srv/media/new": 7}) == saved


def test_what_is_under_the_default_folder_is_on_its_disk() -> None:
    saved = "/downloads/films", "/downloads/series", "/downloads/series"

    assert _folders(*saved) == ["/downloads/series", "/downloads/films"]
    for told in (None, 7):
        assert _folders(*saved, free={"/downloads": told}) == ["/downloads"]


def test_a_folder_without_a_figure_is_with_the_disk_which_holds_it() -> None:
    free = {"/mnt/a/x": 5, "/mnt/a/y": 5, "/mnt/b": 9}
    unread = {"/mnt/a/z": None, "/mnt/c/z": None}

    assert _folders(*free, *unread, free=free | unread) == [
        "/mnt/a",
        "/mnt/b",
        "/mnt/c",
    ]


def test_a_folder_already_placed_stays_as_it_is_named() -> None:
    saved = "/data/a/films", "/data/a/series", "/data/b", "/data/b"

    assert _folders(*saved, placed=("/data/a/films/",)) == [
        "/data/b",
        "/data/a",
        "/data/a/films/",
    ]
    assert _folders(*saved, placed=("/data", "/elsewhere")) == ["/data"]
    # The others are named as they were before.
    beside = "/data/a/films", "/data/b/films/old"
    assert _folders(*beside) == ["/data/a", "/data/b"]
    assert _folders(*beside, placed=("/data/a",)) == ["/data/a", "/data/b"]


def test_a_disk_inside_a_folder_already_placed_is_given_once_missed() -> None:
    free = {"/data/films": 9, "/data/series": 9, "/data/tv/a": 7}
    free |= {"/data/tv/b": 7}
    told = functools.partial(_folders, *free, free=free, placed=("/data",))

    # The folder placed is enough for all of them.
    assert told() == ["/data"]
    assert told(missed=["/data/tv/a"]) == ["/data"]
    assert told(missed=["/data/tv/a", "/data/tv/b"]) == ["/data", "/data/tv"]
    # The disk of the folder placed has its line already.
    assert told(missed=[*free]) == ["/data", "/data/tv"]


def test_what_the_paths_alone_guess_is_not_told_inside_a_folder_placed() -> (
    None
):
    saved = "/data/films", "/data/series"

    assert _folders(*saved, placed=("/data",), missed=saved) == ["/data"]


def test_a_folder_placed_inside_a_disk_missed_keeps_its_line() -> None:
    free = {"/data/films": 9, "/data/tv/a": 7, "/data/tv/b": 7}

    assert _folders(
        *free, free=free, placed=("/data", "/data/tv/b"), missed=[*free]
    ) == ["/data", "/data/films", "/data/tv", "/data/tv/b"]


def test_each_folder_comes_with_its_torrents() -> None:
    torrents = [
        make_torrent(hash=str(number), save_path=path)
        for number, path in enumerate(("/data/a/x", "/data/b", "/data/a/y"))
    ]

    found = qbittorrent_folders(torrents)

    assert {
        name: [t["hash"] for t in held] for name, held in found.items()
    } == {
        "/data/a": ["0", "2"],
        "/data/b": ["1"],
    }


def test_what_a_torrent_is_told_found_by_is_its_own_files(
    tmp_path: Path,
) -> None:
    _write(tmp_path / "film.mkv")
    here = _torrent("here", tmp_path / "film.mkv")
    gone = _torrent("gone", tmp_path / "gone.mkv")

    scan = _scan(here, gone)

    assert scan.found("main", [gone, here])
    assert not scan.found("main", [gone])
    assert not scan.found("other", [here])
    assert scan.missed("main", [gone])
    assert not scan.missed("main", [gone, here])
    assert not scan.missed("other", [gone])
    assert not replace(scan, complete=False).missed("main", [gone])


def test_a_folder_holds_a_known_torrent_when_one_is_found_in_it(
    tmp_path: Path,
) -> None:
    _write(tmp_path / "here/films/film.mkv")
    (tmp_path / "empty").mkdir()
    torrents = [
        _torrent("gone", "/downloads/films/gone.mkv"),
        _torrent("film", "/downloads/films/film.mkv"),
    ]

    def holds(there: str, here: Path) -> bool | None:
        return holds_known_torrent(torrents, there, str(here))

    assert holds("/downloads", tmp_path / "here")
    assert holds("/downloads", tmp_path / "empty") is False
    assert holds("/downloads", tmp_path / "absent") is False
    assert holds("/other", tmp_path / "here") is False
    with pytest.raises(InvalidInputError):
        holds_known_torrent(torrents, "/downloads", "relative")


def test_a_file_of_another_size_is_not_the_known_torrent(
    tmp_path: Path,
) -> None:
    _write(tmp_path / "here/film.mkv", MOVIE + 1)
    torrents = [_torrent("film", "/downloads/film.mkv")]

    here = str(tmp_path / "here")
    assert holds_known_torrent(torrents, "/downloads", here) is False


def test_a_folder_which_does_not_answer_keeps_no_other_from_being_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path / "here/film.mkv")
    torrents = [_torrent("film", "/downloads/film.mkv")]

    def holds(name: str) -> bool | None:
        here = str(tmp_path / name)
        return holds_known_torrent(torrents, "/downloads", here, time_limit=30)

    with _Mute(monkeypatch, tmp_path / "mute") as mute:
        assert [holds(f"mute{number}") for number in range(4)] == [None] * 4
        assert holds("here") is True
        assert holds("nowhere") is False
        # Readers do not pile up in one folder.
        assert [holds("mute0") for _ in range(5)] == [None] * 5
        assert sum("mute0" in path for path in mute.held.values()) == 2


def test_a_mount_which_gives_up_by_itself_did_not_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def lstat(path: Any, **options: Any) -> os.stat_result:
        raise TimeoutError

    monkeypatch.setattr(os, "lstat", lstat)
    torrents = [_torrent("film", "/downloads/film.mkv")]

    assert holds_known_torrent(torrents, "/downloads", str(tmp_path)) is None


def test_a_folder_too_slow_to_be_read_whole_did_not_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.lstat

    def slow(path: Any, **options: Any) -> os.stat_result:
        time.sleep(0.05)
        return real(path, **options)

    monkeypatch.setattr(os, "lstat", slow)
    torrents = [_torrent(str(n), f"/downloads/{n}.mkv") for n in range(50)]

    found = holds_known_torrent(
        torrents, "/downloads", str(tmp_path), time_limit=0.2
    )

    assert found is None


def test_ten_thousand_files_are_read_within_the_limit(tmp_path: Path) -> None:
    torrents = []
    for number in range(100):
        folder = tmp_path / f"downloads/{number}"
        folder.mkdir(parents=True)
        for file in range(100):
            (folder / f"{file}.bin").write_bytes(b"x")
        torrents.append(_torrent(str(number), folder, 100))
    _link(tmp_path / "downloads/0/0.bin", tmp_path / "library.bin")

    scan = _scan(*torrents)

    assert scan.complete
    states = _states(scan)
    assert states.pop("0") is LinkState.PARTLY
    assert set(states.values()) == {LinkState.NOT_LINKED}


@pytest.mark.parametrize(
    "paths",
    [
        ["/a" * 10_000],
        [f"/{number}" + "/a" * 1000 for number in range(100)],
    ],
    ids=["one deep path", "many deep paths"],
)
def test_the_memory_taken_by_deep_paths_grows_with_their_length(
    paths: list[str],
) -> None:
    torrents = [_torrent(str(n), path) for n, path in enumerate(paths)]

    tracemalloc.start()
    try:
        scan = _scan(*torrents)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert peak < 20 * 2**20
    assert set(_states(scan).values()) == {LinkState.UNKNOWN}


def test_the_folder_of_a_deep_path_is_told_at_once() -> None:
    deep = "/a" * 30_000
    torrents = [make_torrent(save_path=f"{deep}/{name}") for name in "xy"]

    began = time.monotonic()
    folders = qbittorrent_folders(torrents, placed=("/b/c",))

    assert time.monotonic() - began < 2
    assert list(folders) == [f"{deep}/{name}" for name in "xy"]


def test_as_many_folders_as_torrents_are_told_at_once() -> None:
    torrents = [make_torrent(save_path=f"/a/{n}/x") for n in range(5000)]

    began = time.monotonic()
    folders = qbittorrent_folders(torrents)

    assert time.monotonic() - began < 2
    assert list(folders) == ["/a"]


def test_the_time_limit_stops_what_comes_before_the_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real, compared = unicodedata.normalize, []

    def slow(form: Any, text: str) -> str:
        if threading.current_thread().daemon:
            compared.append(text)
            time.sleep(0.02)
        return real(form, text)

    monkeypatch.setattr(unicodedata, "normalize", slow)
    torrents = [_torrent(str(n), tmp_path / f"{n}.mkv") for n in range(200)]

    scan = _scan(*torrents, time_limit=0.1)
    time.sleep(0.5)

    assert len(compared) < 15
    assert not scan.complete
    assert _why(scan, "0") is UnknownLinks.TIME_LIMIT


_A = [("main", "a")]


def test_a_reread_takes_the_links_as_they_are_now(tmp_path: Path) -> None:
    source = _write(tmp_path / "downloads/a.mkv")
    other = _link(source, tmp_path / "library/a.mkv")
    scan = _scan(_torrent("a", source))
    assert scan.freed_bytes(_A) == 0

    other.unlink()
    erased = reread_links(scan, _A)
    assert erased is not None and erased.freed_bytes(_A) == MOVIE

    os.link(source, other)
    linked = reread_links(erased, [("main", "A")])
    assert linked is not None and linked.freed_bytes(_A) == 0


@pytest.mark.parametrize("change", ["gone", "replaced", "resized", "a link"])
def test_a_file_which_is_no_longer_the_one_read_rereads_nothing(
    tmp_path: Path, change: str
) -> None:
    source = _write(tmp_path / "downloads/a.mkv")
    _link(source, tmp_path / "library/a.mkv")
    scan = _scan(_torrent("a", source))

    if change == "resized":
        with source.open("ab") as file:
            file.write(b"x")
    else:
        source.rename(tmp_path / "away.mkv")
        if change == "replaced":
            _write(source)
        elif change == "a link":
            source.symlink_to(tmp_path / "away.mkv")

    assert reread_links(scan, _A) is None


@pytest.mark.parametrize(
    "chosen", [("main", "unlisted"), ("main", "half")], ids=["unlisted", "half"]
)
def test_a_torrent_which_was_not_read_is_not_reread(
    tmp_path: Path, chosen: tuple[str, str]
) -> None:
    source = _write(tmp_path / "downloads/a.mkv")
    half = _write(tmp_path / "downloads/half.mkv")
    scan = _scan(_torrent("a", source), _torrent("half", half, progress=0.5))

    assert reread_links(scan, [*_A, chosen]) is None


def test_a_reread_looks_at_the_files_chosen_and_lists_no_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pack = tmp_path / "downloads/pack"
    parts = [_write(pack / "1.mkv"), _write(pack / "2.mkv")]
    other = _write(tmp_path / "downloads/other.mkv")
    scan = _scan(
        _torrent("a", pack, size=2 * MOVIE),
        _torrent("b", other),
        _proof(tmp_path),
    )
    looked, real = [], os.lstat

    def lstat(path: Any, **options: Any) -> Any:
        if threading.current_thread().daemon:
            looked.append(str(path))
        return real(path, **options)

    def scandir(path: Any) -> Any:
        raise AssertionError("a folder was listed")

    monkeypatch.setattr(os, "lstat", lstat)
    monkeypatch.setattr(os, "scandir", scandir)

    assert reread_links(scan, _A) is not None
    assert sorted(looked) == sorted(map(str, parts))


def test_a_reread_gives_up_in_time_and_does_not_pile_up_readers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    film = _write(tmp_path / "downloads/a.mkv")
    scan = _scan(_torrent("a", film), _proof(tmp_path))

    with _Mute(monkeypatch, film) as mute:
        found = [reread_links(scan, _A, time_limit=30) for _ in range(5)]

    assert found == [None] * 5
    assert mute.limits == [30, 30]
    assert len(mute.held) == 2
    assert reread_links(scan, _A) is not None


def _extracted(tmp_path: Path, *, linked: int) -> tuple[Path, dict[str, Any]]:
    """A torrent of two parts, and beside them a file which is not its own.
    The first `linked` of the three have a link outside."""
    folder = tmp_path / "downloads/archive"
    files = [_write(folder / name) for name in ("1.r00", "2.r01", "film.mkv")]
    for file in [*reversed(files)][:linked]:
        _link(file, tmp_path / "library" / file.name)
    return folder, _torrent("a", folder, size=2 * MOVIE)


@pytest.mark.parametrize(
    ("linked", "floor"),
    [(1, True), (2, True), (3, False), (0, False)],
    ids=["the other file", "one of its parts too", "all", "none"],
)
def test_a_folder_with_more_than_its_torrent_beside_a_link_gives_a_floor(
    tmp_path: Path, linked: int, floor: bool
) -> None:
    _, torrent = _extracted(tmp_path, linked=linked)

    scan = _scan(torrent, _proof(tmp_path))

    assert scan.only_a_floor(_A) is floor


def test_a_folder_holding_its_torrent_alone_gives_no_floor(
    tmp_path: Path,
) -> None:
    folder, _ = _extracted(tmp_path, linked=1)

    scan = _scan(_torrent("a", folder, size=3 * MOVIE))

    assert not scan.only_a_floor(_A)
    assert not scan.only_a_floor([("main", "unlisted")])


def test_a_torrent_whose_content_path_changed_counts_as_not_read(
    tmp_path: Path,
) -> None:
    moved = _write(tmp_path / "downloads/a.mkv")
    stays = _write(tmp_path / "downloads/b.mkv")
    torrents = [_torrent("a", moved), _torrent("b", stays)]
    scan = _scan(*torrents, _proof(tmp_path))
    assert scan.since_moved({"main": torrents, "elsewhere": []}) is scan

    now = [_torrent("a", tmp_path / "films/a.mkv"), torrents[1]]
    since = scan.since_moved({"main": now})

    assert _why(since, "a") is UnknownLinks.NOT_FOUND
    assert since.torrents["main", "a"].disk is None
    assert since.freed_bytes(_A) is None
    assert reread_links(since, _A) is None
    assert since.found("main")
    assert since.torrents["main", "b"] == scan.torrents["main", "b"]


def test_a_folder_which_gives_nothing_back_takes_nothing_from_the_others(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "downloads/archive"
    for name, size in (("own.mkv", 3000), ("stranger.bin", 9000)):
        _link(_write(folder / name, size), tmp_path / "library" / name)
    alone = _write(tmp_path / "downloads/alone.mkv", 4000)
    scan = _scan(_torrent("a", folder, 3000), _torrent("b", alone, 4000))
    both = [("main", "a"), ("main", "b")]

    assert scan.freed_bytes(both) == 4000
    assert not scan.only_a_floor(both)


def test_a_file_two_folders_hold_beyond_their_torrents_is_taken_off_once(
    tmp_path: Path,
) -> None:
    first, second = tmp_path / "downloads/one", tmp_path / "downloads/two"
    for folder in (first, second):
        _write(folder / "own.mkv", 1000)
    _link(_write(first / "added.bin", 5000), second / "added.bin")
    alone = _write(tmp_path / "downloads/alone.mkv", 4000)
    parts = tmp_path / "downloads/parts"
    for name in ("1.r00", "2.r01", "added.bin"):
        _write(parts / name, 4000)
    scan = _scan(
        _torrent("a", first, 1000),
        _torrent("b", second, 1000),
        _torrent("c", alone, 4000),
        _torrent("d", parts, 8000),
        _proof(tmp_path),
    )
    a, b, c, d = (("main", name) for name in "abcd")

    # Each own file goes for sure, so "nothing" is not to be claimed.
    assert scan.only_a_floor([a, b])
    # 6000 go for sure: both own files and `c`.
    assert scan.only_a_floor([a, b, c])
    # The added file of `a` and `b` would be taken off twice, and eat into
    # what `d` gives back by itself.
    assert scan.freed_bytes([d]) == 8000
    assert not scan.only_a_floor([d])
    assert scan.only_a_floor([a, b, d])


def test_no_figure_is_claimed_far_under_what_two_folders_give_back(
    tmp_path: Path,
) -> None:
    """Two torrents of one film by hardlinks, each folder holding an older
    version too, hardlinked across the same way."""
    first, second = tmp_path / "downloads/one", tmp_path / "downloads/two"
    for name, size in (("film.mkv", 4000), ("old.mkv", 5000)):
        _link(_write(first / name, size), second / name)
    lone = _write(tmp_path / "downloads/lone.mkv", 10)
    scan = _scan(
        _torrent("a", first, 4000),
        _torrent("b", second, 4000),
        _torrent("c", lone, 10),
        _proof(tmp_path),
    )

    assert scan.only_a_floor([("main", name) for name in "abc"])


def test_no_figure_is_claimed_for_names_of_a_third_torrent_beside_two_others(
    tmp_path: Path,
) -> None:
    downloads = tmp_path / "downloads"
    first = _write(downloads / "one/a.mkv", 3000)
    second = _write(downloads / "two/b.mkv", 3000)
    third = _write(downloads / "three/c.mkv", 5000)
    for own in (first, second):
        _link(third, own.with_name("added.bin"))
    scan = _scan(
        _torrent("a", first.parent, 3000),
        _torrent("b", second.parent, 3000),
        _torrent("c", third.parent, 5000),
        _proof(tmp_path),
    )

    # Both own files go for sure: 6000.
    assert scan.only_a_floor([("main", name) for name in "abc"])


def test_no_figure_is_claimed_past_a_file_of_two_names_beside_a_torrent(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "downloads/archive"
    _write(folder / "film.mkv", 100)
    _link(_write(folder / "extra.bin", 150), folder / "again.bin")
    lone = _write(tmp_path / "downloads/lone.mkv", 5)
    scan = _scan(
        _torrent("a", folder, 100), _torrent("b", lone, 5), _proof(tmp_path)
    )

    assert scan.only_a_floor([("main", "a"), ("main", "b")])


def test_a_folder_read_under_two_spellings_may_keep_its_files_once(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "downloads/archive"
    for name, size in (("x.bin", 1000), ("y.bin", 2000), ("z.bin", 3000)):
        _write(folder / name, size)
    (tmp_path / "alias").symlink_to(tmp_path / "downloads")
    scan = _scan(
        _torrent("a", folder, 3000),
        _torrent("b", tmp_path / "alias/archive", 4000),
        _proof(tmp_path),
    )

    # 4000 go for sure, whichever files each torrent has.
    assert scan.only_a_floor([("main", "a"), ("main", "b")])


def test_torrents_of_one_folder_which_may_have_files_each_give_no_figure(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "downloads/show"
    names = "abcde"
    for name in names:
        _write(folder / f"{name}.mkv")
    scan = _scan(*(_torrent(name, folder) for name in names), _proof(tmp_path))

    assert scan.only_a_floor([("main", name) for name in names])


def test_no_more_stays_than_the_files_which_may_stay(tmp_path: Path) -> None:
    linked = tmp_path / "downloads/linked"
    for name, size in (("own.mkv", 1000), ("stranger.bin", 3000)):
        _link(_write(linked / name, size), tmp_path / "library" / name)
    parts = tmp_path / "downloads/parts"
    for name in ("1.r00", "2.r01", "3.r02", "added.bin"):
        _write(parts / name)
    lone = _write(tmp_path / "downloads/lone.mkv", 4000)
    scan = _scan(
        _torrent("a", linked),
        _torrent("b", parts, 3000),
        _torrent("c", lone, 4000),
    )
    all_three = [("main", name) for name in "abc"]

    assert scan.freed_bytes(all_three) == 7000
    assert not scan.only_a_floor(all_three)


@pytest.mark.parametrize(
    ("files", "size"),
    (
        ({"a.mkv": 4000, "b.mkv": 4000, "both.nfo": 1}, 4001),
        ({f"{number}.mkv": 1000 for number in range(1, 6)}, 3000),
    ),
    ids=["a film each", "three episodes of five each"],
)
def test_no_figure_is_claimed_for_torrents_of_one_folder_and_one_size(
    tmp_path: Path, files: dict[str, int], size: int
) -> None:
    """They may hold different files of it, and much more then goes."""
    folder = tmp_path / "downloads/show"
    for name, held in files.items():
        _write(folder / name, held)
    scan = _scan(
        _torrent("a", folder, size),
        _torrent("b", folder, size),
        _proof(tmp_path),
    )

    assert scan.only_a_floor([("main", "a"), ("main", "b")])


def test_no_figure_is_claimed_for_a_folder_and_one_inside_it(
    tmp_path: Path,
) -> None:
    """The folder inside is read through a second path: by the same one, the
    folder around it is not read."""
    folder = tmp_path / "downloads/pack"
    _write(folder / "own.mkv", 5000)
    _write(folder / "sub/inner.mkv", 4000)
    (tmp_path / "alias").symlink_to(tmp_path / "downloads")
    scan = _scan(
        _torrent("a", folder, 5000),
        _torrent("b", tmp_path / "alias/pack/sub", 4000),
        _proof(tmp_path),
    )

    # All 9000 go.
    assert scan.only_a_floor([("main", "a"), ("main", "b")])


@pytest.mark.parametrize("folders", [("one", "one"), ("one", "two")])
def test_a_small_file_beside_two_torrents_of_one_film_costs_no_figure(
    tmp_path: Path, folders: tuple[str, str]
) -> None:
    downloads = tmp_path / "downloads"
    first, second = (downloads / folder for folder in folders)
    film = _write(first / "film.mkv", 4000)
    if second != first:
        _link(film, second / "film.mkv")
        _write(second / "second.nfo", 1)
    _write(first / "first.nfo", 1)
    scan = _scan(
        _torrent("a", first, 4000),
        _torrent("b", second, 4000),
        _proof(tmp_path),
    )
    both = [("main", "a"), ("main", "b")]

    assert scan.freed_bytes(both) == 4000
    assert not scan.only_a_floor(both)


_Folders = list[list[int]]


def _splits(count: int, used: int = 0) -> Iterator[list[int]]:
    """Each way to group `count` names into files."""
    if not count:
        yield []
        return
    for block in range(used + 1):
        for rest in _splits(count - 1, max(used, block + 1)):
            yield [block, *rest]


_MadeUp = tuple[
    _Folders, list[int], list[tuple[int, ...]], list[int], list[int]
]


def _made_up() -> Iterator[_MadeUp]:
    """Two or three torrents, each with its own file, in folders holding up to
    three names more: the names of each folder, the folder and the names of
    each torrent, the file each name is of, and the size and outside links of
    each file."""
    layouts = (
        ((0, 1), ""),
        ((0, 0), ""),
        # One folder read under two spellings.
        ((0, 1), "spelled twice"),
        # The folder of the second torrent inside that of the first.
        ((0, 1), "nested"),
        # Two films and one file which is both torrents'.
        ((0, 0), "sharing a file"),
        ((0, 1, 2), ""),
        ((0, 0, 1), ""),
    )
    for of, how in layouts:
        holds: list[tuple[int, ...]] = [(t,) for t in range(len(of))]
        if how == "sharing a file":
            holds = [(*own, len(of)) for own in holds]
        for extras in itertools.product(range(4), repeat=max(of) + 1):
            folders: _Folders = [[] for _ in extras]
            for torrent, folder in enumerate(of):
                folders[folder].append(torrent)
            count = len(of)
            for folder, extra in enumerate(extras):
                folders[folder] += range(count, count + extra)
                count += extra
            if how == "spelled twice":
                folders = [[*folders[0], *folders[1]]] * 2
            elif how == "nested":
                folders = [[*folders[0], *folders[1]], folders[1]]
            # Six names would take over twice as long as all the rest.
            if count > 5 or count <= max(map(max, holds)):
                continue
            # With five names, a small file linked elsewhere is left out.
            sorts = ((1, 0), (5, 0), (5, 1), (1, 1))[: 3 if count > 4 else 4]
            for split in _splits(count):
                files = range(max(split) + 1)
                for kinds in itertools.product(sorts, repeat=len(files)):
                    sizes, outside = zip(*kinds, strict=True)
                    yield folders, list(of), holds, split, [*sizes, *outside]


def test_no_figure_claims_more_than_surely_goes_whatever_the_files_are() -> (
    None
):
    checked = claimed = 0
    for folders, of, holds, split, kinds in _made_up():
        files = len(kinds) // 2
        sizes, outside = kinds[:files], kinds[files:]
        names = [
            sum(1 << name for name in range(len(split)) if split[name] == file)
            for file in range(files)
        ]
        size_of = [sizes[file] for file in split]
        # What goes with each set of names, and each set a torrent may be.
        chosen = sorted({name for folder in of for name in folders[folder]})
        everything = sum(1 << name for name in chosen)
        # As made: the files each torrent holds.
        own = sum(1 << name for name in set(itertools.chain(*holds)))
        wanted = [sum(size_of[name] for name in names) for names in holds]
        may_be = []
        for torrent, folder in enumerate(of):
            sets = []
            for length in range(1, len(folders[folder]) + 1):
                for part in itertools.combinations(folders[folder], length):
                    held = sum(size_of[name] for name in part)
                    if held == wanted[torrent]:
                        sets.append(sum(1 << name for name in part))
            may_be.append(sets)

        worlds = {
            functools.reduce(operator.or_, world)
            for world in itertools.product(*may_be)
        }
        goes = {
            mask: sum(
                size
                for size, links, whole in zip(
                    sizes, outside, names, strict=True
                )
                if not links and whole & mask == whole
            )
            for mask in worlds.union({everything, own}, *may_be)
        }
        surely = min(goes[world] for world in worlds)

        scan = HardlinkScan(
            torrents={},
            _devices=frozenset({1}),
            _reads={
                ("", str(torrent)): hardlinks._Read(
                    ("", str(torrent)),
                    tuple(
                        hardlinks._File(
                            entry=name,
                            inode=(1, split[name]),
                            links=names[split[name]].bit_count()
                            + outside[split[name]],
                            size=size_of[name],
                        )
                        for name in folders[folder]
                    ),
                    on_disk=wanted[torrent],
                    root=folder,
                )
                for torrent, folder in enumerate(of)
            },
        )
        keys = [("", str(torrent)) for torrent in range(len(of))]
        freed = scan.freed_bytes(keys)
        floor = scan.only_a_floor(keys)

        made = (folders, of, split, sizes, outside, freed, floor)
        assert freed is not None and freed <= surely, made
        if not floor:
            # What is claimed is what surely goes, of the whole selection.
            assert freed == surely, made
            assert freed or not goes[everything], made
            # Torrents of one folder may well differ: nothing is claimed
            # which would be short of the files of one of them.
            if len({tuple(folders[folder]) for folder in of}) == 1:
                assert freed == goes[own], made
            # A listing takes folders named alike but for case for one.
            listed = DeleteFilesReport(
                freed_bytes=max(wanted), freed_is_minimum=len(set(wanted)) > 1
            )
            if not (listed.freed_is_minimum or listed.disproved_by(freed)):
                assert min(listed.freed_bytes or 0, freed) == surely, made
        if all(
            sum(size_of[name] for name in folders[folder])
            <= max(wanted[t] for t, its in enumerate(of) if its == folder)
            for folder in of
        ):
            assert (freed, floor) == (surely, False), made
        else:
            claimed += not floor
        checked += 1
    assert checked > 40_000
    # Claiming nothing at all would pass every line above.
    assert claimed > 7_000

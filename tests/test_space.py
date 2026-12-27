"""The library by disk, folder and torrent, and the free space of each disk."""

from __future__ import annotations

import csv
import io
import json
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.features.space import (
    MAX_FREE_SPACE_READS,
    build_space_usage,
    read_free_space,
    split_smallest,
)
from qbit_ops.cli.app import app
from tests.support import FakeQbitClient, make_torrent


def _torrent(name: str, path: str, category: str, **extra: Any) -> dict:
    values: dict[str, Any] = {
        "hash": name,
        "name": name,
        "save_path": path,
        "category": category,
        "size": 100,
        "completed": 100,
        "state": "uploading",
    }
    values.update(extra)
    return make_torrent(**values)


def test_the_library_is_arranged_by_save_path_folder_and_size() -> None:
    usage = build_space_usage(
        [
            _torrent("a", "/data", "films", size=10, completed=10),
            _torrent("b", "/data/", "films", size=30, completed=30),
            _torrent("c", "/data", "", size=500, completed=500),
            _torrent("d", "/ssd", "films", size=40, completed=20),
        ]
    )

    assert [disk.path for disk in usage.disks] == ["/data", "/ssd"]
    data = usage.disks[0]
    assert [folder.name for folder in data.folders] == ["", "films"]
    assert [t.name for t in data.folders[1].torrents] == ["b", "a"]
    assert (data.on_disk, data.size) == (540, 540)
    assert (usage.on_disk, usage.size, usage.on_disk_unknown) == (560, 580, 0)


def test_sibling_save_paths_are_never_merged() -> None:
    usage = build_space_usage(
        [_torrent("a", "/mnt/one", ""), _torrent("b", "/mnt/two", "")]
    )

    assert [disk.path for disk in usage.disks] == ["/mnt/one", "/mnt/two"]


def test_a_root_save_path_keeps_its_separator_and_none_stays_unknown() -> None:
    usage = build_space_usage(
        [_torrent("a", "/", ""), _torrent("b", "", "", completed=1)]
    )

    assert [disk.path for disk in usage.disks] == ["/", None]


def test_an_unknown_size_is_never_counted_as_zero() -> None:
    missing = _torrent("gone", "/data", "", state="missingFiles")
    checking = _torrent(
        "check", "/data", "", state="checkingUP", completed=3, size=100
    )
    unread = _torrent("unread", "/ssd", "", completed=None, size=-1)

    usage = build_space_usage(
        [missing, checking, _torrent("a", "/data", ""), unread]
    )

    data, ssd = usage.disks
    assert (data.on_disk, data.on_disk_unknown) == (100, 2)
    assert (ssd.on_disk, ssd.size, ssd.on_disk_unknown) == (None, None, 1)
    assert [t.on_disk for t in data.folders[0].torrents] == [100, None, None]


def test_each_torrent_carries_its_state_and_rates() -> None:
    usage = build_space_usage(
        [_torrent("a", "/data", "", state="stoppedUP", upspeed=7, progress=1)]
    )

    torrent = usage.disks[0].folders[0].torrents[0]
    assert (torrent.state, torrent.state_group) == ("stoppedUP", "stopped")
    assert (torrent.upload_rate, torrent.progress) == (7, 1.0)


def test_small_and_unknown_torrents_are_grouped_into_one_rest() -> None:
    usage = build_space_usage(
        [
            _torrent("big", "/data", "", completed=900),
            _torrent("edge", "/data", "", completed=50),
            _torrent("small", "/data", "", completed=10),
            _torrent("gone", "/data", "", state="missingFiles"),
        ]
    )

    kept, rest = split_smallest(usage.disks[0].folders[0].torrents, below=50)

    assert [t.name for t in kept] == ["big", "edge"]
    assert rest is not None
    assert (rest.count, rest.on_disk, rest.on_disk_unknown) == (2, 10, 1)
    assert rest.hashes == ("small", "gone")
    assert split_smallest(kept, below=50) == (kept, None)


def test_an_empty_library_has_nothing_to_fill_a_disk() -> None:
    usage = build_space_usage([])

    assert (usage.disks, usage.on_disk, usage.on_disk_unknown) == ((), 0, 0)


_LIBRARY = [
    _torrent("a", "/ssd", ""),
    _torrent("b", "/data", ""),
    _torrent("c", "/data/", ""),
    _torrent("d", "/archive", ""),
    _torrent("e", "", ""),
]


def _free(client: FakeQbitClient, api_version: str | None) -> list[tuple]:
    disks = read_free_space(
        client, _LIBRARY, api_version=api_version, default_path_free=500
    )
    return [(disk.path, disk.free_bytes) for disk in disks]


@pytest.mark.parametrize("api_version", ["2.15.2", "2.16.2"])
def test_each_path_in_use_is_asked_once_after_the_default(
    api_version: str,
) -> None:
    client = FakeQbitClient()
    client.free_space_at = {"/data": 500, "/ssd": 0, "/archive": -1}

    free = _free(client, api_version)

    assert free == [("/data", 500), ("/archive", None), ("/ssd", 0)]
    assert [name for name, _, _ in client.calls] == [
        "app_default_save_path",
        *["app_get_free_space_at_path"] * 3,
    ]


@pytest.mark.parametrize("api_version", ["2.15.1", "2.9.3", "", "v?", None])
def test_an_older_web_api_gives_the_default_path_alone(
    api_version: str | None,
) -> None:
    client = FakeQbitClient()

    free = _free(client, api_version)

    assert free == [("/data", 500), ("/archive", None), ("/ssd", None)]
    assert [name for name, _, _ in client.calls] == ["app_default_save_path"]


@pytest.mark.parametrize("free_space", [-1, None])
def test_an_unknown_default_free_space_stays_unknown(
    free_space: int | None,
) -> None:
    disks = read_free_space(
        FakeQbitClient(),
        [],
        api_version="2.9.3",
        default_path_free=free_space,
    )

    assert [(disk.path, disk.free_bytes) for disk in disks] == [("/data", None)]


def test_paths_past_the_bound_are_listed_as_unknown() -> None:
    client = FakeQbitClient()
    library = [
        _torrent(str(index), f"/d/{index:03}", "")
        for index in range(MAX_FREE_SPACE_READS + 2)
    ]
    client.free_space_at = {t["save_path"]: 1 for t in library} | {"/data": 1}

    disks = read_free_space(
        client, library, api_version="2.15.2", default_path_free=None
    )

    assert len(disks) == MAX_FREE_SPACE_READS + 3
    assert [disk.free_bytes for disk in disks[-4:]] == [1, None, None, None]


@pytest.mark.parametrize(
    "arguments", [[], ["--format", "json"], ["--format", "csv"]]
)
def test_status_shows_one_line_per_disk(
    configure_qbit_backend, arguments: list[str]
) -> None:
    client = FakeQbitClient(
        torrents=[_torrent("a", "/mnt/tv_[shows]", "")], free_space=2048
    )
    configure_qbit_backend(client=client)

    output = CliRunner().invoke(app, ["status", *arguments]).stdout

    if arguments == ["--format", "json"]:
        assert json.loads(output)["disks"] == [
            {"save_path": "/data", "free_bytes": 2048},
            {"save_path": "/mnt/tv_[shows]", "free_bytes": None},
        ]
    elif arguments:
        rows = list(csv.reader(io.StringIO(output)))
        assert ["disks", "/data", "2048"] in rows
        assert ["disks", "/mnt/tv_[shows]", ""] in rows
    else:
        lines = [line.split() for line in output.splitlines()]
        assert ["/data", "2.0", "KiB", "free"] in lines
        assert ["/mnt/tv_[shows]", "unavailable"] in lines

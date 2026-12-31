"""The library by disk, folder and torrent, and the free space of each disk."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from typing import Any

import pytest
import qbittorrentapi
from typer.testing import CliRunner

from qbit_core.errors import QbitAuthenticationError, QbitConnectionError
from qbit_core.features.space import (
    MAX_FREE_SPACE_READS,
    DiskFreeSpace,
    build_space_usage,
    free_space_by_disk,
    free_space_of,
    read_free_space,
    read_free_space_lent,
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
            _torrent("big", "/data", "", size=900, completed=20),
            _torrent("edge", "/data", "", size=50, completed=50),
            _torrent("small", "/data", "", size=10, completed=10),
            _torrent("odd", "/data", "", size=-1, completed=0),
        ]
    )

    kept, rest = split_smallest(usage.disks[0].folders[0].torrents, below=50)

    # A torrent is grouped for its size, not for what of it is on disk.
    assert [t.name for t in kept] == ["edge", "big"]
    assert rest is not None
    assert (rest.count, rest.size, rest.on_disk) == (2, 10, 10)
    assert rest.hashes == ("small", "odd")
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


def test_each_request_is_lent_a_client_for_itself_alone() -> None:
    client = FakeQbitClient()
    client.free_space_at = {"/data": 5, "/ssd": 7}
    asked = []

    @contextmanager
    def lend() -> Iterator[FakeQbitClient]:
        client.calls.clear()
        yield client
        asked.append([name for name, *_ in client.calls])

    disks = read_free_space_lent(
        lend,
        [_torrent("a", "/ssd", "")],
        api_version="2.16.0",
        default_path_free=None,
    )

    assert [disk.free_bytes for disk in disks] == [5, 7]
    assert asked == [
        ["app_default_save_path"],
        ["app_get_free_space_at_path"],
        ["app_get_free_space_at_path"],
    ]


@pytest.mark.parametrize(
    ("api_version", "asked", "free"),
    [("2.16.0", ["/new"], 7), ("2.15.1", [], None)],
)
def test_the_figures_kept_are_not_asked_for_again(
    api_version: str, asked: list[str], free: int | None
) -> None:
    client = FakeQbitClient()
    client.free_space_at = {"/data": 50, "/ssd": 70, "/new": 7}
    kept = (DiskFreeSpace("/ssd", 6), DiskFreeSpace("/data", 5))

    disks = read_free_space_lent(
        lambda: nullcontext(client),
        [_torrent("a", "/ssd", ""), _torrent("b", "/new", "")],
        api_version=api_version,
        default_path_free=50,
        kept=kept,
    )

    assert disks == (*kept, DiskFreeSpace("/new", free))
    assert client.calls == [
        ("app_get_free_space_at_path", (), {"path": path}) for path in asked
    ]


def test_the_figures_kept_count_in_the_bound() -> None:
    client = FakeQbitClient()
    kept = tuple(
        DiskFreeSpace(f"/d/{index:03}", index)
        for index in range(MAX_FREE_SPACE_READS - 1)
    )

    disks = read_free_space_lent(
        lambda: nullcontext(client),
        [_torrent("a", "/new/a", ""), _torrent("b", "/new/b", "")],
        api_version="2.16.0",
        default_path_free=None,
        kept=kept,
    )

    assert disks[len(kept) :] == (
        DiskFreeSpace("/new/a", None),
        DiskFreeSpace("/new/b", None, over_limit=True),
    )
    assert len(client.calls) == 1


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
    assert [disk.over_limit for disk in disks[-4:]] == [False, True, True, True]
    assert not any(disk.over_limit for disk in disks[:-3])


def test_the_reads_are_shared_between_the_folders() -> None:
    crowded = [f"/srv/films/{index:03}" for index in range(60)]
    others = ["/srv/tv/a", "/srv/tv/b", "/ssd"]
    client = FakeQbitClient()
    client.free_space_at = dict.fromkeys([*crowded, *others, "/data"], 1)

    disks = read_free_space(
        client,
        [_torrent(path, path, "") for path in [*crowded, *others]],
        api_version="2.15.2",
        default_path_free=None,
    )

    read = [disk.path for disk in disks if not disk.over_limit]
    unread = [disk.path for disk in disks if disk.over_limit]
    assert len(read) == MAX_FREE_SPACE_READS
    assert set(others) < set(read)
    # What was read comes first, each part in path order.
    assert [disk.path for disk in disks] == [*read, *unread]
    assert read == ["/data", *sorted(read[1:])]
    assert unread == sorted(unread)


_GIB = 2**30


@pytest.mark.parametrize(
    ("read", "disks"),
    [
        (
            {"/srv/a": 9, "/srv/b/c": 9, "/srv/b/d": 9, "/ssd/x": 5},
            {"/srv": 9, "/ssd/x": 5},
        ),
        ({"/srv/tv": 9, "/srv/tv/new": 9}, {"/srv/tv": 9}),
        ({"/srv/a": 9, "/srv/b": 8.9}, {"/srv": 8.9}),
        ({"/srv/a": 9, "/srv/b": 8}, {"/srv/a": 9, "/srv/b": 8}),
        ({"/data": 9, "/ssd": 9, "/": 9}, {"/data": 9, "/ssd": 9, "/": 9}),
        (
            {"/srv/a": 9, "/srv/b": 9, "/mnt/x": 9},
            {"/srv": 9, "/mnt/x": 9},
        ),
        ({"/srv/tv": 9, "/srv/tv-4k": 9}, {"/srv": 9}),
        ({"D:\\a\\x": 9, "D:\\a\\y": 9}, {"D:\\a": 9}),
        ({"D:/films": 9, "D:/tv": 9, "E:/tv": 9}, {"D:/": 9, "E:/tv": 9}),
        (
            {r"\\nas\one\a": 9, r"\\nas\one\b": 9, r"\\nas\two\a": 9},
            {r"\\nas\one": 9, r"\\nas\two\a": 9},
        ),
    ],
    ids=[
        "one folder",
        "inside another",
        "written meanwhile",
        "two disks",
        "nothing shared",
        "as full by chance",
        "names alike",
        "a drive",
        "two drives",
        "two shares",
    ],
)
def test_the_paths_of_one_disk_are_one_line(
    read: dict[str, float], disks: dict[str, float]
) -> None:
    found = free_space_by_disk(
        [DiskFreeSpace(path, int(gib * _GIB)) for path, gib in read.items()]
    )

    assert {disk.path: disk.free_bytes for disk in found} == {
        path: int(gib * _GIB) for path, gib in disks.items()
    }
    # The disk of the default save path stays the first.
    assert next(iter(read)).startswith(found[0].path)


def test_a_path_without_a_figure_goes_with_the_folder_that_holds_it() -> None:
    read = [
        DiskFreeSpace("/srv/a", None, over_limit=True),
        DiskFreeSpace("/srv/tv/a", 9 * _GIB),
        DiskFreeSpace("/srv/tv/b", 9 * _GIB),
        DiskFreeSpace("/srv/b/c", None, over_limit=True),
        DiskFreeSpace("/srv/tv/c/d", None, over_limit=True),
    ]

    assert free_space_by_disk(read) == (
        DiskFreeSpace("/srv/tv", 9 * _GIB),
        DiskFreeSpace("/srv", None, over_limit=True),
    )


def test_an_older_web_api_gives_one_disk_and_what_it_does_not_say() -> None:
    library = [
        _torrent(path, path, "")
        for path in ("/data/tv", "/data/films", "/srv/a", "/srv/b")
    ]

    disks = read_free_space(
        FakeQbitClient(), library, api_version="2.11.0", default_path_free=7
    )

    assert free_space_by_disk(disks) == (
        DiskFreeSpace("/data", 7),
        DiskFreeSpace("/srv", None),
    )


def test_two_disks_under_one_folder_do_not_share_a_name() -> None:
    free = {"/srv/a": 9, "/srv/b": 5, "/srv/c": 9, "/srv/d": 5}
    free |= {"/srv/b/x": 2, "/srv/b/y": 2}
    read = [DiskFreeSpace(path, gib * _GIB) for path, gib in free.items()]

    assert [disk.path for disk in free_space_by_disk(read)] == [
        "/srv/a",
        "/srv/d",
        "/srv/b",
    ]


@pytest.mark.parametrize(
    ("path", "free"),
    [
        ("/srv/data/a", 9),
        ("/srv/data/unread", 8.9),
        ("/srv/data/deep/er/still", 8.9),
        ("/srv/data/deep/disk/unread", 2),
        ("/srv/tv/unread", 5),
        ("/srv/database", None),
        ("/ssd/unread", None),
        ("/", None),
    ],
)
def test_a_path_not_read_has_the_free_space_of_its_disk(
    path: str, free: float | None
) -> None:
    figures = {"/srv/data/a": 9, "/srv/data/b": 8.9, "/srv/tv/a": 5}
    figures |= {"/srv/tv/b": 5, "/ssd/films": 7}
    figures |= {f"/srv/data/deep/disk/{name}": 2 for name in "ab"}
    read = [
        DiskFreeSpace(name, int(gib * _GIB)) for name, gib in figures.items()
    ]
    read.append(DiskFreeSpace("/srv/data/unread", None, over_limit=True))

    said = free_space_of(read, path)

    assert said == (None if free is None else int(free * _GIB))


def test_no_path_is_past_the_bound_when_none_is_read() -> None:
    library = [
        _torrent(str(index), f"/d/{index:03}", "")
        for index in range(MAX_FREE_SPACE_READS + 2)
    ]

    disks = read_free_space(
        FakeQbitClient(), library, api_version="2.11.0", default_path_free=1
    )

    assert not any(disk.over_limit for disk in disks)


@pytest.mark.parametrize(
    ("extra", "said"),
    [
        (0, None),
        (1, "1 more save path not read"),
        (3, "3 more save paths not read"),
    ],
)
def test_status_says_how_many_paths_it_did_not_read(
    configure_qbit_backend, extra: int, said: str | None
) -> None:
    # With the default path, `extra` paths past the bound.
    library = [
        _torrent(str(index), f"/d/{index:03}", "")
        for index in range(MAX_FREE_SPACE_READS - 1 + extra)
    ]
    client = FakeQbitClient(torrents=library, api_version="2.15.2")
    configure_qbit_backend(client=client)

    table = CliRunner().invoke(app, ["status"]).stdout
    payload = json.loads(
        CliRunner().invoke(app, ["status", "--format", "json"]).stdout
    )

    listed = [line for line in table.splitlines() if line.startswith("/d/")]
    assert len(listed) == MAX_FREE_SPACE_READS - 1
    notices = [
        line.strip() for line in table.splitlines() if "not read" in line
    ]
    assert notices == ([said] if said else [])
    assert [disk["over_limit"] for disk in payload["disks"]] == (
        [False] * MAX_FREE_SPACE_READS + [True] * extra
    )


_PATHS = ["/data", "/a", "/b", "/c"]
_WHERE = {
    "default": ["default"],
    "first": ["/a"],
    "last": ["/c"],
    "all": ["default", *_PATHS],
}
# qBittorrent answered, with an error or with something unreadable.
_ANSWERED = [
    qbittorrentapi.InvalidRequest400Error(),
    qbittorrentapi.NotFound404Error(),
    qbittorrentapi.Conflict409Error(),
    qbittorrentapi.InternalServerError500Error(),
    qbittorrentapi.APIError("Exception during response parsing."),
]
_UNANSWERED = [
    qbittorrentapi.APIConnectionError("Connection Error: reset"),
    qbittorrentapi.APIConnectionError("Timeout Error: read timed out"),
    QbitConnectionError("No readable answer to the login."),
]
_REFUSED = [
    qbittorrentapi.Unauthorized401Error(),
    qbittorrentapi.Forbidden403Error(),
    QbitAuthenticationError("Authentication to qBittorrent failed."),
]


def _named(error: Exception) -> str:
    return type(error).__name__


def _failing(where: str, error: Exception) -> FakeQbitClient:
    client = FakeQbitClient(
        torrents=[
            _torrent(path[1:], path, "", state="error") for path in _PATHS[1:]
        ],
        api_version="2.15.2",
    )
    client.free_space_at = dict.fromkeys(_PATHS, 7)
    for name in _WHERE[where]:
        if name == "default":
            client.default_save_path = error
        else:
            client.free_space_at[name] = error
    return client


def _status(configure_qbit_backend, client: FakeQbitClient) -> tuple:
    configure_qbit_backend(client=client)
    result = CliRunner().invoke(app, ["status", "--format", "json"])
    payload = json.loads(result.stdout)
    del payload["generated_at"]
    disks = {d["save_path"]: d["free_bytes"] for d in payload.pop("disks")}
    return result.exit_code, payload, disks


def _asked_paths(client: FakeQbitClient) -> list[str]:
    return [
        kwargs["path"]
        for name, _, kwargs in client.calls
        if name == "app_get_free_space_at_path"
    ]


@pytest.mark.parametrize("where", _WHERE)
@pytest.mark.parametrize("error", _ANSWERED, ids=_named)
def test_an_error_answer_costs_only_its_own_disk_line(
    configure_qbit_backend, where: str, error: Exception
) -> None:
    healthy = FakeQbitClient(
        torrents=_failing(where, error).torrents, api_version="2.15.2"
    )
    healthy.free_space_at = dict.fromkeys(_PATHS, 7)
    code, payload, _ = _status(configure_qbit_backend, healthy)

    client = _failing(where, error)
    failed_code, failed_payload, disks = _status(configure_qbit_backend, client)

    assert (failed_code, failed_payload) == (code, payload)
    assert (code, payload["transfers"]["total"]) == (2, 3)
    default = "default" in _WHERE[where]
    listed = _PATHS[1:] if default else _PATHS
    assert disks == {
        path: None if path in _WHERE[where] else 7 for path in listed
    }
    assert _asked_paths(client) == listed


@pytest.mark.parametrize("where", _WHERE)
@pytest.mark.parametrize(
    "error", _UNANSWERED, ids=["connection", "timeout", "login"]
)
def test_no_answer_ends_the_reads_and_keeps_the_report(
    configure_qbit_backend, where: str, error: Exception
) -> None:
    client = _failing(where, error)

    code, payload, disks = _status(configure_qbit_backend, client)

    assert (code, payload["transfers"]["total"]) == (2, 3)
    assert payload["connection"]["connected"] is True
    asked = {"default": [], "first": _PATHS[:2], "last": _PATHS, "all": []}
    assert _asked_paths(client) == asked[where]
    read = asked[where][:-1]
    listed = _PATHS[1:] if where in ("default", "all") else _PATHS
    assert disks == {path: 7 if path in read else None for path in listed}


@pytest.mark.parametrize("where", _WHERE)
@pytest.mark.parametrize("error", _REFUSED, ids=_named)
def test_a_refused_credential_is_never_swallowed(
    configure_qbit_backend, where: str, error: Exception
) -> None:
    client = _failing(where, error)

    code, payload, disks = _status(configure_qbit_backend, client)

    assert (code, disks) == (3, {})
    assert [a["code"] for a in payload["alerts"]] == ["authentication_failed"]


@pytest.mark.parametrize("where", ["default", "first"])
def test_a_defect_while_reading_free_space_is_raised(where: str) -> None:
    client = _failing(where, TypeError("a defect"))

    with pytest.raises(TypeError):
        read_free_space(
            client,
            client.torrents,
            api_version="2.15.2",
            default_path_free=None,
        )


@pytest.mark.parametrize("error", [*_ANSWERED, *_UNANSWERED], ids=_named)
def test_an_older_web_api_goes_on_without_its_default_path(
    error: Exception,
) -> None:
    client = FakeQbitClient()
    client.default_save_path = error

    free = _free(client, "2.11.0")

    assert free == [("/archive", None), ("/data", None), ("/ssd", None)]


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        ("C:\\", "C:\\"),
        ("D:/", "D:/"),
        ("D:\\\\", "D:\\"),
        ("d:", "d:"),
        ("D:\\media\\", "D:\\media"),
        ("/data/", "/data"),
        ("/", "/"),
        ("/:/", "/:"),
    ],
)
def test_a_drive_root_keeps_its_separator(reported: str, expected: str) -> None:
    client = FakeQbitClient()
    client.default_save_path = reported
    client.free_space_at = {expected: 7}

    disks = read_free_space(
        client,
        [_torrent("one", reported, "")],
        api_version="2.15.2",
        default_path_free=None,
    )

    assert [(disk.path, disk.free_bytes) for disk in disks] == [(expected, 7)]
    assert _asked_paths(client) == [expected]
    assert build_space_usage([_torrent("one", reported, "")]).disks[0].path == (
        expected
    )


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
            {"save_path": "/data", "free_bytes": 2048, "over_limit": False},
            {
                "save_path": "/mnt/tv_[shows]",
                "free_bytes": None,
                "over_limit": False,
            },
        ]
    elif arguments:
        rows = list(csv.reader(io.StringIO(output)))
        assert ["disks", "/data", "2048"] in rows
        assert ["disks", "/mnt/tv_[shows]", ""] in rows
    else:
        lines = [line.split() for line in output.splitlines()]
        assert ["/data", "2.0", "KiB", "free"] in lines
        assert ["/mnt/tv_[shows]", "unavailable"] in lines


def test_status_shows_its_alerts_above_the_disks(
    configure_qbit_backend,
) -> None:
    """A long disk list must not push them off a watched screen."""
    library = [_torrent("a", "/data", "", state="error")]
    configure_qbit_backend(client=FakeQbitClient(torrents=library))

    output = CliRunner().invoke(app, ["status"]).stdout

    lines = [line.strip() for line in output.splitlines()]
    assert lines.index("Alerts") < lines.index("Disks")

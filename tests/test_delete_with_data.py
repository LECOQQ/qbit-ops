"""A delete with data keeps the files that may be used outside the selection."""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from qbittorrentapi import (
    APIConnectionError,
    APIError,
    Forbidden403Error,
    HTTP5XXError,
    HTTP500Error,
    HTTPError,
    NotFound404Error,
)
from typer.testing import CliRunner

from qbit_core.features import shared_files
from qbit_core.features.shared_files import SharedReason
from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
    PartialDeleteError,
    apply_bulk_torrent_action,
    plan_bulk_torrent_action,
)
from qbit_core.shared.selection import TorrentFilter
from qbit_ops.cli.app import app
from tests.support import (
    FakeQbitClient,
    make_torrent,
    production_python_files,
)

SRC = Path(__file__).resolve().parent.parent / "src"
A, B, C = "a" * 40, "b" * 40, "c" * 40


def _client(torrents: list[dict]) -> FakeQbitClient:
    return FakeQbitClient(torrents=torrents)


def _torrent(torrent_hash: str, path: str | None, **extra: Any) -> dict:
    values: dict[str, Any] = {
        "hash": torrent_hash,
        "name": f"torrent-{torrent_hash[0]}",
        "save_path": "/data",
        "content_path": path,
        "completed": 1000,
        "category": "",
    }
    values.update(extra)
    return make_torrent(**values)


def _plan(
    client: FakeQbitClient, *hashes: str, override: bool = False
) -> BulkTorrentActionPlan:
    """Plan a delete with data of `hashes`, selected by category."""
    for torrent in client.torrents:
        if torrent["hash"] in hashes:
            torrent["category"] = "go"
    return plan_bulk_torrent_action(
        client,
        "delete",
        filters=_category("go"),
        delete_files=True,
        delete_shared_files=override,
    )


def _category(name: str) -> TorrentFilter:
    return TorrentFilter(categories=(name,))


def _removed(client: FakeQbitClient) -> dict[str, bool]:
    """Hash -> whether its data was deleted."""
    return {
        torrent_hash: delete_files
        for hashes, delete_files in client.deleted_hashes
        for torrent_hash in hashes
    }


def _run(torrents: list[dict], *selected: str) -> dict[str, bool]:
    client = _client(torrents)
    apply_bulk_torrent_action(client, _plan(client, *selected))
    return _removed(client)


@pytest.mark.parametrize(
    ("selected_path", "other_path"),
    [
        pytest.param("/data/film", "/data/film", id="same"),
        pytest.param("/data/film", "/data/film/", id="trailing-slash"),
        pytest.param("/data//film", "/data/./film", id="redundant-parts"),
        pytest.param("/data/x/../film", "/data/film", id="dot-dot"),
        pytest.param(r"D:\Data\Film", "d:/data/film", id="windows"),
        pytest.param("/data/Film", "/data/film", id="case"),
        pytest.param("/data/caf\u00e9", "/data/cafe\u0301", id="unicode-form"),
        pytest.param("/data/f.mkv.!qB", "/data/f.mkv", id="incomplete"),
        pytest.param("/data/show", "/data/show/e1.mkv", id="other-inside"),
        pytest.param("/data/show/e1.mkv", "/data/show", id="selected-inside"),
        pytest.param("/data/\u0390", "/data/\u03aa\u0301", id="case-and-form"),
        pytest.param(r"\\?\C:\d\f", r"C:\d\f", id="long-path-prefix"),
        pytest.param(r"\\?\UNC\srv\x\f", r"\\srv\x\f", id="long-path-share"),
        pytest.param(r"C:\d\f.", r"C:\d\f", id="trailing-dot"),
        pytest.param(r"C:\d \f", r"C:\d\f", id="trailing-space"),
        pytest.param("/data/R", r"/data/R/..\..\z", id="backslash-parent"),
        pytest.param("/data/R", r"/data/q/x\..", id="backslash-parent-end"),
        pytest.param(r"/data/q/..\x", "/data/R", id="backslash-parent-own"),
    ],
)
def test_files_an_outside_torrent_may_use_are_kept(
    selected_path: str, other_path: str
) -> None:
    removed = _run([_torrent(A, selected_path), _torrent(B, other_path)], A)

    assert removed == {A: False}


@pytest.mark.parametrize(
    ("selected_path", "other_path"),
    [
        pytest.param("/data/film", "/data/film2", id="name-prefix"),
        pytest.param("/data/a/film", "/data/b/film", id="other-folder"),
    ],
)
def test_unrelated_files_are_deleted(
    selected_path: str, other_path: str
) -> None:
    removed = _run([_torrent(A, selected_path), _torrent(B, other_path)], A)

    assert removed == {A: True}


def test_files_go_when_every_torrent_sharing_them_is_selected() -> None:
    removed = _run([_torrent(A, "/data/film"), _torrent(B, "/data/film")], A, B)

    assert removed == {A: True, B: True}


@pytest.mark.parametrize(
    "unknown",
    [
        pytest.param({"content_path": None}, id="null"),
        pytest.param({"content_path": ""}, id="empty"),
        pytest.param({"content_path": 7}, id="not-text"),
        pytest.param({"state": "moving"}, id="moving"),
        pytest.param({"state": None}, id="no-state"),
        pytest.param({"state": ""}, id="empty-state"),
        pytest.param({"state": 7}, id="state-not-text"),
    ],
)
@pytest.mark.parametrize("side", ["selected", "outside"])
def test_an_unknown_path_on_either_side_keeps_the_files(
    side: str, unknown: dict
) -> None:
    client = _client([_torrent(A, "/data/film"), _torrent(B, "/data/other")])
    client.torrents[0 if side == "selected" else 1].update(unknown)

    plan = apply_bulk_torrent_action(client, _plan(client, A))

    assert _removed(client) == {A: False}
    assert plan.files is not None
    (kept,) = plan.files.shared
    if side == "selected":
        assert (kept.reason, kept.used_by) == (
            SharedReason.OWN_PATH_UNKNOWN,
            (),
        )
    else:
        assert kept.reason is SharedReason.UNPROVEN
        assert [ref.hash for ref in kept.used_by] == [B]


@pytest.mark.parametrize(
    "others",
    [
        pytest.param(
            [("", "/data/film"), ("", "/data/zzz")], id="two-without-hash"
        ),
        pytest.param([("", "/data/zzz")], id="one-without-hash"),
        pytest.param([(B, "/data/film"), (B, "/data/zzz")], id="listed-twice"),
        pytest.param([(A, "/data/zzz")], id="selected-hash-twice"),
    ],
)
def test_a_listing_without_distinct_hashes_keeps_the_files(
    others: list[tuple[str, str]],
) -> None:
    client = _client(
        [_torrent(A, "/data/film")]
        + [
            _torrent(torrent_hash or C, path, hash=torrent_hash)
            for torrent_hash, path in others
        ]
    )

    plan = apply_bulk_torrent_action(client, _plan(client, A))

    assert _removed(client) == {A: False}
    assert plan.files is not None
    assert [kept.reason for kept in plan.files.shared] == [
        SharedReason.UNPROVEN
    ]
    assert _estimate(client)[A] is None


def test_the_override_cannot_count_a_listing_without_distinct_hashes() -> None:
    torrents = [_torrent(A, "/data/film"), _torrent(C, "/data/b", hash="")]

    assert _freed(torrents, A, override=True)[1] is None


def test_the_override_deletes_the_shared_files_and_still_names_them() -> None:
    client = _client([_torrent(A, "/data/film"), _torrent(B, "/data/film")])

    plan = _plan(client, A, override=True)
    applied = apply_bulk_torrent_action(client, plan)

    assert _removed(client) == {A: True}
    assert applied.files is not None
    assert [ref.hash for ref in applied.files.shared[0].used_by] == [B]


def test_the_override_reads_again_and_names_a_new_sharer() -> None:
    client = _client([_torrent(A, "/data/film")])
    plan = _plan(client, A, override=True)
    assert plan.files is not None and plan.files.shared == ()

    client.torrents.append(_torrent(B, "/data/film"))
    applied = apply_bulk_torrent_action(client, plan)

    assert _removed(client) == {A: True}
    assert applied.files is not None
    assert [ref.hash for ref in applied.files.shared[0].used_by] == [B]


def test_a_torrent_added_after_the_preview_keeps_the_files() -> None:
    client = _client([_torrent(A, "/data/film")])
    plan = _plan(client, A)
    assert plan.files is not None and plan.files.shared == ()

    client.torrents.append(_torrent(B, "/data/film"))
    applied = apply_bulk_torrent_action(client, plan)

    assert _removed(client) == {A: False}
    assert applied.files is not None
    assert [ref.hash for ref in applied.files.shared[0].used_by] == [B]
    assert applied.files.freed_bytes == 0


def test_what_the_preview_kept_stays_kept() -> None:
    client = _client([_torrent(A, "/data/film"), _torrent(B, "/data/film")])
    plan = _plan(client, A)

    del client.torrents[1]
    apply_bulk_torrent_action(client, plan)

    assert _removed(client) == {A: False}


def test_a_plan_built_by_hand_is_judged_too() -> None:
    client = _client([_torrent(A, "/data/film"), _torrent(B, "/data/film")])
    plan = BulkTorrentActionPlan(
        action="delete",
        torrent_hash=A,
        select_all=False,
        filters=_category(""),
        scanned=2,
        matched=1,
        changes=plan_bulk_torrent_action(
            client, "delete", torrent_hash=A
        ).changes,
        skipped=(),
        delete_files=True,
    )

    apply_bulk_torrent_action(client, plan)

    assert _removed(client) == {A: False}


def test_a_library_that_cannot_be_read_again_deletes_nothing() -> None:
    class Unreadable(FakeQbitClient):
        def torrents_info(self, *args: Any, **kwargs: Any) -> Any:
            if self.torrents_info_calls:
                raise ConnectionError("gone")
            return super().torrents_info(*args, **kwargs)

    client = Unreadable(torrents=[_torrent(A, "/data/film")])
    plan = _plan(client, A)

    with pytest.raises(RuntimeError):
        apply_bulk_torrent_action(client, plan)

    assert client.deleted_hashes == []


def test_entries_that_keep_their_files_are_removed_first() -> None:
    client = _client(
        [
            _torrent(A, "/data/film"),
            _torrent(B, "/data/film"),
            _torrent(C, "/data/other"),
        ]
    )

    apply_bulk_torrent_action(client, _plan(client, A, C))

    assert client.deleted_hashes == [([A], False), ([C], True)]


def test_a_kept_torrent_keeps_its_files_from_its_selected_neighbour() -> None:
    torrents = [
        _torrent(A, "/data/R"),
        _torrent(C, "/data/R/e2"),
        _torrent(B, "/data/R/e1"),
    ]

    assert _run(torrents, A, C) == {A: False, C: False}


def test_kept_files_spread_along_a_chain_of_selected_torrents() -> None:
    d = "d" * 40
    client = _client([_loose(A), _loose(C), _loose(d), _loose(B)])
    client.files_by_hash.update(
        {A: ["1", "2"], C: ["2", "3"], d: ["3"], B: ["1"]}
    )

    plan = apply_bulk_torrent_action(client, _plan(client, A, C, d))

    assert _removed(client) == {A: False, C: False, d: False}
    assert plan.files is not None
    assert plan.files.freed_bytes == 0


def test_a_selected_torrent_without_a_path_keeps_only_its_own() -> None:
    torrents = [
        _torrent(A, None),
        _torrent(C, "/data/other"),
        _torrent(B, "/data/zzz"),
    ]

    assert _run(torrents, A, C) == {A: False, C: True}


def test_a_selected_torrent_being_moved_still_protects_its_path() -> None:
    torrents = [
        _torrent(A, "/data/film", state="moving"),
        _torrent(C, "/data/film"),
        _torrent(B, "/data/other"),
    ]

    assert _run(torrents, A, C) == {A: False, C: False}


def test_what_the_preview_kept_protects_its_files_at_apply() -> None:
    client = _client(
        [
            _torrent(A, "/data/film"),
            _torrent(C, "/data/c"),
            _torrent(B, "/data/film"),
        ]
    )
    plan = _plan(client, A, C)

    del client.torrents[2]
    client.torrents[1]["content_path"] = "/data/film/c.mkv"
    apply_bulk_torrent_action(client, plan)

    assert _removed(client) == {A: False, C: False}


def test_the_override_names_only_what_outside_torrents_use() -> None:
    torrents = [
        _torrent(A, "/data/R"),
        _torrent(C, "/data/R/e2"),
        _torrent(B, "/data/R/e1"),
    ]

    report = _plan(_client(torrents), A, C, override=True).files

    assert report is not None
    assert [entry.hash for entry in report.shared] == [A]


class _FailingCall(FakeQbitClient):
    """The nth `torrents_delete` fails, timed out by default."""

    failing = 2
    failure: Exception = ConnectionError("Read timed out")

    def torrents_delete(self, *args: Any, **kwargs: Any) -> None:
        if len(self.deleted_hashes) == self.failing - 1:
            raise self.failure
        super().torrents_delete(*args, **kwargs)


@pytest.mark.parametrize(
    ("failure", "unconfirmed", "refused"),
    [
        (ConnectionError("Read timed out"), [C], []),
        (Forbidden403Error("no"), [], [C]),
    ],
)
def test_a_failed_second_call_says_what_left_and_what_did_not(
    failure: Exception, unconfirmed: list[str], refused: list[str]
) -> None:
    client = _FailingCall(
        torrents=[
            _torrent(A, "/data/film"),
            _torrent(B, "/data/film"),
            _torrent(C, "/data/other"),
        ]
    )
    client.failure = failure
    plan = _plan(client, A, C)

    with pytest.raises(PartialDeleteError) as raised:
        apply_bulk_torrent_action(client, plan)

    error = raised.value
    assert [change.hash for change in error.removed] == [A]
    assert [change.hash for change in error.unconfirmed] == unconfirmed
    assert [change.hash for change in error.refused] == refused
    assert error.plan.files is not None
    assert [entry.hash for entry in error.plan.files.shared] == [A]
    assert error.plan.files.freed_bytes is None
    assert error.plan.files.freed_is_minimum is False


@pytest.mark.parametrize("selected", [(A,), (C,)])
def test_a_failed_first_call_is_a_plain_failure(
    selected: tuple[str, ...],
) -> None:
    client = _FailingCall(
        torrents=[
            _torrent(A, "/data/film"),
            _torrent(B, "/data/film"),
            _torrent(C, "/data/other"),
        ]
    )
    client.failing = 1

    with pytest.raises(RuntimeError) as raised:
        apply_bulk_torrent_action(client, _plan(client, *selected))

    assert not isinstance(raised.value, PartialDeleteError)
    assert "timed out. The change may still have been made" in str(raised.value)


def test_without_data_no_file_is_judged() -> None:
    client = _client([_torrent(A, "/data/film"), _torrent(B, "/data/film")])

    plan = plan_bulk_torrent_action(client, "delete", torrent_hash=A)
    apply_bulk_torrent_action(client, plan)

    assert plan.files is None
    assert client.torrents_info_calls == 1
    assert client.deleted_hashes == [([A], False)]


# A torrent with no root folder reports its download folder as its content
# path, so only its file list says which files are its own.


def _loose(torrent_hash: str, folder: str = "/data") -> dict:
    return _torrent(torrent_hash, folder, save_path=folder)


def test_a_loose_torrent_does_not_claim_the_whole_folder() -> None:
    client = _client([_torrent(A, "/data/film"), _loose(B)])
    client.files_by_hash[B] = ["one.nfo", "two.nfo"]

    apply_bulk_torrent_action(client, _plan(client, A))

    assert _removed(client) == {A: True}
    assert [c for c in client.calls if c[0] == "torrents_files"] != []


@pytest.mark.parametrize("selected", ["loose", "folder"])
def test_a_loose_torrent_sharing_a_file_keeps_it(selected: str) -> None:
    client = _client([_loose(B), _torrent(A, "/data/film.mkv")])
    client.files_by_hash[B] = ["film.mkv"]
    chosen = B if selected == "loose" else A

    apply_bulk_torrent_action(client, _plan(client, chosen))

    assert _removed(client) == {chosen: False}


def test_two_loose_torrents_in_one_folder_are_told_apart() -> None:
    client = _client([_loose(A), _loose(B)])
    client.files_by_hash.update({A: ["a.mkv"], B: ["b.mkv"]})

    apply_bulk_torrent_action(client, _plan(client, A))

    assert _removed(client) == {A: True}


@pytest.mark.parametrize(
    "listing",
    [
        pytest.param([], id="empty"),
        pytest.param([{"name": None}], id="nameless"),
        pytest.param(ConnectionError("gone"), id="error"),
        pytest.param(None, id="not-a-list"),
    ],
)
@pytest.mark.parametrize("side", [A, B])
def test_an_unreadable_file_list_keeps_the_files(
    side: str, listing: Any
) -> None:
    class Unreadable(FakeQbitClient):
        def torrents_files(self, torrent_hash: str) -> Any:
            if torrent_hash != side:
                return [{"name": "film.mkv"}]
            if isinstance(listing, Exception):
                raise listing
            return listing

    client = Unreadable(
        torrents=[
            _loose(A) if side == A else _torrent(A, "/data/film"),
            _loose(B) if side == B else _torrent(B, "/data/other"),
        ]
    )

    apply_bulk_torrent_action(client, _plan(client, A))

    assert _removed(client) == {A: False}


@pytest.mark.parametrize(
    ("folder", "content", "listing"),
    [
        pytest.param(
            {"download_path": "/data/incomplete"},
            "/data/incomplete",
            ["incomplete/x/a.mkv", "incomplete/readme"],
            id="download-folder",
        ),
        pytest.param(
            {"save_path": "/data/Film"},
            "/data/Film",
            ["Film/a.mkv", "film/b"],
            id="save-folder",
        ),
        pytest.param(
            {"download_path": "/data/incomplete"},
            "/data/incomplete",
            ["incomplete\\x\\a.mkv"],
            id="backslashes",
        ),
    ],
)
@pytest.mark.parametrize("side", ["selected", "outside"])
def test_a_root_folder_named_like_the_download_folder_keeps_the_files(
    side: str, folder: dict, content: str, listing: list[str]
) -> None:
    inside = f"{content}/{listing[0].replace(chr(92), '/').split('/')[1]}"
    named = _torrent(A if side == "selected" else B, content, **folder)
    other = _torrent(B if side == "selected" else A, inside)
    client = _client([named, other])
    client.files_by_hash[named["hash"]] = listing

    apply_bulk_torrent_action(client, _plan(client, A))

    assert _removed(client) == {A: False}


_LEAVING_NAMES = [
    pytest.param("../tv/e.mkv", "/tv/e.mkv", id="parent"),
    pytest.param("x/../../tv/e.mkv", "/tv/e.mkv", id="parent-inside"),
    pytest.param("..\\tv\\e.mkv", "/tv/e.mkv", id="backslash-parent"),
    pytest.param("/tv/e.mkv", "/tv/e.mkv", id="absolute"),
    pytest.param("\\tv\\e.mkv", "/tv/e.mkv", id="backslash-absolute"),
    pytest.param("C:\\tv\\e.mkv", "C:/tv/e.mkv", id="drive"),
]


@pytest.mark.parametrize(("name", "target"), _LEAVING_NAMES)
@pytest.mark.parametrize(
    ("side", "neighbour"),
    [
        ("selected", "selected"),
        ("selected", "outside"),
        ("outside", "selected"),
    ],
)
def test_a_listed_name_leaving_its_folder_keeps_the_files(
    side: str, neighbour: str, name: str, target: str
) -> None:
    """The neighbour in the folder is why the list is read at all: an
    outside torrent's list is read only for a selected one."""
    loose = _loose(A if side == "selected" else B)
    at_target = _torrent(B if side == "selected" else A, target)
    client = _client([loose, at_target, _torrent(C, "/data/film")])
    client.files_by_hash[loose["hash"]] = ["a", name]
    chosen = (A, C) if neighbour == "selected" else (A,)

    apply_bulk_torrent_action(client, _plan(client, *chosen))

    assert _removed(client)[A] is False


def test_a_drive_less_name_leads_to_the_drive_of_its_folder() -> None:
    client = _client(
        [
            _torrent(A, r"D:\tv\e.mkv"),
            _loose(B, r"D:\data"),
            _torrent(C, r"D:\data\film"),
        ]
    )
    client.files_by_hash[B] = [r"\tv\e.mkv"]

    apply_bulk_torrent_action(client, _plan(client, A, C))

    assert _removed(client)[A] is False


@pytest.mark.parametrize(
    "listing",
    [
        pytest.param(["../tv/e.mkv"], id="alone"),
        pytest.param(["", "../tv/e.mkv"], id="after-a-nameless-file"),
    ],
)
@pytest.mark.parametrize("override", [False, True])
def test_a_selected_list_leaving_its_folder_is_unproven_without_a_sharer(
    listing: list[str], override: bool
) -> None:
    client = _client([_loose(A), _torrent(C, "/data/film")])
    client.files_by_hash[A] = listing

    report = _plan(client, A, C, override=override).files

    assert report is not None
    kept = {entry.hash: entry for entry in report.shared}
    if override:
        assert list(kept) == [A]
    assert kept[A].reason is SharedReason.UNPROVEN
    assert kept[A].used_by == ()


def test_a_leaving_list_keeps_the_files_without_a_neighbour_in_the_folder() -> (
    None
):
    """The list is read because the folder sits inside another download
    folder, whose torrent lists nothing near it."""
    client = _client([_loose(A, "/data/sub"), _loose(B)])
    client.files_by_hash.update({A: ["a", "../e.mkv"], B: ["other"]})

    apply_bulk_torrent_action(client, _plan(client, A))

    assert _removed(client) == {A: False}


@pytest.mark.parametrize(("name", "target"), _LEAVING_NAMES)
def test_a_listed_name_leaving_its_folder_is_never_estimated(
    name: str, target: str
) -> None:
    client = _client([_loose(A), _torrent(C, "/data/film")])
    client.files_by_hash[A] = ["a", name]

    estimate = shared_files.estimate_freed_bytes(client)

    assert estimate.freed[A] is None
    assert estimate.unknown_because[A] == "file_list"


def test_a_leaving_list_is_never_estimated_without_a_neighbour_below_it() -> (
    None
):
    client = _client([_loose(A, "/data/sub"), _loose(B)])
    client.files_by_hash.update({A: ["a", "../e.mkv"], B: ["other"]})

    estimate = shared_files.estimate_freed_bytes(client)

    assert estimate.freed[A] is None


def test_a_leaving_name_is_joined_to_every_level_of_its_folder() -> None:
    client = _client(
        [
            _torrent(A, "/media/tv/e.mkv"),
            _loose(B, "/media/dl"),
            _torrent(C, "/media/dl/film"),
        ]
    )
    client.files_by_hash[B] = ["a", "../tv/e.mkv"]

    apply_bulk_torrent_action(client, _plan(client, A, C))

    assert _removed(client)[A] is False


D, E = "d" * 40, "e" * 40


def _judge(client: FakeQbitClient, *selected: str) -> shared_files.SharedFiles:
    """What `selected`, judged in that order, says about torrent C."""
    report = shared_files.judge_delete_files(
        client, client.torrents_info(), selected
    )
    (kept,) = [entry for entry in report.shared if entry.hash == C]
    return kept


@pytest.mark.parametrize("order", [(A, C, D), (D, C, A)])
def test_every_kept_torrent_using_a_file_is_counted(
    order: tuple[str, ...],
) -> None:
    client = _client([_loose(value) for value in (A, B, C, D, E)])
    client.files_by_hash.update(
        {A: ["1", "2"], C: ["2"], D: ["4", "2"], B: ["1"], E: ["4"]}
    )

    kept = _judge(client, *order)

    assert kept.reason is SharedReason.SHARED
    assert [ref.hash for ref in kept.used_by] == [A, D]
    assert kept.used_by_unnamed == 0


@pytest.mark.parametrize("order", [(A, C, D), (D, C, A)])
def test_the_reason_of_a_spread_keep_does_not_depend_on_the_order(
    order: tuple[str, ...],
) -> None:
    client = _client(
        [
            _torrent(D, "/data/e2", state="moving"),
            _loose(A),
            _torrent(C, "/data/e2"),
            _loose(B),
        ]
    )
    client.files_by_hash.update({A: ["e1", "e2"], B: ["e1"]})

    kept = _judge(client, *order)

    assert kept.reason is SharedReason.SHARED
    assert [ref.hash for ref in kept.used_by] == [A]


def test_a_keep_spread_from_a_torrent_without_a_path_is_unproven() -> None:
    torrents = [
        _torrent(A, "/data/R", state="moving"),
        _torrent(C, "/data/R/e2"),
        _torrent(B, "/data/other"),
    ]

    report = _plan(_client(torrents), A, C).files

    assert report is not None
    (kept,) = [entry for entry in report.shared if entry.hash == C]
    assert kept.reason is SharedReason.UNPROVEN
    assert [ref.hash for ref in kept.used_by] == [A]


def test_a_sharer_stays_named_when_the_list_leaves_its_folder() -> None:
    client = _client([_loose(A), _torrent(C, "/data/film")])
    client.files_by_hash[A] = ["../tv/e.mkv"]

    report = _plan(client, A).files

    assert report is not None
    (kept,) = report.shared
    assert [ref.hash for ref in kept.used_by] == [C]


def test_an_unread_torrent_reached_by_a_keep_is_not_proven_shared() -> None:
    client = _client([_loose(C, "/data/R"), _loose(A), _torrent(B, "/data/y")])
    client.files_by_hash.update({A: ["R/x", "y"], C: []})

    assert _judge(client, A, C).reason is SharedReason.UNPROVEN


def test_a_keep_spread_from_an_unread_list_is_unproven() -> None:
    client = _client(
        [_loose(A), _torrent(C, "/data/e2"), _torrent(B, "/data/film")]
    )
    client.files_by_hash[A] = []

    assert _judge(client, A, C).reason is SharedReason.UNPROVEN


def test_a_crowded_folder_counts_every_kept_torrent_once() -> None:
    crowd = [f"{index:040x}" for index in range(30)]
    client = _client(
        [_torrent(torrent_hash, "/data/film") for torrent_hash in crowd]
        + [_loose(A), _loose(B)]
    )
    client.files_by_hash.update({A: ["film/e1", "k"], B: ["k"]})

    report = _plan(client, A, *crowd).files

    assert report is not None
    assert {
        (len(entry.used_by) + entry.used_by_unnamed, len(entry.used_by) <= 20)
        for entry in report.shared
        if entry.hash != A
    } == {(30, True)}


def test_a_plan_keeping_the_data_carries_no_override() -> None:
    client = _client([_torrent(A, "/data/film")])

    plan = plan_bulk_torrent_action(
        client,
        "delete",
        torrent_hash=A,
        delete_files=False,
        delete_shared_files=True,
    )

    assert plan.delete_shared_files is False


def test_the_override_is_passed_to_the_read_before_deleting() -> None:
    client = _client([_torrent(A, "/data/film"), _torrent(B, "/data/film")])
    plan = _plan(client, A, override=True)

    applied = apply_bulk_torrent_action(client, plan)

    assert applied.files is not None
    assert applied.files.freed_bytes == 1000


@pytest.mark.parametrize("side", [A, B])
def test_an_empty_list_of_a_torrent_saved_at_the_root_keeps_the_files(
    side: str,
) -> None:
    other = B if side == A else A
    client = _client([_loose(side, "/"), _torrent(other, "/film")])

    apply_bulk_torrent_action(client, _plan(client, A))

    assert _removed(client) == {A: False}


def test_an_indistinct_listing_does_not_blame_the_read_limit() -> None:
    hashes = [f"{index:040x}" for index in range(60)]
    client = _client([_loose(torrent_hash) for torrent_hash in hashes])
    client.torrents.append(_loose(hashes[-1]))

    report = _plan(client, hashes[0]).files

    assert report is not None
    assert report.shared != ()
    assert report.read_limit_reached is False


def test_a_sharer_in_a_large_and_a_small_set_counts_once() -> None:
    sharers = [f"{index:040x}" for index in range(25)]
    client = _client([_loose(A), *(_loose(value) for value in sharers)])
    client.files_by_hash.update(
        {
            value: ["x/a", "y/b"] if index < 2 else ["x/a"]
            for index, value in enumerate(sharers)
        }
    )
    client.files_by_hash[A] = ["x/a", "y/b"]

    report = _plan(client, A).files

    assert report is not None
    (kept,) = report.shared
    assert len(kept.used_by) + kept.used_by_unnamed == 25


def test_a_loose_torrent_downloading_elsewhere_is_read_too() -> None:
    """While incomplete its files sit under `download_path`."""
    loose = _torrent(B, "/temp", download_path="/temp")
    client = _client([_torrent(A, "/temp/film"), loose])
    client.files_by_hash[B] = ["one.nfo"]

    apply_bulk_torrent_action(client, _plan(client, A))

    assert _removed(client) == {A: True}


def test_file_list_reads_are_bounded_and_the_rest_keeps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(shared_files, "MAX_FILE_LIST_READS", 1)
    client = _client([_loose(B), _loose(C), _torrent(A, "/data/x")])
    client.files_by_hash.update({B: ["b"], C: ["c"]})

    plan = _plan(client, A)

    assert [c[0] for c in client.calls].count("torrents_files") == 1
    assert plan.files is not None
    (kept,) = plan.files.shared
    assert [ref.hash for ref in kept.used_by] == [C]


def test_no_file_list_is_read_when_no_folder_holds_anything_else() -> None:
    client = _client([_torrent(A, "/data/film"), _loose(B, "/elsewhere")])

    _plan(client, A)

    assert "torrents_files" not in [c[0] for c in client.calls]


# The space freed: what is on disk of the files deleted, counted once.


def _freed(
    torrents: list[dict], *selected: str, override: bool = False
) -> tuple[int | None, int | None, bool]:
    """`(selected, freed, is_minimum)` of a preview."""
    report = _plan(_client(torrents), *selected, override=override).files
    assert report is not None
    return (
        report.selected_bytes,
        report.freed_bytes,
        report.freed_is_minimum,
    )


def test_kept_files_free_nothing() -> None:
    torrents = [
        _torrent(A, "/data/film", size=5000),
        _torrent(B, "/data/film", size=5000),
        _torrent(C, "/data/other", size=3000),
    ]

    assert _freed(torrents, A, C) == (8000, 1000, False)


def test_files_shared_by_selected_torrents_count_once() -> None:
    torrents = [
        _torrent(A, "/data/film", size=5000),
        _torrent(B, "/data/film", size=5000),
    ]

    assert _freed(torrents, A, B) == (10000, 1000, False)


def test_partly_overlapping_torrents_free_at_least_the_largest() -> None:
    torrents = [
        _torrent(A, "/data/show", completed=3000),
        _torrent(B, "/data/show/e1.mkv", completed=1000),
    ]

    assert _freed(torrents, A, B)[1:] == (3000, True)


@pytest.mark.parametrize(
    "unknown",
    [
        pytest.param({"completed": None}, id="absent"),
        pytest.param({"completed": -1}, id="negative"),
        pytest.param({"completed": "1000"}, id="not-a-number"),
        pytest.param({"state": "missingFiles"}, id="missing-files"),
        pytest.param({"state": "checkingUP", "completed": 0}, id="checking"),
        pytest.param({"state": "checkingDL"}, id="checking-partial"),
        pytest.param({"state": "checkingUP", "size": None}, id="checking-size"),
    ],
)
def test_an_unknown_size_on_disk_is_never_zero(unknown: dict) -> None:
    alone = _torrent(A, "/data/film", **unknown)
    other = _torrent(B, "/data/other")

    assert _freed([alone, other], A)[1:] == (None, False)
    assert _freed([alone, other], A, B)[1:] == (1000, True)


def test_a_deleted_torrent_without_a_path_is_left_out_of_the_total() -> None:
    torrents = [_torrent(A, None), _torrent(B, "/data/other")]

    assert _freed(torrents, A, override=True)[1] is None
    assert _freed(torrents, A, B, override=True)[1:] == (1000, True)


def test_an_unknown_selected_size_is_not_added_up() -> None:
    torrents = [_torrent(A, "/data/a", size=None), _torrent(B, "/data/b")]

    assert _freed(torrents, A, B)[0] is None


def _gap(
    torrents: list[dict], *selected: str, override: bool = False
) -> tuple[int | None, int | None, int | None]:
    """`(kept, not downloaded, counted once)` of a preview."""
    report = _plan(_client(torrents), *selected, override=override).files
    assert report is not None
    return (
        report.kept_bytes,
        report.not_downloaded_bytes,
        report.counted_once_bytes,
    )


def _with_every_gap() -> list[dict]:
    """A and B are one unfinished download, C seeds the files of D."""
    return [
        _torrent(A, "/data/film", size=1000, completed=600),
        _torrent(B, "/data/film", size=1000, completed=600),
        _torrent(C, "/data/other", size=3000, completed=3000),
        _torrent("d" * 40, "/data/other", size=3000, completed=3000),
    ]


def test_the_gap_between_selected_and_freed_is_accounted_for() -> None:
    torrents = _with_every_gap()

    assert _freed(torrents, A, B, C) == (5000, 600, False)
    assert _gap(torrents, A, B, C) == (3000, 800, 600)
    assert _gap(torrents, A, B, C, override=True) == (0, 800, 600)


@pytest.mark.parametrize(
    "unknown",
    [
        pytest.param({"completed": None}, id="nothing-counted"),
        pytest.param({"total_size": 5000}, id="at-least"),
    ],
)
def test_an_uncertain_total_is_explained_by_the_kept_files_alone(
    unknown: dict,
) -> None:
    torrents = [
        _torrent(A, "/data/film", size=1000, **unknown),
        _torrent(B, "/data/other", size=3000),
        _torrent(C, "/data/other", size=3000),
    ]

    assert _gap(torrents, A, B) == (3000, None, None)


def test_a_kept_torrent_of_unknown_size_leaves_the_gap_unknown() -> None:
    torrents = [
        _torrent(A, "/data/a", size=1000),
        _torrent(B, "/data/other", size=None),
        _torrent(C, "/data/other", size=3000),
    ]

    assert _gap(torrents, A, B) == (None, None, 0)


@pytest.mark.parametrize("output", ["table", "json"])
def test_the_preview_explains_what_is_not_freed(
    configure_qbit_backend, output: str
) -> None:
    torrents = _with_every_gap()
    for torrent in torrents[:3]:
        torrent["category"] = "go"
    configure_qbit_backend(client=_client(torrents))
    arguments = ["torrents", "delete", "--category", "go", "--with-data"]

    result = CliRunner().invoke(app, [*arguments, "--format", output])

    assert result.exit_code == 0, result.output
    if output == "json":
        payload = json.loads(result.stdout)
        assert (
            payload["kept_bytes"],
            payload["not_downloaded_bytes"],
            payload["counted_once_bytes"],
        ) == (3000, 800, 600)
    else:
        said = " ".join(result.stdout.split())
        figures = re.search(r"Not freed: (.+?)\. Frees ", said)
        assert figures is not None
        assert re.findall(r"[\d.]+ (?:KiB|B)\b", figures.group(1)) == [
            "2.9 KiB",
            "800 B",
            "600 B",
        ]


def test_each_torrent_alone_frees_its_files_or_nothing() -> None:
    client = _client(
        [
            _torrent(A, "/data/film"),
            _torrent(B, "/data/film"),
            _torrent(C, "/data/other", completed=250),
        ]
    )

    assert _estimate(client) == {A: 0, B: 0, C: 250}


def _estimate(client: FakeQbitClient) -> dict[str, int | None]:
    return shared_files.estimate_freed_bytes(client).freed


def test_one_torrent_without_a_path_leaves_the_others_unknown() -> None:
    client = _client([_torrent(A, "/data/film"), _torrent(B, None)])

    assert _estimate(client) == {A: None, B: None}


def test_a_lone_torrent_in_its_folder_needs_no_file_list() -> None:
    client = _client([_loose(A)])

    assert _estimate(client) == {A: 1000}
    assert "torrents_files" not in [c[0] for c in client.calls]


@pytest.mark.parametrize(
    ("torrents", "cause"),
    [
        pytest.param([_torrent(A, None)], "no_path", id="own-path"),
        pytest.param(
            [_torrent(A, "/data/film"), _torrent(B, None)],
            "no_path",
            id="another-without-path",
        ),
        pytest.param(
            [_torrent(A, "/data/film", completed=None)],
            "size_on_disk",
            id="size-on-disk",
        ),
        pytest.param(
            [_torrent(A, "/data/film"), _torrent(A, "/data/other")],
            "listing",
            id="repeated-hash",
        ),
        pytest.param(
            [_torrent(A, "/data/film"), _loose(B)],
            "file_list",
            id="unread-list",
        ),
    ],
)
def test_an_unknown_estimate_says_why(torrents: list[dict], cause: str) -> None:
    estimate = shared_files.estimate_freed_bytes(_client(torrents))

    assert estimate.freed[A] is None
    assert estimate.unknown_because[A] == cause


@pytest.mark.parametrize(
    ("total", "more"),
    [
        pytest.param({"total_size": 5000}, True, id="deselected-files"),
        pytest.param({"total_size": 1000}, False, id="every-file"),
        pytest.param({}, False, id="no-total"),
    ],
)
def test_deselected_files_may_free_more_than_counted(
    total: dict, more: bool
) -> None:
    torrents = [
        _torrent(A, "/data/film", size=1000, **total),
        _torrent(B, "/data/other"),
    ]

    estimate = shared_files.estimate_freed_bytes(_client(torrents))

    assert estimate.freed[A] == 1000
    assert (A in estimate.at_least) is more
    assert _freed(torrents, A)[2] is more


def test_an_estimate_tells_a_shared_torrent_from_one_with_nothing() -> None:
    client = _client(
        [
            _torrent(A, "/data/film"),
            _torrent(B, "/data/film"),
            _torrent(C, "/data/other", completed=0),
        ]
    )

    estimate = shared_files.estimate_freed_bytes(client)

    assert estimate.freed == {A: 0, B: 0, C: 0}
    assert estimate.shared == {A, B}


def _lent(
    client: FakeQbitClient, kept: dict[str, Any], now: float = 0.0
) -> shared_files.FreedEstimate:
    """The estimate a caller holding the listing asks for at `now`."""
    return shared_files.estimate_freed_bytes_lent(
        lambda: nullcontext(client),
        client.torrents,
        kept,
        now=now,
        keep_for=240.0,
    )


def _lists_asked(client: FakeQbitClient) -> int:
    return sum(call[0] == "torrents_files" for call in client.calls)


def test_a_lent_estimate_reads_each_file_list_once() -> None:
    client = _client([_loose(A), _torrent(C, "/data/film")])
    client.files_by_hash[A] = ["one.nfo"]
    kept: dict[str, Any] = {}

    def estimate() -> shared_files.FreedEstimate:
        return _lent(client, kept)

    def reads() -> int:
        return _lists_asked(client)

    first = estimate()

    assert first == estimate()
    assert reads() == 1
    assert not any(call[0] == "torrents_info" for call in client.calls)
    assert first == shared_files.estimate_freed_bytes(client)

    # Other files, or metadata just arrived: the list is read again.
    client.torrents[0]["total_size"] = 5000
    before = reads()
    estimate()
    assert reads() == before + 1


def test_a_lent_estimate_reads_again_the_lists_of_a_folder_moved() -> None:
    client = _client([_loose(A), _loose(B)])
    kept: dict[str, Any] = {}
    _lent(client, kept)

    for moved in client.torrents:
        moved["save_path"] = moved["content_path"] = "/elsewhere"
    _lent(client, kept)

    assert _lists_asked(client) == 4


def test_a_lent_estimate_raises_what_the_lending_raised() -> None:
    client = _client([_loose(A), _loose(B)])
    kept: dict[str, Any] = {}

    def unlent() -> Any:
        raise APIConnectionError("no client to lend")

    with pytest.raises(APIConnectionError):
        shared_files.estimate_freed_bytes_lent(
            unlent, client.torrents, kept, now=0.0, keep_for=240.0
        )
    assert kept == {}


def test_a_lent_estimate_does_not_ask_again_for_a_list_refused() -> None:
    client = _client([_loose(A), _torrent(C, "/data/film")])
    asked: list[str] = []

    def refused(torrent_hash: str) -> list[dict[str, Any]]:
        asked.append(torrent_hash)
        raise NotFound404Error

    client.torrents_files = refused
    kept: dict[str, Any] = {}
    for _ in range(2):
        estimate = _lent(client, kept)

    assert estimate.freed[A] is None
    assert asked == [A]


def _answered(kind: type[HTTPError], status: int) -> HTTPError:
    error = kind()
    error.http_status_code = status
    return error


@pytest.mark.parametrize(
    "failure",
    [
        APIConnectionError(),
        TimeoutError(),
        _answered(HTTP5XXError, 502),
        _answered(HTTP500Error, 500),
        APIError(),
        _answered(Forbidden403Error, 403),
    ],
    ids=["cut", "timeout", "gateway", "server", "unreadable", "refused"],
)
def test_a_list_which_fails_leaves_the_other_figures(
    failure: Exception,
) -> None:
    client = _client(
        [_loose(A), _loose(B), _torrent(C, "/other/film", save_path="/other")]
    )

    def failed(torrent_hash: str) -> list[dict[str, Any]]:
        raise failure

    client.torrents_files = failed

    assert _lent(client, {}).freed == {A: None, B: None, C: 1000}


def test_an_instance_which_answers_no_list_is_asked_one_a_listing() -> None:
    client = _client([_loose(A), _loose(B), _loose(C)])
    asked: list[str] = []

    def silent(torrent_hash: str) -> list[dict[str, Any]]:
        asked.append(torrent_hash)
        raise APIConnectionError

    client.torrents_files = silent
    kept: dict[str, Any] = {}

    for listing in range(1, 4):
        assert set(_lent(client, kept).freed.values()) == {None}
        assert len(asked) == listing
    _lent(client, kept)

    assert asked == [A, B, C]


def test_once_the_reads_stop_no_figure_outlives_the_time_it_is_kept() -> None:
    d = "d" * 40
    client = _client(
        [_loose(A, "/one"), _loose(B, "/one")]
        + [_loose(C, "/two"), _loose(d, "/two")]
    )
    client.files_by_hash.update(
        {one: [f"{one[0]}.nfo"] for one in (A, B, C, d)}
    )
    kept: dict[str, Any] = {}
    assert _lent(client, kept).freed == {A: 1000, B: 1000, C: 1000, d: 1000}

    def silent(torrent_hash: str) -> list[dict[str, Any]]:
        raise APIConnectionError

    client.torrents_files = silent

    # The list of A is the one asked again: it decides A and its neighbour.
    estimate = _lent(client, kept, 240.0)

    assert estimate.freed == {A: None, B: None, C: 1000, d: 1000}

    # Older than a list is kept, a figure is no longer given.
    assert _lent(client, kept, 240.5).freed == dict.fromkeys((A, B, C, d))


@pytest.mark.parametrize(
    "estimate",
    [shared_files.estimate_freed_bytes, lambda client: _lent(client, {})],
    ids=["listed", "lent"],
)
def test_past_the_read_limit_the_lowest_hashes_are_read(
    estimate: Callable[[FakeQbitClient], shared_files.FreedEstimate],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(shared_files, "MAX_FILE_LIST_READS", 2)
    client = _client(
        [_loose(C, "/two"), _loose(B), _loose(A), _loose("d" * 40, "/two")]
    )
    client.files_by_hash.update({A: ["a"], B: ["b"], C: ["c"]})

    freed = estimate(client).freed

    assert (freed[A], freed[B], freed[C]) == (1000, 1000, None)


def test_file_lists_read_together_are_not_all_asked_again_at_once() -> None:
    hashes = [f"{number:040x}" for number in range(50)]
    client = _client([_loose(one) for one in hashes])
    client.files_by_hash.update({one: [one] for one in hashes})
    kept: dict[str, Any] = {}

    def asked_at(now: float) -> int:
        before = _lists_asked(client)
        _lent(client, kept, now)
        return _lists_asked(client) - before

    assert asked_at(0) == 50
    assert asked_at(100) == 0
    # One refresh every 5 seconds, from half the age to the whole of it.
    asked = [asked_at(now) for now in range(120, 245, 5)]

    assert sum(asked) == 50
    assert max(asked) <= 3


def test_a_shared_torrent_frees_nothing_rather_than_at_least() -> None:
    torrents = [
        _torrent(A, "/data/film", size=1000, total_size=5000),
        _torrent(B, "/data/film"),
    ]

    estimate = shared_files.estimate_freed_bytes(_client(torrents))

    assert estimate.freed[A] == 0
    assert A not in estimate.at_least


@pytest.mark.parametrize("state", ["checkingUP", "checkingDL"])
def test_a_check_that_has_found_everything_gives_the_size(state: str) -> None:
    client = _client([_torrent(A, "/data/film", state=state, size=1000)])

    assert _estimate(client) == {A: 1000}


@pytest.mark.parametrize("torrents", [3, 60])
def test_the_report_says_when_the_read_limit_kept_files(
    torrents: int,
) -> None:
    client = _client([_loose(f"{index:040x}") for index in range(torrents)])
    client.files_by_hash.update(
        {torrent["hash"]: [torrent["hash"]] for torrent in client.torrents}
    )

    report = _plan(client, "0" * 40).files

    assert report is not None
    assert report.read_limit_reached is (torrents > 50)
    assert bool(report.shared) is (torrents > 50)


def test_a_long_list_of_sharers_is_bounded_and_counted() -> None:
    sharers = [_torrent(f"{index:040x}", "/data/film") for index in range(30)]

    report = _plan(_client([_torrent(A, "/data/film"), *sharers]), A).files

    assert report is not None
    (kept,) = report.shared
    assert len(kept.used_by) == shared_files.MAX_USED_BY == 20
    assert kept.used_by_unnamed == 10
    assert [ref.hash for ref in kept.used_by] == sorted(
        torrent["hash"] for torrent in sharers
    )[:20]


def test_sharers_reached_through_several_files_count_once() -> None:
    sharers = [_loose(f"{index:040x}") for index in range(25)]
    client = _client([_loose(A), *sharers])
    client.files_by_hash.update(
        {torrent["hash"]: ["x/a", "y/a"] for torrent in client.torrents}
    )

    report = _plan(client, A).files

    assert report is not None
    (kept,) = report.shared
    assert len(kept.used_by) + kept.used_by_unnamed == 25


def test_sharers_from_unread_lists_and_missing_paths_are_all_counted() -> None:
    unread = [_loose(f"{index:040x}") for index in range(25)]
    pathless = [_torrent(f"{index:040x}", None) for index in range(25, 50)]
    near = _torrent(C, "/data/x/y")
    client = _client([_loose(A), *unread, *pathless, near])
    client.files_by_hash[A] = ["own"]

    report = _plan(client, A).files

    assert report is not None
    (kept,) = report.shared
    assert kept.reason is SharedReason.UNPROVEN
    assert len(kept.used_by) + kept.used_by_unnamed == 50
    assert [ref.hash for ref in report.pathless] == [
        torrent["hash"] for torrent in pathless
    ]


@pytest.mark.parametrize(
    ("other", "named"),
    [
        pytest.param("/data/other", True, id="blocking"),
        pytest.param("/data/film", False, id="already-shared"),
    ],
)
def test_a_torrent_without_a_path_is_named_when_it_is_why(
    other: str, named: bool
) -> None:
    torrents = [
        _torrent(A, "/data/film"),
        _torrent(B, None),
        _torrent(C, other),
    ]

    report = _plan(_client(torrents), A).files

    assert report is not None
    assert [ref.hash for ref in report.pathless] == ([B] if named else [])


def test_a_selected_torrent_missing_at_apply_keeps_its_files() -> None:
    client = _client([_torrent(A, "/data/film")])
    plan = _plan(client, A)

    client.torrents.clear()
    applied = apply_bulk_torrent_action(client, plan)

    assert _removed(client) == {A: False}
    assert applied.files is not None
    assert applied.files.selected_bytes is None


@pytest.mark.parametrize(
    ("mine", "theirs"),
    [
        pytest.param(
            ("/data", "sub/a.mkv"), ("/data/sub", "b.mkv"), id="they-below"
        ),
        pytest.param(
            ("/data/sub", "a.mkv"), ("/data", "sub/b.mkv"), id="they-above"
        ),
    ],
)
def test_nested_download_folders_are_told_apart(
    mine: tuple[str, str], theirs: tuple[str, str]
) -> None:
    client = _client([_loose(A, mine[0]), _loose(B, theirs[0])])
    client.files_by_hash.update({A: [mine[1]], B: [theirs[1]]})

    apply_bulk_torrent_action(client, _plan(client, A))

    assert _removed(client) == {A: True}


def test_an_unread_selected_torrent_is_not_proven_shared() -> None:
    client = _client([_loose(A), _torrent(B, "/data/film")])

    report = _plan(client, A).files

    assert report is not None
    (kept,) = report.shared
    assert kept.reason is SharedReason.UNPROVEN


@pytest.mark.parametrize(
    ("listing", "expected"),
    [
        pytest.param(["own.nfo"], {A: 1000, B: 1000}, id="own-file"),
        pytest.param(["film"], {A: 0, B: 0}, id="same-file"),
        pytest.param([], {A: None, B: None}, id="unreadable"),
    ],
)
def test_a_loose_torrent_is_estimated_from_its_file_list(
    listing: list[str], expected: dict
) -> None:
    client = _client([_torrent(A, "/data/film"), _loose(B)])
    client.files_by_hash[B] = listing

    assert _estimate(client) == expected


def test_only_the_guarded_function_can_delete_data() -> None:
    """One function calls `torrents_delete`, and only `_delete_with_data`
    hands it a `delete_files` value."""
    callers: dict[str, set[str]] = {}
    with_files: set[str] = set()
    for path in production_python_files(SRC):
        for function in ast.walk(ast.parse(path.read_text("utf-8"))):
            if not isinstance(
                function, (ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                continue
            for node in ast.walk(function):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, "attr", None) or getattr(
                    node.func, "id", ""
                )
                if name in ("torrents_delete", "_call_bulk_torrent_action"):
                    callers.setdefault(name, set()).add(function.name)
                    if name == "_call_bulk_torrent_action" and any(
                        k.arg == "delete_files" for k in node.keywords
                    ):
                        with_files.add(function.name)

    assert callers["torrents_delete"] == {"_call_bulk_torrent_action"}
    assert with_files == {"_delete_with_data"}

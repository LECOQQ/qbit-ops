"""Which files a category change makes qBittorrent move, and where to."""

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.features.category_moves import CategoryMoves, MoveDoubt
from qbit_core.features.torrents import plan_bulk_torrent_action
from qbit_ops.cli.app import app
from qbit_ops.cli.exit_codes import ExitCode
from tests.support import FakeQbitClient, make_torrent

_MOVES = "a" * 40
_MANUAL = "b" * 40
_THERE = "c" * 40

_PREFERENCES = {
    "save_path": "/data",
    "torrent_changed_tmm_enabled": True,
}


def _torrent(torrent_hash: str = _MOVES, **overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "hash": torrent_hash,
        "name": f"Torrent {torrent_hash[0]}",
        "category": "old",
        "auto_tmm": True,
        "save_path": "/data/old",
        "has_metadata": True,
    }
    fields.update(overrides)
    return make_torrent(**fields)


def _client(
    *torrents: dict[str, Any],
    categories: dict[str, Any] | None = None,
    preferences: dict[str, Any] | None = None,
) -> FakeQbitClient:
    client = FakeQbitClient(
        torrents=list(torrents) or [_torrent()],
        categories=(
            {"tv": {"name": "tv", "savePath": "/media/tv"}}
            if categories is None
            else categories
        ),
    )
    client.preferences = dict(
        _PREFERENCES if preferences is None else preferences
    )
    return client


def _moves(client: FakeQbitClient, category: str = "tv") -> CategoryMoves:
    plan = plan_bulk_torrent_action(
        client=client,
        action="category_set" if category else "category_clear",
        select_all=True,
        category=category or None,
    )
    assert plan.moves is not None
    return plan.moves


def _doubts(moves: CategoryMoves) -> list[tuple[str, MoveDoubt]]:
    return [(move.hash, move.reason) for move in moves.may_move]


def test_only_a_managed_torrent_that_is_elsewhere_moves() -> None:
    client = _client(
        _torrent(_MOVES),
        _torrent(_MANUAL, auto_tmm=False),
        _torrent(_THERE, save_path="/media/tv/"),
    )

    moves = _moves(client)

    assert moves == CategoryMoves(destinations=("/media/tv",), moving=(_MOVES,))


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"save_path": None}, MoveDoubt.UNKNOWN_SAVE_PATH),
        ({"progress": 0.5}, MoveDoubt.UNFINISHED),
        ({"progress": 0.5, "save_path": "/media/tv"}, MoveDoubt.UNFINISHED),
        ({"auto_tmm": None}, MoveDoubt.UNKNOWN_MANAGEMENT),
    ],
    ids=["no-save-path", "unfinished", "unfinished-in-place", "no-auto-tmm"],
)
def test_what_the_listing_cannot_prove_is_a_may(
    overrides: dict[str, Any], reason: MoveDoubt
) -> None:
    moves = _moves(_client(_torrent(**overrides)))

    assert moves.moving == ()
    assert _doubts(moves) == [(_MOVES, reason)]


@pytest.mark.parametrize(
    "overrides",
    [
        {"has_metadata": False},
        {"has_metadata": None, "state": "metaDL"},
        {"has_metadata": None, "state": "forcedMetaDL"},
    ],
)
def test_a_torrent_without_metadata_has_nothing_to_move(
    overrides: dict[str, Any],
) -> None:
    moves = _moves(_client(_torrent(progress=0.0, **overrides)))

    assert moves.moving == () and moves.may_move == ()


@pytest.mark.parametrize(
    ("category", "categories", "subcategories", "destinations"),
    [
        ("tv", {"tv": {"savePath": "/media/tv"}}, None, ("/media/tv",)),
        ("tv", {"tv": {"savePath": "shows"}}, None, ("/data/shows",)),
        ("tv", {"tv": {"savePath": ""}}, None, ("/data/tv",)),
        ("new", {}, None, ("/data/new",)),
        ("tv/hd", {"tv": {"savePath": "/m"}}, None, ("/m/hd",)),
        ("tv/hd", {"tv": {"savePath": "/m"}}, True, ("/m/hd", "/data/tv/hd")),
        ("tv/hd", {"tv": {"savePath": ""}}, True, ("/data/tv/hd",)),
        ("tv/hd", {"tv": {"savePath": "/m"}}, False, ("/data/tv/hd",)),
        ("tv/hd", {"tv/hd": {"savePath": "x"}}, True, ("/data/x",)),
        ("a:b", {"a:b": {"savePath": ""}}, None, ()),
        (" tv", {}, None, ()),
        ("..", {}, None, ()),
        ("tv", {"tv": {}}, None, ()),
        ("tv", {"tv": "not a mapping"}, None, ()),
    ],
    ids=[
        "own-absolute",
        "own-relative",
        "default-and-name",
        "to-create",
        "under-parent",
        "under-parent-or-4.6",
        "both-rules-agree",
        "subcategories-off",
        "own-subcategory",
        "rewritten-characters",
        "surrounding-space",
        "dot-dot",
        "no-save-path-key",
        "not-a-mapping",
    ],
)
def test_the_destination_follows_qbittorrent_folder_rules(
    category: str,
    categories: dict[str, Any],
    subcategories: bool | None,
    destinations: tuple[str, ...],
) -> None:
    preferences = dict(_PREFERENCES)
    if subcategories is not None:
        preferences["use_subcategories"] = subcategories
    client = _client(categories=categories, preferences=preferences)

    moves = _moves(client, category)

    assert moves.destinations == destinations
    if destinations:
        assert moves.moving == (_MOVES,)
    else:
        assert _doubts(moves) == [(_MOVES, MoveDoubt.UNKNOWN_DESTINATION)]


def test_in_place_under_one_version_rule_only_is_a_may() -> None:
    preferences = dict(_PREFERENCES, use_subcategories=True)
    client = _client(
        _torrent(save_path="/m/hd"),
        categories={"tv": {"savePath": "/m"}},
        preferences=preferences,
    )

    assert _doubts(_moves(client, "tv/hd")) == [(_MOVES, MoveDoubt.VERSION)]


@pytest.mark.parametrize(
    ("save_path", "moving"),
    [("c:/Media/tv", ()), ("D:\\Media\\TV", (_MOVES,))],
    ids=["same-folder", "other-drive"],
)
def test_windows_paths_ignore_the_case_and_the_separator(
    save_path: str, moving: tuple[str, ...]
) -> None:
    client = _client(
        _torrent(save_path=save_path),
        categories={"tv": {"savePath": "C:\\Media\\TV"}},
    )

    assert _moves(client).moving == moving


@pytest.mark.parametrize(
    ("save_path", "moving"),
    [("/data/old", (_MOVES,)), ("/data", ())],
    ids=["elsewhere", "already-default"],
)
def test_clearing_the_category_moves_to_the_default_folder(
    save_path: str, moving: tuple[str, ...]
) -> None:
    client = _client(_torrent(save_path=save_path))

    moves = _moves(client, "")

    assert moves.destinations == ("/data",)
    assert moves.moving == moving
    assert "torrents_categories" not in [name for name, _, _ in client.calls]


def test_the_setting_that_leaves_automatic_management_keeps_the_files() -> None:
    client = _client(
        _torrent(_MOVES),
        _torrent(_MANUAL, auto_tmm=False),
        preferences=dict(_PREFERENCES, torrent_changed_tmm_enabled=False),
    )

    moves = _moves(client)

    assert moves.switched_to_manual == (_MOVES,)
    assert moves.moving == () and moves.may_move == ()


@pytest.mark.parametrize("failing", [True, False], ids=["refused", "absent"])
def test_unread_settings_leave_the_move_uncertain(failing: bool) -> None:
    client = _client(
        _torrent(_MOVES),
        _torrent(_THERE, save_path="/media/tv"),
        preferences={"save_path": "/data"},
    )
    if failing:
        client.transfer_settings_error = RuntimeError("refused")

    moves = _moves(client)

    assert moves.moving == ()
    assert _doubts(moves) == [(_MOVES, MoveDoubt.SETTINGS_UNREAD)]


def test_another_action_judges_no_move() -> None:
    client = _client()

    plan = plan_bulk_torrent_action(
        client=client, action="pause", select_all=True
    )

    assert plan.moves is None
    assert [name for name, _, _ in client.calls] == ["torrents_info"]


# --- CLI -------------------------------------------------------------------


@pytest.mark.parametrize("dry_run", ["--dry-run", "--no-dry-run"])
@pytest.mark.parametrize(
    ("argv", "destination"),
    [(["set", "tv"], "/media/tv"), (["clear"], "/data")],
    ids=["set", "clear"],
)
def test_the_category_commands_say_where_the_files_go(
    runner: CliRunner,
    configure_qbit_backend: Any,
    argv: list[str],
    destination: str,
    dry_run: str,
) -> None:
    configure_qbit_backend(client=_client())

    result = runner.invoke(
        app, ["torrents", "category", *argv, "--all", dry_run]
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert destination in result.stdout


def test_the_category_json_names_the_torrents_that_move(
    runner: CliRunner, configure_qbit_backend: Any
) -> None:
    client = _client(
        _torrent(_MOVES),
        _torrent(_MANUAL, auto_tmm=False),
        _torrent(_THERE, save_path=None),
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(
        app,
        ["torrents", "category", "set", "tv", "--all", "--format", "json"],
    )

    assert result.exit_code == ExitCode.SUCCESS, result.output
    payload = json.loads(result.stdout)
    assert payload["move_destinations"] == ["/media/tv"]
    assert payload["moving_hashes"] == [_MOVES]
    assert payload["may_move"] == [
        {"hash": _THERE, "reason": "unknown_save_path"}
    ]
    assert payload["switched_to_manual_hashes"] == []
    assert [name for name, _, _ in client.calls].count(
        "torrents_categories"
    ) == 1


def test_a_destination_is_printed_as_text_never_as_markup(
    runner: CliRunner, configure_qbit_backend: Any
) -> None:
    client = _client(
        categories={"tv": {"savePath": "/m/[red]x\x1b[2J"}},
    )
    configure_qbit_backend(client=client)

    result = runner.invoke(app, ["torrents", "category", "set", "tv", "--all"])

    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert "[red]x" in result.stdout
    assert "\x1b[2J" not in result.stdout

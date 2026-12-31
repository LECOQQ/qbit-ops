"""Which files a category change makes qBittorrent move, and where to."""

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.errors import QbitAuthenticationError
from qbit_core.features.category_moves import (
    CategoryMoves,
    MoveDoubt,
    UncertainMove,
    describe_category_moves,
    describe_category_moves_in_one,
)
from qbit_core.features.torrent_import import plan_torrent_add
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

    assert moves == CategoryMoves(
        destinations=("/media/tv",), moving=(_MOVES,), changed=3
    )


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
    preferences = dict(_PREFERENCES, auto_tmm_enabled=True)
    if subcategories is not None:
        preferences["use_subcategories"] = subcategories
    client = _client(categories=categories, preferences=preferences)

    moves = _moves(client, category)
    added = plan_torrent_add(client, (), category=category)

    assert moves.destinations == destinations
    # An added torrent has one folder, told only when it is sure.
    sure = destinations[0] if len(destinations) == 1 else None
    assert added.save_path == sure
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
    "save_path", ["/m/hd", "/data/old"], ids=["in-place", "elsewhere"]
)
def test_an_unknown_older_version_rule_keeps_the_move_a_may(
    save_path: str,
) -> None:
    preferences = dict(_PREFERENCES, use_subcategories=True)
    client = _client(
        _torrent(save_path=save_path),
        categories={"a:b": {"savePath": "/m"}},
        preferences=preferences,
    )

    assert _doubts(_moves(client, "a:b/hd")) == [(_MOVES, MoveDoubt.VERSION)]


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


def test_the_setting_that_leaves_automatic_management_moves_before_5_1() -> (
    None
):
    client = _client(
        _torrent(_MOVES),
        _torrent(_MANUAL, auto_tmm=False),
        _torrent(_THERE, save_path="/media/tv"),
        preferences=dict(_PREFERENCES, torrent_changed_tmm_enabled=False),
    )

    moves = _moves(client)

    assert moves.switched_to_manual == (_MOVES, _THERE)
    assert moves.moving == ()
    assert _doubts(moves) == [(_MOVES, "moves_before_5_1")]


# One row per state of the setting and per way of being in place. The columns
# are the outcomes of a torrent that is: automatic and finished, of unknown
# management and finished, automatic and unfinished, of unknown management
# and unfinished. `False` is the setting that switches to manual management.
_PLACES: dict[str, tuple[str, dict[str, Any], str]] = {
    "own": ("tv", {"tv": {"savePath": "/media/tv"}}, "/media/tv"),
    "default": ("tv", {"tv": {"savePath": ""}}, "/data/tv"),
    "one-rule": ("tv/hd", {"tv": {"savePath": "/m"}}, "/m/hd"),
    "cleared": ("", {}, "/data"),
    "elsewhere": ("tv", {"tv": {"savePath": "/media/tv"}}, "/data/old"),
}
_MODE = "unknown_management"
_NEW = "unfinished"
_OLD = "moves_before_5_1"
_UNREAD = "settings_unread"
_IN_PLACE = (None, None, _NEW, _MODE)
_SWITCHED_IN_PLACE = (None, None, _OLD, _MODE)
_SWITCHED_ELSEWHERE = (_OLD, _MODE, _OLD, _MODE)
_UNREAD_IN_PLACE = (None, None, _UNREAD, _UNREAD)
_ALL_UNREAD = (_UNREAD,) * 4
_OUTCOMES: dict[Any, dict[str, tuple[str | None, ...]]] = {
    True: {
        "own": _IN_PLACE,
        "default": _IN_PLACE,
        "one-rule": ("depends_on_version", _MODE, _NEW, _MODE),
        "cleared": _IN_PLACE,
        "elsewhere": ("moves", _MODE, _NEW, _MODE),
    },
    False: {
        "own": _SWITCHED_IN_PLACE,
        "default": _SWITCHED_IN_PLACE,
        "one-rule": _SWITCHED_ELSEWHERE,
        "cleared": _SWITCHED_IN_PLACE,
        "elsewhere": _SWITCHED_ELSEWHERE,
    },
    "absent": {
        "own": _UNREAD_IN_PLACE,
        "default": _UNREAD_IN_PLACE,
        "one-rule": _ALL_UNREAD,
        "cleared": _UNREAD_IN_PLACE,
        "elsewhere": _ALL_UNREAD,
    },
    "unread": {
        "own": _UNREAD_IN_PLACE,
        "default": _ALL_UNREAD,
        "one-rule": _ALL_UNREAD,
        "cleared": _ALL_UNREAD,
        "elsewhere": _ALL_UNREAD,
    },
}


@pytest.mark.parametrize(
    ("column", "auto_tmm", "progress"),
    [(0, True, 1.0), (1, None, 1.0), (2, True, 0.5), (3, None, 0.5)],
    ids=["auto", "unknown", "auto-unfinished", "unknown-unfinished"],
)
@pytest.mark.parametrize("place", _PLACES)
@pytest.mark.parametrize(
    "setting",
    [True, False, "absent", "unread"],
    ids=["moves", "switches-to-manual", "absent", "unread"],
)
def test_silence_and_claims_depend_on_nothing_unread(
    setting: Any,
    place: str,
    column: int,
    auto_tmm: bool | None,
    progress: float,
) -> None:
    category, categories, save_path = _PLACES[place]
    preferences: dict[str, Any] = {
        "save_path": "/data",
        "use_subcategories": True,
    }
    if isinstance(setting, bool):
        preferences["torrent_changed_tmm_enabled"] = setting
    client = _client(
        _torrent(auto_tmm=auto_tmm, progress=progress, save_path=save_path),
        categories=categories,
        preferences=preferences,
    )
    if setting == "unread":
        client.transfer_settings_error = RuntimeError("unread")

    moves = _moves(client, category)

    outcome = _OUTCOMES[setting][place][column]
    assert moves.moving == ((_MOVES,) if outcome == "moves" else ())
    assert _doubts(moves) == (
        [] if outcome in (None, "moves") else [(_MOVES, outcome)]
    )
    assert moves.switched_to_manual == (
        (_MOVES,) if setting is False and auto_tmm else ()
    )
    if setting == "unread":
        # Only the category's own absolute folder can still be named.
        assert moves.destinations == (
            ("/media/tv",) if place in ("own", "elsewhere") else ()
        )


@pytest.mark.parametrize(
    ("destination", "torrent", "outcome"),
    [
        ("/media/tv", {"content_path": "/media/tv/Show"}, None),
        ("/media/tv", {"content_path": "/media/tv/"}, None),
        ("/media/tv", {"content_path": None}, None),
        ("/", {"content_path": "/Show"}, None),
        ("C:\\Media\\tv", {"content_path": "c:/media/TV/Show"}, None),
        ("/media/tv", {"content_path": "/data/old/Show"}, "files_elsewhere"),
        ("/media/tv", {"content_path": "/media/tv-old/S"}, "files_elsewhere"),
        ("/media/tv", {"state": "moving"}, "files_elsewhere"),
        (
            "/media/tv",
            {"save_path": "/data/old", "state": "moving"},
            "files_elsewhere",
        ),
    ],
    ids=[
        "inside",
        "the-folder-itself",
        "no-content-path",
        "root",
        "windows",
        "left-behind",
        "sibling-folder",
        "moving",
        "moving-from-elsewhere",
    ],
)
def test_files_not_seen_in_their_save_path_are_never_claimed(
    destination: str, torrent: dict[str, Any], outcome: str | None
) -> None:
    client = _client(
        _torrent(**{"save_path": destination, **torrent}),
        categories={"tv": {"savePath": destination}},
    )

    moves = _moves(client)

    assert moves.moving == ()
    assert _doubts(moves) == ([] if outcome is None else [(_MOVES, outcome)])


@pytest.mark.parametrize("read", ["app_preferences", "torrents_categories"])
def test_a_refused_login_is_never_taken_for_an_unread_setting(
    read: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    refusal = QbitAuthenticationError("refused")
    vars(refusal)["refused_login"] = True
    client = _client()

    def refuse() -> None:
        raise refusal

    monkeypatch.setattr(client, read, refuse)

    with pytest.raises(QbitAuthenticationError):
        _moves(client)


def test_the_setting_that_leaves_automatic_management_is_told_on_the_cli(
    runner: CliRunner, configure_qbit_backend: Any
) -> None:
    preferences = dict(_PREFERENCES, torrent_changed_tmm_enabled=False)
    configure_qbit_backend(client=_client(preferences=preferences))
    argv = ["torrents", "category", "set", "tv", "--all", "--dry-run"]

    text = runner.invoke(app, argv)
    encoded = runner.invoke(app, [*argv, "--format", "json"])

    assert "/media/tv" in text.stdout
    payload = json.loads(encoded.stdout)
    assert payload["switched_to_manual_hashes"] == [_MOVES]
    assert payload["may_move"] == [
        {"hash": _MOVES, "reason": "moves_before_5_1"}
    ]
    assert payload["moving_hashes"] == []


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


@pytest.mark.parametrize(
    ("own", "preferences", "failing", "to"),
    [
        ("/media/tv", {}, False, " to /media/tv"),
        ("/media/tv", _PREFERENCES, True, " to /media/tv"),
        ("", {"save_path": "/data"}, False, ""),
        # A folder under the default one: the settings decide it.
        ("shows", {"save_path": "/data"}, False, ""),
    ],
    ids=["own", "own-refused", "none", "relative"],
)
def test_unread_settings_name_only_the_folder_no_setting_changes(
    own: str, preferences: dict[str, Any], failing: bool, to: str
) -> None:
    client = _client(
        categories={"tv": {"name": "tv", "savePath": own}},
        preferences=preferences,
    )
    if failing:
        client.transfer_settings_error = RuntimeError("refused")

    assert describe_category_moves(_moves(client)) == (
        f"Files may move{to}: qBittorrent's settings could not be read.",
    )


def test_another_action_judges_no_move() -> None:
    client = _client()

    plan = plan_bulk_torrent_action(
        client=client, action="pause", select_all=True
    )

    assert plan.moves is None
    assert [name for name, _, _ in client.calls] == ["torrents_info"]


# --- What is said -----------------------------------------------------------


def _unsure(reason: MoveDoubt, count: int) -> tuple[UncertainMove, ...]:
    return tuple(UncertainMove(f"{n}" * 40, reason) for n in range(count))


def _hashes(count: int) -> tuple[str, ...]:
    return tuple(f"{n}" * 40 for n in range(count))


_BOOKS = ("/data/books",)


@pytest.mark.parametrize(
    ("moves", "line"),
    [
        (
            CategoryMoves(_BOOKS, moving=_hashes(1)),
            "Files move to /data/books.",
        ),
        (
            CategoryMoves(_BOOKS, moving=_hashes(3)),
            "Files of 3 torrents move to /data/books.",
        ),
        (
            CategoryMoves(_BOOKS, may_move=_unsure(MoveDoubt.UNFINISHED, 1)),
            "Files may move to /data/books: the download is not finished.",
        ),
        (
            CategoryMoves(_BOOKS, may_move=_unsure(MoveDoubt.UNFINISHED, 3)),
            "Files of 3 torrents may move to /data/books: their downloads "
            "are not finished.",
        ),
        (
            CategoryMoves(switched_to_manual=_hashes(1)),
            "1 torrent switches to manual management.",
        ),
        (
            CategoryMoves(switched_to_manual=_hashes(3)),
            "3 torrents switch to manual management.",
        ),
        (
            CategoryMoves(may_move=_unsure(MoveDoubt.SETTINGS_UNREAD, 1)),
            "Files may move: qBittorrent's settings could not be read.",
        ),
        (
            CategoryMoves(_BOOKS, may_move=_unsure(MoveDoubt.VERSION, 1)),
            "Files may move to /data/books: whether they move depends on "
            "the qBittorrent version.",
        ),
    ],
    ids=[
        "moves",
        "three-move",
        "unfinished",
        "three-unfinished",
        "switches",
        "three-switch",
        "unread",
        "version",
    ],
)
def test_a_warning_is_short_and_agrees_with_its_number(
    moves: CategoryMoves, line: str
) -> None:
    assert describe_category_moves(moves) == (line,)


@pytest.mark.parametrize(
    ("torrents", "preferences", "lines"),
    [
        ((_torrent(),), None, ("Files move to /media/tv.",)),
        (
            (_torrent(_MOVES), _torrent(_THERE, progress=0.5)),
            None,
            (
                "Files of 1 torrent move to /media/tv.",
                "Files of 1 torrent may move to /media/tv: the download is "
                "not finished.",
            ),
        ),
        (
            (_torrent(_MOVES), _torrent(_MANUAL, auto_tmm=False)),
            None,
            ("Files of 1 torrent move to /media/tv.",),
        ),
        (
            (_torrent(_MOVES), _torrent(_MANUAL, auto_tmm=False)),
            {},
            (
                "Files of 1 torrent may move to /media/tv: qBittorrent's "
                "settings could not be read.",
            ),
        ),
    ],
    ids=["alone", "one-sure-one-not", "one-of-two", "one-of-two-unread"],
)
def test_a_warning_drops_its_count_only_for_a_change_of_one_torrent(
    torrents: tuple[dict[str, Any], ...],
    preferences: dict[str, Any] | None,
    lines: tuple[str, ...],
) -> None:
    moves = _moves(_client(*torrents, preferences=preferences))

    assert describe_category_moves(moves) == lines


@pytest.mark.parametrize(
    ("torrents", "files"),
    [
        ((_torrent(),), "files"),
        (
            (_torrent(_MOVES), _torrent(_MANUAL, auto_tmm=False)),
            "files of 1 torrent",
        ),
    ],
    ids=["alone", "one-of-two"],
)
def test_the_one_line_form_counts_files_the_same_way(
    torrents: tuple[dict[str, Any], ...], files: str
) -> None:
    settings = dict(_PREFERENCES, torrent_changed_tmm_enabled=False)
    moves = _moves(_client(*torrents, preferences=settings))

    assert describe_category_moves_in_one(moves) == (
        "1 torrent switches to manual management; "
        f"{files} may move to /media/tv."
    )


@pytest.mark.parametrize("count", [1, 3])
def test_every_doubt_keeps_its_own_short_line(count: int) -> None:
    lines = {}
    for reason in MoveDoubt:
        moves = CategoryMoves(_BOOKS, may_move=_unsure(reason, count))
        (lines[reason],) = describe_category_moves(moves)

    assert len(set(lines.values())) == len(MoveDoubt)
    for reason, line in lines.items():
        assert "may move" in line and "torrent(s)" not in line
        assert len(line) <= 100
        nowhere = (MoveDoubt.SETTINGS_UNREAD, MoveDoubt.UNKNOWN_DESTINATION)
        assert ("/data/books" in line) is (reason not in nowhere)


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

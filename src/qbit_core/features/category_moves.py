"""Which torrents a category change makes qBittorrent move, and where to.

`TorrentImpl::setCategory` moves only a torrent in automatic management, to
`SessionImpl::categorySavePath` of the new category. With the setting that
switches such a torrent to manual management, qBittorrent 5.1 switches it
first and its files stay; up to 5.0.5 it changes the category first, and
leaving automatic management moves them. The version is never read. What the
listing and the settings cannot prove is a "may", never a "nothing moves".
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from qbit_core.qbit.client import is_refused_login
from qbit_core.shared.torrent_states import TorrentSnapshot

__all__ = [
    "CategoryMoves",
    "MoveDoubt",
    "UncertainMove",
    "category_destinations",
    "describe_category_moves",
    "describe_category_moves_in_one",
    "judge_category_moves",
]

# Characters some qBittorrent version or server rewrites in a folder name.
_REWRITTEN = re.compile(r'[\\:?"*<>|\x00-\x1f\x7f]')
_ABSOLUTE = re.compile(r"[\\/]|[A-Za-z]:")
_WINDOWS = re.compile(r"[A-Za-z]:|//|\\\\")
_NO_FILES_STATES = frozenset({"metaDL", "forcedMetaDL"})


class MoveDoubt(StrEnum):
    SETTINGS_UNREAD = "settings_unread"
    UNKNOWN_MANAGEMENT = "unknown_management"
    UNFINISHED = "unfinished"
    UNKNOWN_DESTINATION = "unknown_destination"
    UNKNOWN_SAVE_PATH = "unknown_save_path"
    VERSION = "depends_on_version"
    FILES_ELSEWHERE = "files_elsewhere"
    OLDER_VERSION = "moves_before_5_1"


#: Why a move is not sure, in the order said; a pair is what one torrent
#: says, then what several say.
_DOUBT_TEXT: dict[MoveDoubt, str | tuple[str, str]] = {
    MoveDoubt.OLDER_VERSION: "qBittorrent older than 5.1 moves them",
    MoveDoubt.SETTINGS_UNREAD: "qBittorrent's settings could not be read",
    MoveDoubt.UNKNOWN_MANAGEMENT: "automatic management is not reported",
    MoveDoubt.UNFINISHED: (
        "the download is not finished",
        "their downloads are not finished",
    ),
    MoveDoubt.UNKNOWN_DESTINATION: "the destination could not be worked out",
    MoveDoubt.UNKNOWN_SAVE_PATH: "no save path is reported",
    MoveDoubt.FILES_ELSEWHERE: (
        "they are moving or outside the save path",
        "they are moving or outside their save paths",
    ),
    MoveDoubt.VERSION: "whether they move depends on the qBittorrent version",
}


@dataclass(frozen=True)
class UncertainMove:
    hash: str
    reason: MoveDoubt


@dataclass(frozen=True)
class CategoryMoves:
    """What a category change does to the files of the torrents it modifies.

    `destinations` is empty when unknown or not needed. A second one is where
    qBittorrent 4.6, which ignores the parent category's folder, would go.
    `switched_to_manual` torrents leave automatic management. Whether their
    files move first depends on the version: those not proven in place are
    in `may_move` too. `changed` counts every torrent the change modifies,
    moving or not. `own_folder`, set with unread settings only, is the
    category's own absolute folder, which no setting changes.
    """

    destinations: tuple[str, ...] = field(default=(), repr=False)
    moving: tuple[str, ...] = ()
    may_move: tuple[UncertainMove, ...] = ()
    switched_to_manual: tuple[str, ...] = ()
    changed: int = 0
    own_folder: str | None = field(default=None, repr=False)


def judge_category_moves(
    client: Any,
    torrents: Sequence[TorrentSnapshot],
    category: str,
    *,
    categories: Mapping[str, Any] | None = None,
) -> CategoryMoves:
    """Judge assigning `category` (`""` to clear it) to `torrents`.

    Reads only when one of `torrents` is not in manual management: the
    preferences, and for a non-empty `category` the categories unless
    given. A failed read is a doubt, never an error: the change itself
    does not depend on it. A refused login is raised.
    """
    managed = [t for t in torrents if t.auto_tmm is not False]
    if not managed:
        return CategoryMoves()
    preferences = _read(client.app_preferences)
    if category and categories is None:
        categories = _read(client.torrents_categories)
    switches = (preferences or {}).get("torrent_changed_tmm_enabled")
    found = category_destinations(category, categories, preferences)
    destinations = tuple(path for path in found if path is not None)
    unproven = len(destinations) < len(found)
    own = None
    if not isinstance(switches, bool) and category and categories is not None:
        # With no default folder, only an absolute path of its own is left.
        own = _folder(category, categories, None, nested=False)

    moving: list[str] = []
    may_move: list[UncertainMove] = []
    switched: list[str] = []
    for torrent in managed:
        verdict = _verdict(
            torrent, destinations, isinstance(switches, bool), unproven
        )
        if switches is False and torrent.auto_tmm:
            switched.append(torrent.hash)
            if verdict is not None:
                verdict = MoveDoubt.OLDER_VERSION
        if verdict is True:
            moving.append(torrent.hash)
        elif verdict is not None:
            may_move.append(UncertainMove(torrent.hash, verdict))
    return CategoryMoves(
        destinations=destinations,
        moving=tuple(moving),
        may_move=tuple(may_move),
        switched_to_manual=tuple(switched),
        changed=len(torrents),
        own_folder=own,
    )


def _verdict(
    torrent: TorrentSnapshot,
    destinations: tuple[str, ...],
    settings_known: bool,
    unproven: bool,
) -> MoveDoubt | Literal[True] | None:
    """`True` when the files move, `None` when nothing does."""
    if torrent.has_metadata is False or torrent.state in _NO_FILES_STATES:
        return None
    finished = torrent.progress >= 1
    there: set[bool] = set()
    if torrent.save_path is not None:
        current = _comparable(torrent.save_path)
        there = {_comparable(path) == current for path in destinations}
    elsewhere = _elsewhere(torrent)
    if finished and there == {True} and not elsewhere and not unproven:
        return None
    if not settings_known:
        return MoveDoubt.SETTINGS_UNREAD
    if torrent.auto_tmm is None:
        return MoveDoubt.UNKNOWN_MANAGEMENT
    if not finished:
        return MoveDoubt.UNFINISHED
    if elsewhere:
        return MoveDoubt.FILES_ELSEWHERE
    if not destinations:
        return MoveDoubt.UNKNOWN_DESTINATION
    if torrent.save_path is None:
        return MoveDoubt.UNKNOWN_SAVE_PATH
    return MoveDoubt.VERSION if unproven or True in there else True


def _elsewhere(torrent: TorrentSnapshot) -> bool:
    """Whether the files are seen moving, or outside their save path."""
    if torrent.state == "moving":
        return True
    if torrent.content_path is None or torrent.save_path is None:
        return False
    folder = _comparable(torrent.save_path).rstrip("/")
    return not f"{_comparable(torrent.content_path)}/".startswith(f"{folder}/")


def category_destinations(
    category: str,
    categories: Mapping[str, Any] | None,
    preferences: Mapping[str, Any] | None,
) -> tuple[str | None, ...]:
    """The folder of `category`, then the one of qBittorrent 4.6 when it
    differs and the server may be that old, `None` for the one of the two
    that cannot be worked out. With unread preferences, only a folder no
    setting decides."""
    value = None if preferences is None else preferences.get("save_path")
    default = value if isinstance(value, str) and value else None
    if not category:
        return () if default is None else (_normalized(default),)
    if categories is None:
        return ()
    flat = _folder(category, categories, default, nested=False)
    if preferences is None:
        # With no default folder, this is the category's own absolute folder
        # or nothing.
        return () if flat is None else (flat,)
    # Absent from 5.3 on, where subcategories cannot be turned off.
    subcategories = preferences.get("use_subcategories", "always")
    nested = _folder(category, categories, default, nested=True)
    if subcategories is False:
        found: tuple[str | None, ...] = (flat,)
    elif subcategories == "always":
        found = (nested,)
    elif subcategories is True and nested != flat:
        return (nested, flat)
    else:
        found = (nested,) if nested == flat else ()
    return tuple(path for path in found if path is not None)


def _folder(
    category: str,
    categories: Mapping[str, Any],
    default: str | None,
    *,
    nested: bool,
) -> str | None:
    """`SessionImpl::categorySavePath`, `None` when it cannot be worked out.
    `nested` places an implicit subcategory under its parent's folder."""
    parts = category.split("/") if nested else [category]
    name = ""
    folder = default
    for part in parts:
        name = f"{name}/{part}" if name else part
        options = categories.get(name, {"savePath": ""})
        own = options.get("savePath") if isinstance(options, Mapping) else None
        if not isinstance(own, str):
            folder = None
        elif own:
            folder = _join(default, own)
        elif _REWRITTEN.search(part) or any(
            piece != piece.strip() or piece in (".", "..")
            for piece in part.split("/")
        ):
            folder = None
        else:
            folder = None if folder is None else _join(folder, part)
    return folder


def _join(base: str | None, path: str) -> str | None:
    if _ABSOLUTE.match(path):
        return _normalized(path)
    if base is None:
        return None
    return _normalized(f"{base.rstrip('/')}/{path}")


def _normalized(path: str) -> str:
    if _WINDOWS.match(path):
        path = path.replace("\\", "/")
    return posixpath.normpath(path)


def _comparable(path: str) -> str:
    """Windows paths ignore the case and take either separator."""
    normalized = _normalized(path)
    return normalized.casefold() if _WINDOWS.match(path) else normalized


def _read(call: Any) -> Mapping[str, Any] | None:
    try:
        answer = call()
    except Exception as error:  # noqa: BLE001 - an unread setting is a doubt
        if is_refused_login(error):
            raise
        return None
    return answer if isinstance(answer, Mapping) else None


def describe_category_moves(moves: CategoryMoves) -> tuple[str, ...]:
    """The lines every surface shows. They quote third-party paths."""
    where = _where(moves)
    lines: list[str] = []
    if moves.switched_to_manual:
        count = len(moves.switched_to_manual)
        switch = "torrent switches" if count == 1 else "torrents switch"
        lines.append(f"{count} {switch} to manual management.")
    if moves.moving:
        files = _files(len(moves.moving), moves.changed)
        lines.append(f"{files} move to {where}.")
    doubts = Counter(move.reason for move in moves.may_move)
    lines.extend(
        _may_move(reason, doubts[reason], moves)
        for reason in _DOUBT_TEXT
        if doubts[reason]
    )
    return tuple(lines)


def describe_category_moves_in_one(moves: CategoryMoves) -> str | None:
    """`describe_category_moves` as one line, for a surface which keeps one
    per instance: several reasons for a doubt are not said."""
    lines = describe_category_moves(moves)
    if len(lines) < 2:
        return next(iter(lines), None)
    where = _where(moves)
    unsure = len(moves.may_move)
    if moves.switched_to_manual:
        # Nothing is then sure to move.
        files = _files(unsure, moves.changed).lower()
        return f"{lines[0][:-1]}; {files} may move to {where}."
    if moves.moving:
        count = len(moves.moving)
        torrents = "torrent" if count == 1 else "torrents"
        return (
            f"Files of {count} {torrents} move to {where}, {unsure} more "
            "may move."
        )
    return f"{_files(unsure, moves.changed)} may move to {where}."


def _where(moves: CategoryMoves) -> str:
    if not moves.destinations:
        return "an unknown folder"
    if len(moves.destinations) == 1:
        return moves.destinations[0]
    return f"{moves.destinations[0]} (qBittorrent 4.6: {moves.destinations[1]})"


def _files(count: int, changed: int) -> str:
    """Without a count only when the change is of a single torrent."""
    if count == 1 and changed <= 1:
        return "Files"
    return f"Files of {count} {'torrent' if count == 1 else 'torrents'}"


def _may_move(reason: MoveDoubt, count: int, moves: CategoryMoves) -> str:
    text = _DOUBT_TEXT[reason]
    if not isinstance(text, str):
        text = text[0 if count == 1 else 1]
    if reason is MoveDoubt.SETTINGS_UNREAD:
        folder = moves.own_folder
    elif reason is MoveDoubt.UNKNOWN_DESTINATION:
        folder = None
    else:
        folder = _where(moves)
    to = "" if folder is None else f" to {folder}"
    return f"{_files(count, moves.changed)} may move{to}: {text}."

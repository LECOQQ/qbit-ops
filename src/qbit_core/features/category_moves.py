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
    "describe_category_moves",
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


_DOUBT_TEXT = {
    MoveDoubt.OLDER_VERSION: (
        "they switch to manual management, and their files stay from "
        "qBittorrent 5.1 while an older version moves them there"
    ),
    MoveDoubt.SETTINGS_UNREAD: (
        "qBittorrent's settings could not be read, and they decide whether "
        "files move, and where to"
    ),
    MoveDoubt.UNKNOWN_MANAGEMENT: (
        "qBittorrent does not say whether they are in automatic management"
    ),
    MoveDoubt.UNFINISHED: (
        "they are not finished, and their files may be in a temporary folder"
    ),
    MoveDoubt.UNKNOWN_DESTINATION: "the destination could not be worked out",
    MoveDoubt.UNKNOWN_SAVE_PATH: "qBittorrent reports no save path for them",
    MoveDoubt.FILES_ELSEWHERE: (
        "their files are moving, or are not under their save path"
    ),
    MoveDoubt.VERSION: (
        "whether they are already there depends on the qBittorrent version"
    ),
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
    in `may_move` too.
    """

    destinations: tuple[str, ...] = field(default=(), repr=False)
    moving: tuple[str, ...] = ()
    may_move: tuple[UncertainMove, ...] = ()
    switched_to_manual: tuple[str, ...] = ()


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
    found = _destinations(category, categories, preferences)
    destinations = tuple(path for path in found if path is not None)
    unproven = len(destinations) < len(found)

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


def _destinations(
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
    where = "an unknown folder"
    if moves.destinations:
        where = moves.destinations[0]
    if len(moves.destinations) > 1:
        where += f" (qBittorrent 4.6: {moves.destinations[1]})"
    lines: list[str] = []
    if moves.switched_to_manual:
        lines.append(
            f"{len(moves.switched_to_manual)} torrent(s) switch to manual "
            "management: qBittorrent is set to do so when a category changes."
        )
    if moves.moving:
        lines.append(
            f"Files move for {len(moves.moving)} torrent(s) in automatic "
            f"management, to {where}."
        )
    doubts = Counter(move.reason for move in moves.may_move)
    lines.extend(
        f"Files may move for {doubts[reason]} torrent(s), to {where}: {text}."
        for reason, text in _DOUBT_TEXT.items()
        if doubts[reason]
    )
    return tuple(lines)

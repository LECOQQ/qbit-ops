"""Which torrents a category change makes qBittorrent move, and where to.

`TorrentImpl::setCategory` moves only a torrent in automatic management, to
`SessionImpl::categorySavePath` of the new category. What the listing and the
settings cannot prove is a "may", never a "nothing moves".
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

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


_DOUBT_TEXT = {
    MoveDoubt.SETTINGS_UNREAD: (
        "qBittorrent's settings could not be read, and they may switch them "
        "to manual management instead"
    ),
    MoveDoubt.UNKNOWN_MANAGEMENT: (
        "qBittorrent does not say whether they are in automatic management"
    ),
    MoveDoubt.UNFINISHED: (
        "they are not finished, and their files may be in a temporary folder"
    ),
    MoveDoubt.UNKNOWN_DESTINATION: "the destination could not be worked out",
    MoveDoubt.UNKNOWN_SAVE_PATH: "qBittorrent reports no save path for them",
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
    `switched_to_manual` torrents leave automatic management instead of
    moving.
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

    Reads the preferences, and the categories unless given, only when one of
    `torrents` is not in manual management. A failed read is a doubt, never
    an error: the change itself does not depend on it.
    """
    managed = [t for t in torrents if t.auto_tmm is not False]
    if not managed:
        return CategoryMoves()
    preferences = _read(client.app_preferences)
    if category and categories is None:
        categories = _read(client.torrents_categories)
    settings = preferences if preferences is not None else {}
    switches = settings.get("torrent_changed_tmm_enabled")
    destinations = _destinations(category, categories, settings)

    moving: list[str] = []
    may_move: list[UncertainMove] = []
    switched: list[str] = []
    for torrent in managed:
        if switches is False:
            if torrent.auto_tmm:
                switched.append(torrent.hash)
            continue
        verdict = _verdict(torrent, destinations, switches is True)
        if verdict is None:
            continue
        if verdict is True:
            moving.append(torrent.hash)
        else:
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
) -> MoveDoubt | Literal[True] | None:
    """`True` when the files move, `None` when nothing does."""
    if torrent.has_metadata is False or torrent.state in _NO_FILES_STATES:
        return None
    finished = torrent.progress >= 1
    there: set[bool] = set()
    if torrent.save_path is not None:
        current = _comparable(torrent.save_path)
        there = {_comparable(path) == current for path in destinations}
    if finished and there == {True}:
        return None
    if not settings_known:
        return MoveDoubt.SETTINGS_UNREAD
    if torrent.auto_tmm is None:
        return MoveDoubt.UNKNOWN_MANAGEMENT
    if not finished:
        return MoveDoubt.UNFINISHED
    if not destinations:
        return MoveDoubt.UNKNOWN_DESTINATION
    if torrent.save_path is None:
        return MoveDoubt.UNKNOWN_SAVE_PATH
    return MoveDoubt.VERSION if True in there else True


def _destinations(
    category: str,
    categories: Mapping[str, Any] | None,
    preferences: Mapping[str, Any],
) -> tuple[str, ...]:
    """The folder of `category`, then the one of qBittorrent 4.6 when it
    differs and the server may be that old."""
    value = preferences.get("save_path")
    default = value if isinstance(value, str) and value else None
    if not category:
        return () if default is None else (_normalized(default),)
    if categories is None:
        return ()
    # Absent from 5.3 on, where subcategories cannot be turned off.
    subcategories = preferences.get("use_subcategories", "always")
    flat = _folder(category, categories, default, nested=False)
    nested = _folder(category, categories, default, nested=True)
    if subcategories is False:
        found: tuple[str | None, ...] = (flat,)
    elif subcategories == "always":
        found = (nested,)
    elif subcategories is True and nested != flat:
        found = (nested, flat)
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
    except Exception:  # noqa: BLE001 - an unread setting is a doubt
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
    if moves.switched_to_manual:
        lines.append(
            f"{len(moves.switched_to_manual)} torrent(s) switch to manual "
            "management and their files stay: qBittorrent is set to do so "
            "when a category changes."
        )
    return tuple(lines)

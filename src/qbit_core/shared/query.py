"""The text search of a torrent list: words, and `key:value` filters.

A filter is named after a CLI selector and is read by the same parser into
the same `TorrentFilter`, so a search keeps what the command would select.
Words are left to `shared.search`.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, NamedTuple, get_args

from qbit_core.errors import InvalidInputError
from qbit_core.shared.selection import (
    TagCriterion,
    TorrentFilter,
    matches_cheap_filters,
    parse_selector_ranges,
)
from qbit_core.shared.torrent_states import TorrentStateGroup

__all__ = [
    "EXCLUDABLE",
    "KEYS",
    "STATES",
    "UNREGISTERED",
    "Query",
    "Token",
    "parse_query",
    "quoted",
    "split_values",
    "tokens",
    "unquoted",
    "written",
]

#: The state no listing tells: the trackers do.
UNREGISTERED = "unregistered"
STATES = (*get_args(TorrentStateGroup), UNREGISTERED)

#: For each bounded key, what `>` and `<` set in `parse_selector_ranges`.
#: `None`: no CLI selector says it.
_BOUNDS: Mapping[str, tuple[str | None, str | None]] = {
    "size": ("size_min", "size_max"),
    "ratio": ("ratio_min", "ratio_max"),
    "seeds": ("seeds_min", "seeds_max"),
    "progress": ("progress_min", "progress_max"),
    "sent": ("uploaded_min", "uploaded_max"),
    "wasted": ("wasted_min", None),
    "added": ("older_than", "newer_than"),
    "finished": ("completed_before", "completed_within"),
    "active": ("inactive_for", "active_within"),
    "seeding": ("seeded_for", None),
}
#: `ranges` field of each bounded key, where the two names differ.
_FIELDS = {
    "sent": "uploaded",
    "seeds": "swarm_seeds",
    "seeding": "seeding_time",
    "finished": "completed_at",
    "active": "last_activity",
}
_BOOLEANS = {"private": "private", "done": "completed"}
KEYS = (
    "category",
    "tag",
    "state",
    "size",
    "ratio",
    "seeds",
    "tracker",
    "added",
    "active",
    "seeding",
    "finished",
    "progress",
    "sent",
    "wasted",
    "folder",
    "private",
    "done",
    "name",
    "pattern",
)
#: The keys a leading `-` turns into an exclusion.
EXCLUDABLE = ("category", "tag", "state", "tracker", "folder", "name")

#: Between quotes, `""` is one quote and nothing else is special: a path
#: keeps its backslashes.
_TOKEN = re.compile(r'(?:"(?:[^"]|"")*"?|[^\s"])+')
_VALUE = re.compile(r'(?:"(?:[^"]|"")*"?|[^,"])+')
_QUOTED = re.compile(r'"((?:[^"]|"")*)"?')


class Token(NamedTuple):
    """One part of the text. `key` is empty for a word. `value` is as typed,
    its quotes included: see `split_values` and `unquoted`."""

    text: str
    key: str
    value: str
    excluded: bool


def tokens(text: str) -> tuple[Token, ...]:
    """Split on spaces; quotes keep a value with spaces together."""
    found = []
    for part in _TOKEN.findall(text):
        name, colon, value = part.partition(":")
        excluded = name.startswith("-")
        key = name.removeprefix("-").casefold()
        if colon and key in (EXCLUDABLE if excluded else KEYS):
            found.append(Token(part, key, value, excluded))
        else:
            found.append(Token(part, "", part, False))
    return tuple(found)


def unquoted(value: str) -> str:
    """A value as typed, its quotes read."""
    return _QUOTED.sub(lambda found: found[1].replace('""', '"'), value)


def split_values(value: str) -> tuple[str, ...]:
    """The values of a comma-separated list: a quoted one is one value.
    Each is stripped, as the command strips its arguments."""
    parts = (unquoted(part).strip() for part in _VALUE.findall(value))
    return tuple(part for part in parts if part)


def quoted(value: str) -> str:
    """One value as the text holds it."""
    if not re.search(r'[\s,"]', value):
        return value
    return '"' + value.replace('"', '""') + '"'


def written(key: str, *values: str) -> str:
    """One filter as the text holds it."""
    return f"{key}:{','.join(map(quoted, values))}"


@dataclass(frozen=True)
class Query:
    """A text, read. Every filter must hold, by any of its alternatives."""

    words: tuple[str, ...] = ()
    filters: tuple[tuple[TorrentFilter, ...], ...] = ()
    #: Filters written and not understood. They hide nothing.
    ignored: tuple[str, ...] = ()

    @property
    def needs_trackers(self) -> bool:
        return any(
            one.trackers or one.trackers_excluded or one.unregistered
            for alternatives in self.filters
            for one in alternatives
        )

    def matches(
        self,
        torrent: Any,
        *,
        trackers: Collection[str] | None,
        unregistered: bool,
    ) -> bool:
        """`trackers` are the hosts of the torrent, `None` when the trackers
        were not read: no criterion about them then holds."""
        return all(
            any(
                _holds(torrent, one, trackers, unregistered)
                for one in alternatives
            )
            for alternatives in self.filters
        )


def _holds(
    torrent: Any,
    wanted: TorrentFilter,
    trackers: Collection[str] | None,
    unregistered: bool,
) -> bool:
    if wanted.trackers or wanted.trackers_excluded or wanted.unregistered:
        if trackers is None:
            return False
        if wanted.unregistered and not unregistered:
            return False
        if wanted.trackers and not _on(trackers, wanted.trackers):
            return False
        if wanted.trackers_excluded and _on(trackers, wanted.trackers_excluded):
            return False
    return matches_cheap_filters(torrent, wanted)


def _on(trackers: Collection[str], wanted: Sequence[str]) -> bool:
    """A wanted host answers to itself, with or without a port."""
    hosts = {one.casefold() for one in trackers}
    hosts |= {one.rsplit(":", 1)[0] for one in hosts}
    return any(one.casefold() in hosts for one in wanted)


def parse_query(
    text: str,
    *,
    known: Mapping[str, Sequence[str]],
    now: datetime,
) -> Query:
    """`known` holds the values the library has for `category`, `tag`,
    `tracker` and `folder`: a value still being typed stands for those it
    starts. An exclusion is taken whole."""
    words: list[str] = []
    filters: list[tuple[TorrentFilter, ...]] = []
    ignored: list[str] = []
    for token in tokens(text):
        if not token.key:
            words.append(token.value)
        elif token.value:
            read = _read(token, known, now)
            if read:
                filters.append(read)
            else:
                ignored.append(token.text)
    return Query(tuple(words), tuple(filters), tuple(ignored))


def _read(
    token: Token, known: Mapping[str, Sequence[str]], now: datetime
) -> tuple[TorrentFilter, ...]:
    """The alternatives of one filter, none when it says nothing yet."""
    key, value, excluded = token.key, token.value, token.excluded
    if key in _BOUNDS:
        return _read_bound(key, value, now)
    if key in _BOOLEANS or key in ("name", "pattern"):
        return _read_single(key, value, excluded)
    return _read_listed(key, value, excluded, known)


def _read_single(
    key: str, value: str, excluded: bool
) -> tuple[TorrentFilter, ...]:
    """The keys that take one value, commas included."""
    value = unquoted(value)
    if key != "pattern":
        value = value.strip()
    if not value:
        return ()
    if key in _BOOLEANS:
        said = {"yes": True, "no": False}.get(value.casefold())
        if said is None:
            return ()
        return (replace(TorrentFilter(), **{_BOOLEANS[key]: said}),)
    if key == "name":
        if excluded:
            return (TorrentFilter(name_excluded=(value,)),)
        return (TorrentFilter(name_contains=(value,)),)
    try:
        re.compile(value)
    except (re.error, RecursionError, OverflowError):
        return ()
    return (TorrentFilter(name_regex=value),)


def _read_listed(
    key: str,
    value: str,
    excluded: bool,
    known: Mapping[str, Sequence[str]],
) -> tuple[TorrentFilter, ...]:
    """The keys that take several values, comma-separated."""
    values = split_values(value)
    if not excluded:
        choices = STATES if key == "state" else known.get(key, ())
        values = _completed(values, choices)
    if key == "tracker":
        return _read_trackers(values, excluded)
    if not values:
        return ()
    if key == "state":
        return _read_states(values, excluded)
    if key == "category":
        if excluded:
            return (TorrentFilter(categories_excluded=values),)
        return (TorrentFilter(categories=values),)
    if key == "tag":
        said = (
            TagCriterion(none_of=values)
            if excluded
            else TagCriterion(any_of=values)
        )
        return (TorrentFilter(tags=said),)
    if excluded:
        return (TorrentFilter(save_paths_excluded=values),)
    return (TorrentFilter(save_path_prefixes=values),)


def _completed(
    values: Sequence[str], choices: Sequence[str]
) -> tuple[str, ...]:
    exact = {one.casefold() for one in choices}
    found: list[str] = []
    for value in values:
        folded = value.casefold()
        if folded in exact:
            found.append(value)
            continue
        starting = [o for o in choices if o.casefold().startswith(folded)]
        found += starting or [value]
    return tuple(found)


def _read_states(
    values: Sequence[str], excluded: bool
) -> tuple[TorrentFilter, ...]:
    groups = tuple(
        group
        for group in get_args(TorrentStateGroup)
        if group in {one.casefold() for one in values}
    )
    if excluded:
        return (TorrentFilter(states_excluded=groups),) if groups else ()
    alternatives = [TorrentFilter(states=groups)] if groups else []
    if UNREGISTERED in {one.casefold() for one in values}:
        alternatives.append(TorrentFilter(unregistered=True))
    # A state nobody reports selects nothing, it does not widen the list.
    return tuple(alternatives) or (TorrentFilter(states=("unknown",)),)


def _read_trackers(
    values: Sequence[str], excluded: bool
) -> tuple[TorrentFilter, ...]:
    if not values:
        return ()
    if excluded:
        return (TorrentFilter(trackers_excluded=tuple(values)),)
    hosts = tuple(one for one in values if one.casefold() != "none")
    alternatives = [TorrentFilter(trackers=hosts)] if hosts else []
    if len(hosts) != len(values):
        alternatives.append(TorrentFilter(has_trackers=False))
    return tuple(alternatives)


def _read_bound(
    key: str, value: str, now: datetime
) -> tuple[TorrentFilter, ...]:
    value = unquoted(value)
    sign, figure = value[:1], value[1:]
    if sign not in ("<", ">") or not figure:
        return ()
    name = _BOUNDS[key][sign == "<"]
    if name is None:
        return ()
    try:
        ranges = parse_selector_ranges(now=now, **{name: figure})
    except (InvalidInputError, ValueError, OverflowError):
        return ()
    field = _FIELDS.get(key, key)
    return (replace(TorrentFilter(), **{field: ranges[field]}),)

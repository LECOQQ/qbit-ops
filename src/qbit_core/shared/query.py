"""The text search of a torrent list: words, and `key:value` filters.

A filter is named after a CLI selector and is read by the same parser into
the same `TorrentFilter`, so a search keeps what the command would select.
Words are left to `shared.search`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, NamedTuple, get_args

from qbit_core.errors import InvalidInputError
from qbit_core.shared.selection import (
    Range,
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
    #: Filters whose values start names of the library without being one:
    #: the command would take them as whole names.
    prefixed: tuple[str, ...] = ()
    #: The bounds that cross each other: no torrent can hold them all.
    impossible: tuple[str, ...] = ()

    @property
    def needs_trackers(self) -> bool:
        return any(
            one.trackers
            or one.trackers_excluded
            or one.unregistered
            or not one.swarm_seeds.is_unset
            for alternatives in self.filters
            for one in alternatives
        )

    def matches(
        self,
        torrent: Any,
        *,
        has_host: Callable[[str], bool] | None,
        unregistered: bool,
        seeds_counted: bool = False,
    ) -> bool:
        """`has_host` says whether an active tracker of the torrent is on a
        host, as the command judges it. `None` when its trackers were not
        read: no criterion about them then holds. `seeds_counted` says that
        one of them gave a count: without it, no bound on the seeds holds."""
        return all(
            any(
                _holds(torrent, one, has_host, unregistered, seeds_counted)
                for one in alternatives
            )
            for alternatives in self.filters
        )


def _holds(
    torrent: Any,
    wanted: TorrentFilter,
    has_host: Callable[[str], bool] | None,
    unregistered: bool,
    seeds_counted: bool,
) -> bool:
    if not wanted.swarm_seeds.is_unset and not seeds_counted:
        return False
    if wanted.trackers or wanted.trackers_excluded or wanted.unregistered:
        if has_host is None:
            return False
        if wanted.unregistered and not unregistered:
            return False
        if wanted.trackers and not any(map(has_host, wanted.trackers)):
            return False
        if any(map(has_host, wanted.trackers_excluded)):
            return False
    return matches_cheap_filters(torrent, wanted)


def parse_query(
    text: str,
    *,
    known: Mapping[str, Sequence[str]],
    now: datetime,
    tracker_host: Callable[[str], str],
) -> Query:
    """`known` holds the values the library has for `category`, `tag` and
    `tracker`: a value still being typed stands for those it starts, and
    `Query.prefixed` says it. A folder and an exclusion are taken whole.
    `tracker_host` reduces a tracker value as the command does, and raises
    `InvalidInputError` for one it cannot read."""
    words: list[str] = []
    filters: list[tuple[TorrentFilter, ...]] = []
    ignored: list[str] = []
    prefixed: list[str] = []
    bounds: dict[str, list[tuple[str, TorrentFilter]]] = {}
    for token in tokens(text):
        if not token.key:
            words.append(token.value)
        elif token.value:
            read = _read(token, known, now, tracker_host, prefixed)
            if read:
                filters.append(read)
                if token.key in _BOUNDS:
                    bounds.setdefault(token.key, []).append(
                        (token.text, read[0])
                    )
                if token.key == "state":
                    ignored.extend(_unknown_states(token))
            elif token.key == "tracker":
                # An address may hold a passkey: it is never said back.
                ignored.append(f"{'-' if token.excluded else ''}tracker:…")
            else:
                ignored.append(token.text)
    return Query(
        tuple(words),
        tuple(filters),
        tuple(ignored),
        tuple(prefixed),
        _crossed(bounds),
    )


def _crossed(
    bounds: Mapping[str, Sequence[tuple[str, TorrentFilter]]],
) -> tuple[str, ...]:
    """The bounds, as written, of each key that leaves no value."""
    found: list[str] = []
    for key, read in bounds.items():
        field = _FIELDS.get(key, key)
        ranges = [getattr(one, field) for _, one in read]
        lows = [one.min for one in ranges if one.min is not None]
        highs = [one.max for one in ranges if one.max is not None]
        tightest = Range(max(lows, default=None), min(highs, default=None))
        if tightest.is_impossible:
            found.extend(text for text, _ in read)
    return tuple(found)


def _unknown_states(token: Token) -> list[str]:
    """The part of a state filter that names no state, to be said."""
    values = split_values(token.value)
    if token.excluded:
        groups = get_args(TorrentStateGroup)
        unknown = [one for one in values if one.casefold() not in groups]
    else:
        unknown = [
            one
            for one in values
            if not any(state.startswith(one.casefold()) for state in STATES)
        ]
    sign = "-" if token.excluded else ""
    return [sign + written("state", *unknown)] if unknown else []


def _read(
    token: Token,
    known: Mapping[str, Sequence[str]],
    now: datetime,
    tracker_host: Callable[[str], str],
    prefixed: list[str],
) -> tuple[TorrentFilter, ...]:
    """The alternatives of one filter, none when it says nothing yet."""
    key, value, excluded = token.key, token.value, token.excluded
    if key in _BOUNDS:
        return _read_bound(key, value, now)
    if key in _BOOLEANS or key in ("name", "pattern"):
        return _read_single(key, value, excluded)
    return _read_listed(key, value, excluded, known, tracker_host, prefixed)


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
    tracker_host: Callable[[str], str],
    prefixed: list[str],
) -> tuple[TorrentFilter, ...]:
    """The keys that take several values, comma-separated."""
    values = split_values(value)
    # A folder is never completed: `/x` must not reach `/x-old`, and the
    # command stops at the path boundary.
    if not excluded and key != "folder":
        choices = STATES if key == "state" else known.get(key, ())
        whole = tuple(choices)
        if key == "tracker":
            # A host typed without its port is whole, not the start of one.
            whole += tuple(one.rsplit(":", 1)[0] for one in choices)
        values, started = _completed(values, choices, whole)
        if started:
            prefixed.append(written(key, *started))
    if key == "tracker":
        return _read_trackers(values, excluded, tracker_host)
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
    values: Sequence[str], choices: Sequence[str], whole: Sequence[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The values, each one still being typed replaced by the choices it
    starts, and those so replaced."""
    exact = {one.casefold() for one in whole}
    found: list[str] = []
    started: list[str] = []
    for value in values:
        folded = value.casefold()
        if folded in exact:
            found.append(value)
            continue
        starting = [o for o in choices if o.casefold().startswith(folded)]
        found += starting or [value]
        if starting:
            started.append(value)
    return tuple(found), tuple(started)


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
    values: Sequence[str],
    excluded: bool,
    tracker_host: Callable[[str], str],
) -> tuple[TorrentFilter, ...]:
    named = tuple(one for one in values if excluded or one.casefold() != "none")
    try:
        hosts = tuple(filter(None, map(tracker_host, named)))
    except InvalidInputError:
        return ()
    if excluded:
        return (TorrentFilter(trackers_excluded=hosts),) if hosts else ()
    alternatives = [TorrentFilter(trackers=hosts)] if hosts else []
    if len(named) != len(values):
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

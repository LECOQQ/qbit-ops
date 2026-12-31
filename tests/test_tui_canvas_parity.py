"""The canvas reads filters and tags as the command line does."""

from __future__ import annotations

import re
from datetime import datetime
from itertools import product
from typing import Any

import pytest
import typer

from qbit_core.features.torrents import select_torrents
from qbit_core.features.trackers import normalize_tracker_host
from qbit_core.shared.query import Query, parse_query, quoted
from qbit_core.shared.selection import TorrentFilter, matches_cheap_filters
from qbit_ops.cli.selector_options import build_filter_from_options
from qbit_ops.cli.validation import validate_tag_names
from tests.canvas_library import library_client, screen, shell_on, torrent, wait
from tests.test_tui_canvas_actions import _keys

_NOW = datetime(2026, 1, 15, 12, 0).astimezone()

_RATIOS = ("0", "1", " 1.5 ", "2", "-1", "1 5", "nan", "inf", "x")
_SIZES = ("0", "1GB", " 2GiB ", "-1", "5 GB", "10XB", "1e400GB", "x")
_PERCENTAGES = ("0", "0.5", "10%", " 90% ", "95", "101%", "x")
_COUNTS = ("0", " 12 ", "-1", "+3", "1.5", "1 2", "x", "9" * 19)
_DURATIONS = ("0d", "1d", " 12h ", "1m 30s", "45d", "45", "-1d", "999999999d")

# (search key, option of ">", option of "<", values typed)
_BOUNDS = (
    ("ratio", "ratio_min", "ratio_max", _RATIOS),
    ("size", "size_min", "size_max", _SIZES),
    ("progress", "progress_min", "progress_max", _PERCENTAGES),
    ("sent", "uploaded_min", "uploaded_max", _SIZES),
    ("wasted", "wasted_min", None, _SIZES),
    ("seeds", "seeds_min", "seeds_max", _COUNTS),
    ("seeding", "seeded_for", None, _DURATIONS),
    ("added", "older_than", "newer_than", _DURATIONS),
    ("finished", "completed_before", "completed_within", _DURATIONS),
    ("active", "inactive_for", "active_within", _DURATIONS),
)


def _read(text: str) -> Query:
    """A search, read with what the canvas reads it with."""
    return parse_query(
        text, known={}, now=_NOW, tracker_host=normalize_tracker_host
    )


def _command(**options: Any) -> TorrentFilter | None:
    """What the options select, or `None` when the command refuses them."""
    try:
        return build_filter_from_options(**options, now=_NOW)
    except (ValueError, typer.Exit):
        return None


@pytest.mark.parametrize(
    ("key", "above", "below", "values"),
    _BOUNDS,
    ids=[bound[0] for bound in _BOUNDS],
)
def test_the_search_reads_a_bound_as_the_option_does(
    key: str, above: str, below: str | None, values: tuple[str, ...]
) -> None:
    for (sign, option), typed in product(((">", above), ("<", below)), values):
        if option is None:
            continue
        built = _command(**{option: typed})

        query = _read(f"{key}:{sign}{quoted(typed)}")

        if built is None:
            assert query.ignored and not query.filters, (sign, typed)
        else:
            assert query.filters == ((built,),), (sign, typed)
            assert not query.ignored, (sign, typed)


@pytest.mark.parametrize(
    ("key", "field", "at_least_ago", "within"),
    [
        ("added", "added", "older_than", "newer_than"),
        ("finished", "completed_at", "completed_before", "completed_within"),
        ("active", "last_activity", "inactive_for", "active_within"),
    ],
)
def test_a_window_of_time_is_the_one_the_options_give(
    key: str, field: str, at_least_ago: str, within: str
) -> None:
    built = _command(**{at_least_ago: "1m 30s", within: "47d 7h"})

    (above,), (below,) = _read(f'{key}:>"1m 30s" {key}:<"47d 7h"').filters

    window = getattr(built, field)
    assert window.min is not None and window.max is not None
    assert getattr(above, field).max == window.max
    assert getattr(below, field).min == window.min


_LIBRARY = [
    torrent(
        1,
        state="uploading",
        category="tv",
        tags="a, b",
        save_path="/data/tv",
        private=True,
        ratio=0.5,
        size=3 * 1024**3,
        trackers_count=1,
    ),
    torrent(
        2,
        state="stoppedUP",
        category="films",
        tags="a",
        save_path="/media",
        private=False,
        ratio=2.0,
        size=500 * 1024**2,
        trackers_count=1,
    ),
    torrent(
        3,
        state="stalledDL",
        category="",
        tags="",
        save_path="/data",
        progress=0.5,
        size=2 * 1024**3,
        trackers_count=0,
    ),
    torrent(
        4,
        state="error",
        category="tv",
        tags="b",
        save_path="/data-old",
        ratio=1.5,
        size=10 * 1024**3,
        trackers_count=1,
    ),
]

_CHOICES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("category:tv,films", {"category": ["tv", "films"]}),
    ("-category:tv", {"exclude_category": ["tv"]}),
    ("tag:a,b", {"tag": ["a", "b"]}),
    ("tag:a tag:b", {"tag_all": ["a", "b"]}),
    ("-tag:a", {"exclude_tag": ["a"]}),
    ("folder:/data", {"save_path": ["/data"]}),
    ("-folder:/data", {"exclude_save_path": ["/data"]}),
    ("name:-2", {"name_contains": ["-2"]}),
    ("-name:-2", {"exclude_name": ["-2"]}),
    ("pattern:^example-[12]", {"name_regex": "^example-[12]"}),
    ("state:seeding", {"state": ["seeding"]}),
    ("state:stalled", {"stalled": True}),
    ("state:errored", {"errored": True}),
    ("-state:stopped", {"exclude_state": ["stopped"]}),
    ("-state:stopped", {"active": True}),
    ("state:stopped", {"inactive": True}),
    ("done:yes", {"completed": True}),
    ("done:no", {"incomplete": True}),
    ("private:yes", {"private": True}),
    ("private:no", {"private": False}),
    ("tracker:none", {"no_tracker": True}),
)


def _selected(built: TorrentFilter) -> set[str]:
    return {t["name"] for t in _LIBRARY if matches_cheap_filters(t, built)}


@pytest.mark.parametrize(("text", "options"), _CHOICES)
def test_the_search_keeps_what_the_options_keep(
    text: str, options: dict[str, Any]
) -> None:
    built = _command(**options)
    assert built is not None
    expected = _selected(built)
    # A case that keeps everything or nothing would tell nothing apart.
    assert 0 < len(expected) < len(_LIBRARY)

    query = _read(text)

    assert not query.ignored
    assert expected == {
        one["name"]
        for one in _LIBRARY
        if query.matches(one, has_host=None, unregistered=False)
    }


@pytest.mark.parametrize(
    ("text", "options"),
    [
        ("state:nope", {"state": ["nope"]}),
        ("-state:nope", {"exclude_state": ["nope"]}),
        ("pattern:(", {"name_regex": "("}),
    ],
)
def test_a_choice_the_command_refuses_is_said_not_understood(
    text: str, options: dict[str, Any]
) -> None:
    assert _command(**options) is None

    assert _read(text).ignored == (text,)


def _listed(painted: str) -> set[str]:
    return {t["name"] for t in _LIBRARY if t["name"] in painted}


@pytest.mark.parametrize(
    ("text", "options"),
    [
        ("size:>1GiB ratio:<1", {"size_min": "1GiB", "ratio_max": "1"}),
        ("-state:stopped tag:b", {"active": True, "tag": ["b"]}),
    ],
)
def test_the_table_lists_what_the_command_selects(
    text: str, options: dict[str, Any]
) -> None:
    built = _command(**options)
    assert built is not None
    shell = shell_on(library_client(torrents=_LIBRARY))
    _keys(shell, "2", "/")

    shell.paste(text)
    wait(shell, 1)

    assert _listed(screen(shell)) == _selected(built)


@pytest.mark.parametrize(
    ("text", "options"),
    [
        ("seeds:<3", {"seeds_max": "3"}),
        ("seeds:>1", {"seeds_min": "1"}),
    ],
)
def test_a_bound_on_the_seeds_keeps_what_the_command_selects(
    text: str, options: dict[str, Any]
) -> None:
    """The listing counts the seeds among the peers when no tracker did."""
    # What is listed, then what the tracker counted.
    seeds = {1: (0, 0), 2: (2, 2), 3: (40, 40), 4: (0, -1), 5: (2, -1)}
    client = library_client(
        torrents=[
            torrent(number, num_complete=listed)
            for number, (listed, _) in seeds.items()
        ],
        trackers_by_hash={
            f"{number:040x}": [
                {
                    "url": "https://tracker.example/announce",
                    "status": 4 if counted < 0 else 2,
                    "num_seeds": counted,
                }
            ]
            for number, (_, counted) in seeds.items()
        },
    )
    built = _command(**options)
    assert built is not None
    selection, _ = select_torrents(client, built)
    selected = {each.name for each in selection.matched}
    assert selected and selected.isdisjoint({"example-4.iso", "example-5.iso"})
    shell = shell_on(client)
    controller = shell.stage.controller
    controller.apply_trackers(controller.collect_trackers())
    _keys(shell, "2", "/")

    shell.paste(text)
    wait(shell, 1)

    listed = set(re.findall(r"example-\d\.iso", screen(shell)))
    assert listed == selected


def test_a_bound_typed_in_the_filters_window_is_the_option_s() -> None:
    built = _command(size_min="2GiB")
    assert built is not None
    shell = shell_on(library_client(torrents=_LIBRARY))

    _keys(shell, "2", "f", "tab", "tab", *"2GiB", "enter")
    wait(shell, 1)

    assert _listed(screen(shell)) == _selected(built)


@pytest.mark.parametrize(
    "raw", [" foo , bar,,foo,  , baz ", "a b,A B,a b ", " , ,"]
)
def test_the_tags_of_an_added_torrent_are_cleaned_as_the_command_does(
    raw: str,
) -> None:
    client = library_client()
    shell = shell_on(client)
    shell.paste("magnet:?xt=urn:btih:" + "a" * 40)
    wait(shell, 1)
    _keys(shell, "down", "down", "down")

    shell.paste(raw)
    wait(shell, 1)
    _keys(shell, "enter")
    wait(shell, 1)

    (sent,) = [kw for name, _, kw in client.calls if name == "torrents_add"]
    cleaned = list(validate_tag_names([raw])) if "a" in raw else None
    assert sent["tags"] == cleaned


@pytest.mark.parametrize(
    "raw", [" foo , bar,,foo,  , baz ", "a b,A B,a b ", " , ,"]
)
def test_a_new_tag_typed_is_cleaned_and_refused_as_the_command_does(
    raw: str,
) -> None:
    client = library_client()
    shell = shell_on(client)
    _keys(shell, "2", "a", "t")
    wait(shell, 1)

    shell.paste(raw)
    wait(shell, 1)
    _keys(shell, "enter")
    wait(shell, 1)

    calls = [(name, kw) for name, _, kw in client.calls]
    sent = [kw["tags"] for name, kw in calls if name == "torrents_add_tags"]
    try:
        cleaned = [list(validate_tag_names([raw]))]
    except typer.Exit:
        cleaned = []
    assert sent == cleaned

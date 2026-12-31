from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from functools import partial
from typing import Any

import pytest

from qbit_core.features.torrents import build_torrent_filter
from qbit_core.features.trackers import (
    has_tracker_host,
    normalize_tracker_host,
)
from qbit_core.shared.query import (
    EXCLUDABLE,
    KEYS,
    Query,
    parse_query,
    tokens,
    unquoted,
    written,
)
from qbit_core.shared.selection import TorrentFilter, matches_cheap_filters
from tests.support import make_torrent

NOW = datetime(2027, 1, 10, 12, 0).astimezone()
KNOWN = {
    "category": ("films", "films/old", "music"),
    "tag": ("keep", "kept-long", "new"),
    "tracker": ("alpha.example.org", "beta.example.org:2710"),
    "folder": ("/data/a", "/data/b"),
}


def _ago(days: float) -> int:
    return int(NOW.timestamp() - days * 86_400)


def _torrent(**fields: Any) -> dict[str, Any]:
    settings = {
        "name": "example-one.iso",
        "category": "films",
        "tags": "keep, new",
        "state": "stalledUP",
        "progress": 1.0,
        "size": 5 * 1024**3,
        "ratio": 1.5,
        "uploaded": 2 * 1024**3,
        "save_path": "/data/a",
        "num_complete": 4,
        "added_on": _ago(30),
        "completion_on": _ago(20),
        "last_activity": _ago(2),
        "seeding_time": 10 * 86_400,
        "private": True,
        "total_wasted": 100 * 1024**2,
    }
    return make_torrent(**{**settings, **fields})


def _read(text: str) -> Query:
    return parse_query(
        text, known=KNOWN, now=NOW, tracker_host=normalize_tracker_host
    )


def _on(
    hosts: tuple[str, ...] | None,
) -> Callable[[str], bool] | None:
    if hosts is None:
        return None
    urls = [f"https://{host}/announce" for host in hosts]
    return partial(has_tracker_host, urls)


def _holds(
    text: str,
    torrent: dict[str, Any] | None = None,
    *,
    trackers: tuple[str, ...] | None = ("alpha.example.org",),
    unregistered: bool = False,
    seeds_counted: bool = True,
) -> bool:
    query = _read(text)
    assert not query.ignored, query.ignored
    return query.matches(
        torrent or _torrent(),
        has_host=_on(trackers),
        unregistered=unregistered,
        seeds_counted=seeds_counted,
    )


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("category:films", True),
        ("category:music", False),
        ("category:music,films", True),
        ("CATEGORY:Films", True),
        ("category:fil", True),
        ("-category:films", False),
        ("-category:music", True),
        ("tag:keep", True),
        ("tag:ke", True),
        ("-tag:ke", True),
        ("-tag:keep", False),
        ("tag:keep tag:new", True),
        ("tag:keep tag:gone", False),
        ("state:seeding,stalled", True),
        ("state:stalled", True),
        ("state:downloading", False),
        ("-state:stalled", False),
        ("size:>1GiB", True),
        ("size:<1GiB", False),
        ("size:>1GiB size:<10GiB", True),
        ("ratio:>1", True),
        ("ratio:<1", False),
        ("seeds:>3", True),
        ("seeds:<3", False),
        ("progress:>50%", True),
        ("sent:>1GiB", True),
        ("wasted:>1MiB", True),
        ("seeding:>5d", True),
        ("seeding:>50d", False),
        ("added:>7d", True),
        ("added:<7d", False),
        ("finished:>7d", True),
        ("finished:<7d", False),
        ("active:<7d", True),
        ("active:>7d", False),
        ("folder:/data/a", True),
        ("folder:/data/b", False),
        ("-folder:/data", False),
        ("private:yes", True),
        ("private:no", False),
        ("done:yes", True),
        ("done:no", False),
        ("name:ONE", True),
        ("-name:one", False),
        ("pattern:^example-", True),
        ("pattern:^one", False),
        ("tracker:alpha.example.org", True),
        ("tracker:alpha", True),
        ("tracker:beta", False),
        ("-tracker:alpha.example.org", False),
        ("tracker:none", False),
    ],
)
def test_a_filter_keeps_what_its_selector_would(text: str, kept: bool) -> None:
    assert _holds(text) is kept


def test_a_host_written_without_its_port_is_whole() -> None:
    known = {"tracker": ("beta.test:2710", "beta.test.example.org")}

    query = parse_query(
        "tracker:beta.test",
        known=known,
        now=NOW,
        tracker_host=normalize_tracker_host,
    )

    assert query.filters == ((TorrentFilter(trackers=("beta.test",)),),)


def test_a_folder_is_never_the_start_of_another_name() -> None:
    query = parse_query(
        "folder:/x",
        known={"folder": ("/x-old",)},
        now=NOW,
        tracker_host=normalize_tracker_host,
    )

    assert not query.matches(
        _torrent(save_path="/x-old"), has_host=None, unregistered=False
    )


@pytest.mark.parametrize(
    ("text", "started"),
    [
        ("category:fil", ("category:fil",)),
        ("category:films", ()),
        ("-category:fil", ()),
        ("tag:ke,new", ("tag:ke",)),
        ("tracker:alpha", ("tracker:alpha",)),
    ],
)
def test_a_value_that_only_starts_a_name_is_told(
    text: str, started: tuple[str, ...]
) -> None:
    assert _read(text).prefixed == started


def test_every_key_is_read() -> None:
    values = {"private": "yes", "done": "yes", "state": "seeding"}
    bounded = ("size", "ratio", "seeds", "progress", "sent", "wasted")
    timed = ("added", "active", "seeding", "finished")
    for key in KEYS:
        value = values.get(key, "films")
        if key in bounded:
            value = ">1"
        elif key in timed:
            value = ">1d"
        query = _read(f"{key}:{value}")

        assert query.filters and not query.ignored, key
        assert all(
            one != TorrentFilter() for found in query.filters for one in found
        ), key
    for key in EXCLUDABLE:
        assert _read(f"-{key}:{values.get(key, 'x')}").filters, key


@pytest.mark.parametrize(
    "text",
    [
        "size:10GiB",
        "size:>",
        "size:>ten",
        "ratio:<-",
        "added:>soon",
        "added:>999999999999d",
        "seeding:<5d",
        "wasted:<1GiB",
        "private:maybe",
        "pattern:(",
    ],
)
def test_what_is_not_understood_hides_nothing_and_is_told(text: str) -> None:
    query = _read(text)

    assert (query.filters, query.ignored) == ((), (text,))


def test_a_filter_still_being_typed_says_nothing() -> None:
    assert _read("category: tag:") == Query()


def test_words_are_left_to_the_search() -> None:
    query = _read('one "two words" http://x.example.org -music size:>1GiB')

    assert query.words == (
        "one",
        '"two words"',
        "http://x.example.org",
        "-music",
    )
    assert len(query.filters) == 1


def test_a_value_with_spaces_is_quoted_and_read_back() -> None:
    text = written("category", "old films")

    assert text == 'category:"old films"'
    assert [(t.key, unquoted(t.value)) for t in tokens(f"{text} x")] == [
        ("category", "old films"),
        ("", "x"),
    ]


#: Values a library may hold, that the grammar of the search must carry.
_HARD = (
    "a,b",
    "a",
    "b",
    "x, y",
    "a:b",
    "two words",
    "Case",
    "case",
    "back\\slash",
    'say "hi"',
    'a"b',
    '"',
)


@pytest.mark.parametrize("excluded", [False, True])
@pytest.mark.parametrize(
    ("key", "field", "kept", "left_out", "held"),
    [
        ("category", "category", "categories", "categories_excluded", "{}"),
        ("tag", "tags", "tags_any", "tags_excluded", "{}"),
        ("folder", "save_path", "save_paths", "save_paths_excluded", "/d/{}"),
        ("name", "name", "name_contains", "name_excluded", "{}"),
    ],
)
def test_a_written_value_keeps_what_the_command_keeps(
    key: str, field: str, kept: str, left_out: str, held: str, excluded: bool
) -> None:
    # A tag never holds a comma: the listing separates the tags with one.
    values = [v for v in _HARD if key != "tag" or "," not in v]
    library = [_torrent(**{field: held.format(value)}) for value in values]
    sign, argument = ("-", left_out) if excluded else ("", kept)
    for value in values:
        wanted = held.format(value)
        query = _read(sign + written(key, wanted))
        selector: dict[str, Any] = {argument: (wanted,)}
        command = build_torrent_filter(**selector)

        assert not query.ignored, wanted
        assert [
            query.matches(one, has_host=None, unregistered=False)
            for one in library
        ] == [matches_cheap_filters(one, command) for one in library], wanted


def test_several_written_values_are_several_values() -> None:
    query = _read('category:"a,b",films')
    library = [_torrent(category=one) for one in ("a,b", "films", "a", "b")]

    assert [
        query.matches(one, has_host=None, unregistered=False) for one in library
    ] == [True, True, False, False]


@pytest.mark.parametrize(
    ("text", "missing"),
    [
        ("ratio:<100", {"ratio": None}),
        ("size:<1TiB", {"size": None}),
        ("seeds:<100", {"num_complete": -1}),
        ("progress:<100%", {"progress": None}),
        ("done:no", {"progress": None}),
        ("sent:<1TiB", {"uploaded": None}),
        ("added:>1d", {"added_on": None}),
        ("finished:>1d", {"completion_on": -1}),
        ("active:>1d", {"last_activity": None}),
        ("private:no", {"private": None}),
        ("state:seeding", {"state": ""}),
    ],
)
def test_an_unknown_value_answers_no_bound(
    text: str, missing: dict[str, Any]
) -> None:
    torrent = _torrent(**missing)

    assert not _holds(text, torrent)


@pytest.mark.parametrize(
    ("text", "ignored"),
    [
        ("state:nonsense", ("state:nonsense",)),
        ("state:seeding,stalld", ("state:stalld",)),
        ("-state:nonsense", ("-state:nonsense",)),
        ("-state:stalled,unregistered", ("-state:unregistered",)),
        ("state:stalled,unregistered", ()),
    ],
)
def test_a_state_that_does_not_exist_is_said(
    text: str, ignored: tuple[str, ...]
) -> None:
    assert _read(text).ignored == ignored


@pytest.mark.parametrize(
    ("text", "crossed"),
    [
        ("size:>10GiB size:<1GiB", ("size:>10GiB", "size:<1GiB")),
        ("ratio:>2 ratio:<1", ("ratio:>2", "ratio:<1")),
        ("seeds:>5 seeds:<1", ("seeds:>5", "seeds:<1")),
        ("progress:>90% progress:<10%", ("progress:>90%", "progress:<10%")),
        ("sent:>2GiB sent:<1GiB", ("sent:>2GiB", "sent:<1GiB")),
        ("added:>7d added:<2d", ("added:>7d", "added:<2d")),
        ("finished:>7d finished:<2d", ("finished:>7d", "finished:<2d")),
        ("active:>7d active:<2d", ("active:>7d", "active:<2d")),
        # The tightest of several bounds on a side is the one that counts.
        (
            "size:<20GiB size:>10GiB size:<1GiB",
            ("size:<20GiB", "size:>10GiB", "size:<1GiB"),
        ),
        ("ratio:>2 ratio:<1 size:>1GiB", ("ratio:>2", "ratio:<1")),
        ("size:>1GiB size:<10GiB", ()),
        ("size:>1GiB size:<1GiB", ()),
        ("size:>10GiB ratio:<1", ()),
        ("size:>10GiB size:<", ()),
        ("size:>10GiB size:<lots", ()),
        ("added:<7d added:>2d", ()),
        ("seeding:>5d seeding:<1d", ()),
        ("wasted:>1MiB wasted:<1KiB", ()),
    ],
)
def test_bounds_that_cross_are_said(
    text: str, crossed: tuple[str, ...]
) -> None:
    assert _read(text).impossible == crossed


def test_a_state_that_does_not_exist_never_widens_the_list() -> None:
    query = _read("state:nonsense")

    assert not query.matches(_torrent(), has_host=None, unregistered=False)


@pytest.mark.parametrize(
    "text", ["tracker:alpha", "-tracker:alpha", "state:unregistered"]
)
def test_nothing_is_said_of_trackers_that_were_not_read(text: str) -> None:
    assert not _holds(text, trackers=None, unregistered=True)


@pytest.mark.parametrize("text", ["seeds:<100", "seeds:>0"])
def test_seeds_no_tracker_counted_answer_no_bound(text: str) -> None:
    assert _holds(text)
    assert not _holds(text, seeds_counted=False)
    assert _read(text).needs_trackers


def test_unregistered_is_a_state_the_trackers_tell() -> None:
    assert _holds("state:unregistered", unregistered=True)
    assert not _holds("state:unregistered", unregistered=False)
    assert _holds("state:downloading,unregistered", unregistered=True)


def test_a_torrent_without_a_tracker_is_told_by_the_listing() -> None:
    bare = _torrent(trackers_count=0)

    assert _holds("tracker:none", bare, trackers=None)
    assert not _holds("tracker:none", _torrent(trackers_count=2))
    assert _holds("tracker:none,alpha", bare, trackers=None)

"""What two readings of a library say happened between them."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pytest

from qbit_core.features.history import (
    Bucket,
    LibraryReading,
    RecordedHistory,
    RecorderState,
    Step,
    advance,
    library_reading,
    report_history,
)
from qbit_core.features.torrents import build_torrent_filter
from qbit_core.shared.torrent_states import build_torrent_snapshot
from tests.support import make_torrent

PARIS = ZoneInfo("Europe/Paris")
NOON = datetime(2026, 3, 10, 12, 0, tzinfo=PARIS)
PASSKEY = "UNMISTAKABLE-PASSKEY"


def _hash(number: int) -> str:
    return f"{number:040x}"


def _torrent(number: int = 1, **fields: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "hash": _hash(number),
        "name": f"Torrent {number}",
        "uploaded": 0,
        "downloaded": 0,
        "added_on": int(datetime(2026, 1, 1, tzinfo=UTC).timestamp()),
        "tracker": f"https://one.example/{PASSKEY}/announce",
    }
    values.update(fields)
    return make_torrent(**values)


def _read(
    at: datetime,
    *items: dict[str, Any],
    answers: Mapping[str, bool] | None = None,
) -> LibraryReading:
    return library_reading(items, at=at, tracker_answers=answers)


def _run(*readings: LibraryReading) -> list[Step]:
    steps: list[Step] = []
    state: RecorderState | None = None
    for reading in readings:
        step = advance(state, reading, zone=PARIS)
        state = step.state
        steps.append(step)
    return steps


def _amounts(step: Step) -> list[tuple[int, int]]:
    return [(transfer.sent, transfer.received) for transfer in step.transfers]


def _after(step_at: datetime, later: timedelta) -> datetime:
    """`later` past `step_at` in elapsed time, across a clock change too."""
    return (step_at.astimezone(UTC) + later).astimezone(PARIS)


def test_an_amount_is_the_difference_between_two_readings() -> None:
    first, second = _run(
        _read(NOON, _torrent(uploaded=100, downloaded=10)),
        _read(NOON + timedelta(hours=1), _torrent(uploaded=150, downloaded=12)),
    )

    assert not first.measured
    assert first.transfers == ()
    assert second.day == date(2026, 3, 10)
    assert _amounts(second) == [(50, 2)]


def test_a_counter_that_went_back_never_gives_a_negative_amount() -> None:
    steps = _run(
        _read(NOON, _torrent(uploaded=500, downloaded=500)),
        _read(NOON + timedelta(minutes=1), _torrent(uploaded=0, downloaded=0)),
        _read(NOON + timedelta(minutes=2), _torrent(uploaded=7, downloaded=1)),
    )

    assert _amounts(steps[1]) == []
    assert _amounts(steps[2]) == [(7, 1)]


def test_a_torrent_removed_then_added_again_counts_what_it_sent_since() -> None:
    back = NOON + timedelta(minutes=2)
    again = _torrent(uploaded=30, added_on=int(back.timestamp()) - 10)

    steps = _run(
        _read(NOON, _torrent(uploaded=500)),
        _read(NOON + timedelta(minutes=1)),
        _read(back, again),
    )
    at_once = _run(_read(NOON, _torrent(uploaded=500)), _read(back, again))

    assert _amounts(steps[1]) == []
    assert _amounts(steps[2]) == [(30, 0)]
    assert _amounts(at_once[1]) == [(30, 0)]


def test_a_torrent_seen_for_the_first_time_but_added_long_ago() -> None:
    _, second = _run(
        _read(NOON),
        _read(NOON + timedelta(minutes=1), _torrent(uploaded=900)),
    )

    assert second.transfers == ()


def test_a_torrent_gone_from_the_library_is_named() -> None:
    steps = _run(
        _read(NOON, _torrent(1), _torrent(2)),
        library_reading(None, at=NOON + timedelta(minutes=1)),
        _read(NOON + timedelta(minutes=2), _torrent(1)),
        _read(NOON + timedelta(minutes=3), _torrent(1)),
    )

    assert [event.kind for event in steps[1].events] == ["instance_silent"]
    assert [(e.kind, e.subject) for e in steps[2].events] == [
        ("instance_back", ""),
        ("removed", "Torrent 2"),
    ]
    assert steps[3].events == ()


def test_a_day_whose_labels_were_let_go_is_unknown_to_a_selector() -> None:
    kept, let_go, nothing = (date(2026, 3, day) for day in (10, 11, 12))
    history = RecordedHistory(
        days={
            kept: Bucket(5, 0, {((), "linux", ()): [5, 0]}),
            let_go: Bucket(9, 0),
            nothing: Bucket(),
        }
    )

    found = report_history(
        history,
        until=nothing,
        selection=build_torrent_filter(categories=["linux"]),
    )

    assert [day.sent for day in found.days] == [5, None, 0]
    assert found.sent == 5


def test_an_unknown_counter_counts_nothing_and_keeps_the_last_one() -> None:
    steps = _run(
        _read(NOON, _torrent(uploaded=100)),
        _read(NOON + timedelta(minutes=1), _torrent(uploaded=-1)),
        _read(NOON + timedelta(minutes=2), _torrent(uploaded=130)),
    )

    assert _amounts(steps[1]) == []
    assert _amounts(steps[2]) == [(30, 0)]


def test_two_trackers_are_one_torrent_and_one_amount() -> None:
    trackers = [
        {"url": f"https://one.example/{PASSKEY}/announce"},
        {"url": f"udp://two.example:80/announce?passkey={PASSKEY}"},
        {"url": "** [DHT] **"},
    ]

    _, second = _run(
        _read(NOON, _torrent(trackers=trackers)),
        _read(
            NOON + timedelta(minutes=1),
            _torrent(uploaded=40, trackers=trackers),
        ),
    )

    (transfer,) = second.transfers
    assert transfer.sent == 40
    assert transfer.torrent.trackers == ("one.example", "two.example:80")


ONE = f"https://one.example/{PASSKEY}/announce"
TWO = f"udp://two.example:80/announce?passkey={PASSKEY}"


def _magnet(*urls: str, web_seed: str = "") -> str:
    """The link as qBittorrent writes it: every tracker, then web seeds."""
    parts = ["xt=urn:btih:" + _hash(1), "dn=Torrent%201"]
    parts += [f"tr={quote(url, safe='')}" for url in urls]
    if web_seed:
        parts.append(f"ws={web_seed}")
    return "magnet:?" + "&".join(parts)


def _hosts_of_the_last(*items: dict[str, Any]) -> tuple[str, ...]:
    """What the amount between the last two of `items` is counted under."""
    readings = [
        _read(NOON + timedelta(minutes=minute), item | {"uploaded": minute})
        for minute, item in enumerate(items)
    ]
    (transfer,) = _run(*readings)[-1].transfers
    return transfer.torrent.trackers


BOTH = _torrent(trackers=[{"url": ONE}, {"url": TWO}], magnet_uri="")
NAMES_ONE = _torrent(tracker=ONE)
NAMES_NONE = _torrent(tracker="", trackers_count=2)


@pytest.mark.parametrize(
    ("items", "hosts"),
    [
        # The listing names none: the last ones known stay.
        ((NAMES_ONE, _torrent(tracker="")), ("one.example",)),
        ((BOTH, NAMES_NONE), ("one.example", "two.example:80")),
        # It names one of those known: the others are still there.
        ((BOTH, NAMES_ONE), ("one.example", "two.example:80")),
        ((BOTH, NAMES_NONE, NAMES_ONE), ("one.example", "two.example:80")),
        # One was replaced, or removed: it is not counted for good.
        ((NAMES_ONE, _torrent(tracker=TWO)), ("two.example:80",)),
        ((BOTH, _torrent(tracker=ONE, trackers_count=1)), ("one.example",)),
        ((NAMES_ONE, _torrent(tracker="", trackers_count=0)), ()),
        ((BOTH, _torrent(trackers=[], tracker="")), ()),
    ],
)
def test_the_last_trackers_known_stand_in_for_those_not_named(
    items: tuple[dict[str, Any], ...], hosts: tuple[str, ...]
) -> None:
    assert _hosts_of_the_last(*items, items[-1]) == hosts


@pytest.mark.parametrize(
    ("magnet", "hosts"),
    [
        (_magnet(ONE, TWO), ("one.example", "two.example:80")),
        (_magnet(TWO), ("two.example:80",)),
        (_magnet(), ()),
        (
            _magnet(ONE, web_seed="https://seed.example/?a=1&tr=x.example"),
            ("one.example",),
        ),
    ],
)
def test_the_link_of_a_torrent_names_all_its_trackers(
    magnet: str, hosts: tuple[str, ...]
) -> None:
    before = _torrent(magnet_uri=_magnet(ONE), tracker=ONE)
    now = _torrent(magnet_uri=magnet, tracker="", trackers_count=len(hosts))

    assert _hosts_of_the_last(before, now) == hosts


#: A listed address that names no host.
REFUSED = f"one.example/{PASSKEY}/announce"


@pytest.mark.parametrize(
    ("magnet", "tracker", "hosts"),
    [
        (None, ONE, ("one.example",)),
        ("", ONE, ("one.example",)),
        (_magnet(), ONE, ("one.example",)),
        (_magnet(web_seed="https://seed.example/"), ONE, ("one.example",)),
        (_magnet(REFUSED, "** [DHT] **"), ONE, ("one.example",)),
        (_magnet(REFUSED, TWO), ONE, ("two.example:80",)),
        (_magnet(), TWO, ("two.example:80",)),
        (_magnet(), "", ()),
        (_magnet(), REFUSED, ()),
        (_magnet(REFUSED), "", ()),
        (_magnet(REFUSED), f"https://{PASSKEY}@/announce", ()),
    ],
)
def test_a_link_that_names_no_tracker_leaves_the_current_one(
    magnet: str | None, tracker: str, hosts: tuple[str, ...]
) -> None:
    item = _torrent(magnet_uri=magnet, tracker=tracker)

    reading = _read(NOON, item)

    assert reading.torrents is not None
    assert reading.torrents[0].trackers == hosts
    assert PASSKEY not in repr(reading)


def test_the_current_tracker_alone_does_not_drop_the_others_known() -> None:
    unnamed = _torrent(magnet_uri=_magnet(), tracker=ONE, trackers_count=2)

    assert _hosts_of_the_last(BOTH, unnamed, unnamed) == (
        "one.example",
        "two.example:80",
    )


def test_a_torrent_with_no_working_tracker_is_still_counted_on_it() -> None:
    silent = _torrent(tracker="", magnet_uri=_magnet(ONE))

    _, second = _run(
        _read(NOON, silent, answers={"one.example": True}),
        _read(
            NOON + timedelta(minutes=1),
            silent | {"uploaded": 700},
            answers={"one.example": False},
        ),
    )

    (event,) = second.events
    assert (event.kind, event.torrents) == ("tracker_silent", 1)
    (transfer,) = second.transfers
    assert (transfer.torrent.trackers, transfer.sent) == (("one.example",), 700)


def test_an_amount_goes_to_the_tracker_and_category_of_the_later_reading() -> (
    None
):
    _, second = _run(
        _read(NOON, _torrent(category="old", tags="a")),
        _read(
            NOON + timedelta(minutes=1),
            _torrent(
                uploaded=5,
                category="new",
                tags="b, c",
                tracker=f"https://two.example/announce?key={PASSKEY}",
            ),
        ),
    )

    (transfer,) = second.transfers
    assert transfer.torrent.trackers == ("two.example",)
    assert transfer.torrent.category == "new"
    assert transfer.torrent.tags == ("b", "c")


def test_no_passkey_survives_the_reduction_of_a_listing() -> None:
    link = f"https://one.example/announce/{PASSKEY}"
    reading = _read(
        NOON,
        _torrent(
            name=f"magnet:?tr=https%3A%2F%2Fone.example%2F{PASSKEY}",
            category=link,
            tags=f"ok, {link}",
            magnet_uri=f"magnet:?tr={link}",
        ),
    )

    assert PASSKEY not in repr(reading)


@pytest.mark.parametrize(
    ("name", "kept"),
    [
        ("One api_key=a1b2c3d4e5", "(link)"),
        (f"One tracker.example/{'0a1b2c3d' * 4}/announce", "(link)"),
        ("Token: The Movie (2021) 1080p", "Token: The Movie (2021) 1080p"),
    ],
)
def test_a_name_is_kept_unless_it_holds_an_announce_key(
    name: str, kept: str
) -> None:
    torrents = _read(NOON, _torrent(name=name)).torrents

    assert torrents is not None
    assert [torrent.name for torrent in torrents] == [kept]


def test_snapshots_already_built_give_the_same_reading() -> None:
    items = [_torrent(1, uploaded=5), _torrent(2, category="a")]
    snapshots = [build_torrent_snapshot(item) for item in items]

    assert library_reading(items, at=NOON, snapshots=snapshots) == _read(
        NOON, *items
    )


@pytest.mark.parametrize(
    ("minutes_before", "minutes_after", "day"),
    [
        (1, 1, 11),
        (7, 8, 11),
        (8, 7, 10),
        (15, 0, 10),
        (60, 0, 10),
        (5, 55, 11),
        (60, 6, None),
    ],
)
def test_a_short_gap_across_midnight_counts_on_the_day_that_holds_most_of_it(
    minutes_before: int, minutes_after: int, day: int | None
) -> None:
    midnight = datetime(2026, 3, 11, tzinfo=PARIS)

    _, second = _run(
        _read(midnight - timedelta(minutes=minutes_before), _torrent()),
        _read(
            midnight + timedelta(minutes=minutes_after), _torrent(uploaded=9)
        ),
    )

    assert second.day == (None if day is None else date(2026, 3, day))
    assert _amounts(second) == [(9, 0)]


def test_what_was_sent_while_nothing_was_read_belongs_to_no_day() -> None:
    _, second = _run(
        _read(NOON, _torrent()),
        _read(NOON + timedelta(days=3), _torrent(uploaded=9)),
    )

    assert second.day is None
    assert (second.since, second.until) == (
        date(2026, 3, 10),
        date(2026, 3, 13),
    )
    assert _amounts(second) == [(9, 0)]


def test_a_long_gap_inside_one_day_stays_on_that_day() -> None:
    _, second = _run(
        _read(NOON, _torrent()),
        _read(NOON + timedelta(hours=8), _torrent(uploaded=9)),
    )

    assert second.day == date(2026, 3, 10)


def test_a_clock_change_neither_loses_nor_doubles_an_amount() -> None:
    for start in (
        datetime(2026, 3, 29, 1, 59, tzinfo=PARIS),
        datetime(2026, 10, 25, 2, 59, tzinfo=PARIS),
        datetime(2026, 10, 24, 23, 59, tzinfo=PARIS),
    ):
        readings = [
            _read(
                _after(start, timedelta(minutes=step)),
                _torrent(uploaded=step),
            )
            for step in range(5)
        ]

        steps = _run(*readings)

        assert sum(sum(sent for sent, _ in _amounts(s)) for s in steps) == 4
        assert all(step.day is not None for step in steps[1:])

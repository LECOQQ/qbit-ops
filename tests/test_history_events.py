"""The dated facts two readings of a library give."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from qbit_core.features.history import LibraryReading, library_reading
from tests.test_history import NOON, _amounts, _read, _run, _torrent


def test_a_new_torrent_is_a_dated_arrival_and_counts_from_zero() -> None:
    added = NOON + timedelta(minutes=1)

    _, second = _run(
        _read(NOON),
        _read(
            NOON + timedelta(minutes=2),
            _torrent(uploaded=3, added_on=int(added.timestamp())),
        ),
    )

    (event,) = second.events
    assert (event.kind, event.subject) == ("arrived", "Torrent 1")
    assert event.at == int(added.timestamp())
    assert _amounts(second) == [(3, 0)]


@pytest.mark.parametrize(
    "offset", [-2_592_000, -3600, -10, 0, 10, 3600, 2_592_000]
)
def test_an_arrival_is_told_by_the_clock_of_the_server(offset: int) -> None:
    def added(number: int, moment: datetime, **fields: Any) -> dict[str, Any]:
        server = int(moment.timestamp()) + offset
        return _torrent(number, added_on=server, **fields)

    old = added(1, NOON - timedelta(days=1))
    new = added(2, NOON + timedelta(seconds=5), uploaded=500)

    _, second = _run(
        _read(NOON, old),
        _read(NOON + timedelta(minutes=1), old, new),
    )

    (event,) = second.events
    assert (event.kind, event.subject) == ("arrived", "Torrent 2")
    assert _amounts(second) == [(500, 0)]
    assert 0 <= event.at - NOON.timestamp() <= 60


def test_a_torrent_left_out_of_one_listing_does_not_arrive_again() -> None:
    first = _torrent(1, added_on=int((NOON - timedelta(days=2)).timestamp()))
    day = int((NOON - timedelta(days=1)).timestamp())
    later = _torrent(2, added_on=day, uploaded=900)

    *_, third = _run(
        _read(NOON, first, later),
        _read(NOON + timedelta(minutes=1), first),
        _read(NOON + timedelta(minutes=2), first, later),
    )

    assert third.events == ()
    assert _amounts(third) == []


def _added(number: int, moment: datetime, **fields: Any) -> dict[str, Any]:
    return _torrent(number, added_on=int(moment.timestamp()), **fields)


@pytest.mark.parametrize(
    "offset", [-2_592_000, -3600, 0, 60, 3600, 86_400, 2_592_000]
)
def test_a_known_torrent_left_out_does_not_arrive_again_on_any_clock(
    offset: int,
) -> None:
    ahead = timedelta(seconds=offset)
    old = _added(1, NOON - timedelta(days=2) + ahead)
    recent = _added(2, NOON - timedelta(seconds=10) + ahead, uploaded=900)

    *_, third = _run(
        _read(NOON, old, recent),
        _read(NOON + timedelta(seconds=5), old),
        _read(NOON + timedelta(seconds=10), old, recent),
    )

    assert third.events == ()
    assert _amounts(third) == []


@pytest.mark.parametrize("days", [0, 1, 30])
def test_a_clock_that_was_ahead_hides_no_later_arrival(days: int) -> None:
    ahead = timedelta(days=days)
    early = _added(1, NOON - timedelta(minutes=1) + ahead)
    old = _added(3, NOON - timedelta(days=2), uploaded=900)
    # The server clock is right again.
    new = _added(2, NOON + timedelta(seconds=5), uploaded=500)

    _, second, third, fourth = _run(
        _read(NOON, early, old),
        _read(NOON + timedelta(minutes=1), early, old, new),
        _read(NOON + timedelta(minutes=2), new),
        _read(NOON + timedelta(minutes=3), early, old, new),
    )

    (event,) = second.events
    assert (event.kind, event.subject) == ("arrived", "Torrent 2")
    assert [t.sent for t in second.transfers if t.sent] == [500]
    assert [(e.kind, e.subject) for e in third.events] == [
        ("removed", "Torrent 1"),
        ("removed", "Torrent 3"),
    ]
    assert fourth.events == ()
    assert _amounts(fourth) == []


@pytest.mark.parametrize(
    ("added", "read"),
    [
        # Closed past the date that was ahead: added after the correction,
        # before that date.
        (timedelta(hours=12), timedelta(days=3)),
        # The server a few seconds ahead of this machine once corrected.
        (timedelta(seconds=63), timedelta(seconds=60)),
    ],
)
def test_an_arrival_after_a_correction_does_not_wait_for_the_old_date(
    added: timedelta, read: timedelta
) -> None:
    early = _added(1, NOON + timedelta(days=1))

    _, second = _run(
        _read(NOON, early),
        _read(NOON + read, early, _added(2, NOON + added, uploaded=500)),
    )

    (event,) = second.events
    assert (event.kind, event.subject) == ("arrived", "Torrent 2")
    assert _amounts(second) == [(500, 0)]


def test_a_tracker_that_stops_and_resumes_is_dated_with_its_duration() -> None:
    down = {"one.example": False}
    up = {"one.example": True}
    # qBittorrent names no tracker while none of them answers.
    unnamed = _torrent(tracker="", trackers_count=1)

    steps = _run(
        _read(NOON, _torrent(), answers=up),
        _read(NOON + timedelta(minutes=1), unnamed, answers=down),
        _read(NOON + timedelta(minutes=2), unnamed, answers=down),
        _read(NOON + timedelta(minutes=3), unnamed, answers={}),
        _read(NOON + timedelta(minutes=4), _torrent(), answers=up),
    )

    assert [[event.kind for event in step.events] for step in steps] == [
        [],
        ["tracker_silent"],
        [],
        [],
        ["tracker_back"],
    ]
    silent = steps[1].events[0]
    back = steps[4].events[0]
    assert (silent.subject, silent.torrents) == ("one.example", 1)
    assert (back.seconds, back.observed) == (180, True)


def test_a_silence_that_spans_an_absence_says_so() -> None:
    steps = _run(
        _read(NOON - timedelta(minutes=1), answers={"one.example": True}),
        _read(NOON, answers={"one.example": False}),
        _read(NOON + timedelta(days=2), answers={"one.example": True}),
    )

    (back,) = steps[2].events
    assert back.seconds == 2 * 86400
    assert not back.observed


def _on_tracker(status: int, message: str = "") -> dict[str, Any]:
    url = "https://one.example/announce"
    return _torrent(trackers=[{"url": url, "status": status, "msg": message}])


@pytest.mark.parametrize("library_first", [False, True])
def test_what_failed_before_the_first_reading_is_no_event(
    library_first: bool,
) -> None:
    down, up = {"one.example": False}, {"one.example": True}
    refused = _on_tracker(4, "Unregistered torrent")
    later = [NOON + timedelta(minutes=minute) for minute in range(5)]
    # The TUI lists the library before it knows of the trackers.
    first = [_read(NOON, _torrent())] if library_first else []

    *_, seen, again, back, stopped = _run(
        *first,
        _read(later[1], refused, answers=down),
        _read(later[2], refused, answers=down),
        _read(later[3], _on_tracker(2), answers=up),
        _read(later[4], refused, answers=down),
    )

    assert seen.state.silent_trackers.keys() == {"one.example"}
    assert seen.state.unregistered == {_torrent()["hash"]}
    assert (seen.events, again.events, back.events) == ((), (), ())
    assert [event.kind for event in stopped.events] == [
        "tracker_silent",
        "unregistered",
    ]


def test_an_instance_first_read_down_is_no_event_until_it_stops() -> None:
    def down(minute: int) -> LibraryReading:
        return library_reading(None, at=NOON + timedelta(minutes=minute))

    steps = _run(
        down(0),
        down(1),
        _read(NOON + timedelta(minutes=2), _torrent()),
        down(3),
    )

    assert steps[0].state.silence is not None
    assert [[event.kind for event in step.events] for step in steps] == [
        [],
        [],
        [],
        ["instance_silent"],
    ]


@pytest.mark.parametrize("listed_first", [False, True])
def test_a_silence_found_after_an_absence_may_be_older_than_it_says(
    listed_first: bool,
) -> None:
    down, up = {"one.example": False}, {"one.example": True}
    found = NOON + timedelta(days=3)
    # What the TUI reads first when it opens: the library alone.
    opened = [_read(found, _torrent())] if listed_first else []

    *_, silent, back = _run(
        _read(NOON, _torrent(), answers=up),
        *opened,
        _read(found + timedelta(seconds=30), _torrent(), answers=down),
        _read(found + timedelta(seconds=330), _torrent(), answers=up),
    )

    assert [event.kind for event in silent.events] == ["tracker_silent"]
    (event,) = back.events
    assert (event.kind, event.seconds, event.observed) == (
        "tracker_back",
        300,
        False,
    )


def test_an_outage_found_after_an_absence_may_be_older_than_it_says() -> None:
    found = NOON + timedelta(days=3)

    *_, silent, back = _run(
        _read(NOON, _torrent()),
        library_reading(None, at=found),
        _read(found + timedelta(minutes=5), _torrent()),
    )

    assert [event.kind for event in silent.events] == ["instance_silent"]
    (event,) = back.events
    assert (event.kind, event.seconds, event.observed) == (
        "instance_back",
        300,
        False,
    )


def test_a_tracker_no_torrent_has_any_more_is_forgotten() -> None:
    up = {"one.example": True}
    others = _torrent(2, tracker="https://two.example/announce")

    steps = _run(
        _read(NOON, _torrent(), answers=up),
        _read(NOON + timedelta(days=1), _torrent()),
        _read(NOON + timedelta(days=2), others),
    )

    kept = [set(step.state.answered) for step in steps]
    assert kept == [{"one.example"}, {"one.example"}, set()]


@pytest.mark.parametrize(
    ("silent_at", "back_at", "watched"),
    [
        ((0, 172_800), 172_805, False),
        ((0, 60, 3_961, 4_021), 4_081, False),
        ((0, 60), 3_961, False),
        ((0,), 3_901, False),
        ((0,), 3_900, True),
        ((0, 3_900, 7_800), 11_700, True),
    ],
)
def test_a_silence_remembers_a_hole_however_many_readings_follow(
    silent_at: tuple[int, ...], back_at: int, watched: bool
) -> None:
    def tracker(seconds: int, answers: bool) -> LibraryReading:
        return _read(
            NOON + timedelta(seconds=seconds),
            _torrent(),
            answers={"one.example": answers},
        )

    def instance(seconds: int, answers: bool) -> LibraryReading:
        items = [_torrent()] if answers else None
        return library_reading(items, at=NOON + timedelta(seconds=seconds))

    for reading in (tracker, instance):
        silences = (reading(seconds, False) for seconds in silent_at)
        steps = _run(reading(-1, True), *silences, reading(back_at, True))

        (back,) = steps[-1].events
        assert (back.seconds, back.observed) == (back_at, watched)


@pytest.mark.parametrize(("back_at", "watched"), [(65, True), (66, False)])
def test_a_tracker_nothing_is_said_about_for_long_is_not_watched(
    back_at: int, watched: bool
) -> None:
    down = {"one.example": False}
    unknown = [
        _read(NOON + timedelta(minutes=minute), _torrent())
        for minute in (20, 40, 60)
    ]

    steps = _run(
        _read(
            NOON - timedelta(minutes=1),
            _torrent(),
            answers={"one.example": True},
        ),
        _read(NOON, _torrent(), answers=down),
        *unknown,
        _read(
            NOON + timedelta(minutes=back_at),
            _torrent(),
            answers={"one.example": True},
        ),
    )

    (back,) = steps[-1].events
    assert (back.seconds, back.observed) == (back_at * 60, watched)


def test_a_silent_instance_is_dated_and_keeps_the_counters() -> None:
    steps = _run(
        _read(NOON, _torrent(uploaded=10)),
        library_reading(None, at=NOON + timedelta(minutes=1)),
        library_reading(None, at=NOON + timedelta(minutes=2)),
        _read(NOON + timedelta(minutes=3), _torrent(uploaded=25)),
    )

    assert [event.kind for event in steps[1].events] == ["instance_silent"]
    assert steps[2].events == ()
    (back,) = steps[3].events
    assert (back.kind, back.seconds) == ("instance_back", 120)
    assert _amounts(steps[3]) == [(15, 0)]


def test_a_torrent_no_longer_registered_is_named_once() -> None:
    def item(message: str) -> dict[str, Any]:
        return _torrent(
            trackers=[
                {"url": "https://one.example/a", "status": 4, "msg": message}
            ]
        )

    steps = _run(
        _read(NOON, item("")),
        _read(NOON + timedelta(minutes=1), item("Unregistered torrent")),
        _read(NOON + timedelta(minutes=2), _torrent()),
        _read(NOON + timedelta(minutes=3), item("Unregistered torrent")),
    )

    assert [event.kind for event in steps[1].events] == ["unregistered"]
    assert steps[2].events == ()
    assert steps[3].events == ()


def _endpoint(url: str, status: int = 4) -> dict[str, Any]:
    message = "Unregistered torrent" if status == 4 else ""
    return {"url": url, "status": status, "msg": message}


_ONE = "https://one.example/UNMISTAKABLE-PASSKEY/announce"


@pytest.mark.parametrize(
    ("endpoints", "host"),
    [
        ([_endpoint(_ONE)], "one.example"),
        ([_endpoint(_ONE), _endpoint("https://one.example/b")], "one.example"),
        (
            [_endpoint(_ONE), _endpoint("https://two.example/a", status=0)],
            "one.example",
        ),
        ([_endpoint("** [DHT] **", status=2), _endpoint(_ONE)], "one.example"),
        ([_endpoint(_ONE), _endpoint("https://two.example/a")], ""),
        ([_endpoint(_ONE), _endpoint("UNMISTAKABLE-PASSKEY")], ""),
        ([_endpoint("udp://[2001:db8::1]:6969/announce")], ""),
    ],
    ids=[
        "one tracker",
        "one host twice",
        "the other disabled",
        "beside a pseudo tracker",
        "two hosts",
        "one that cannot be shown",
        "a literal address",
    ],
)
def test_a_torrent_no_longer_registered_says_its_size_and_one_host(
    endpoints: list[dict[str, Any]], host: str
) -> None:
    _, second = _run(
        _read(NOON, _torrent(size=4096, trackers=[])),
        _read(
            NOON + timedelta(minutes=1),
            _torrent(size=4096, trackers=endpoints),
        ),
    )

    (event,) = second.events
    assert (event.kind, event.host, event.size) == ("unregistered", host, 4096)
    assert "UNMISTAKABLE" not in repr(event)


def test_a_torrent_of_no_known_size_says_none() -> None:
    _, second = _run(
        _read(NOON, _torrent(size=0, trackers=[])),
        _read(
            NOON + timedelta(minutes=1),
            _torrent(size=0, trackers=[_endpoint(_ONE)]),
        ),
    )

    (event,) = second.events
    assert (event.host, event.size) == ("one.example", None)

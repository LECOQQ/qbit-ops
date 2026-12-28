"""The dated facts two readings of a library give."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from qbit_core.features.history import library_reading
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
        _read(NOON, answers={"one.example": False}),
        _read(NOON + timedelta(days=2), answers={"one.example": True}),
    )

    (back,) = steps[1].events
    assert back.seconds == 2 * 86400
    assert not back.observed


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

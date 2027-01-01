"""The history file of each instance, and the recorder that fills it."""

from __future__ import annotations

import json
import os
import weakref
from dataclasses import replace
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import pytest

from qbit_core.features import history
from qbit_core.features.history import (
    LibraryReading,
    library_reading,
    report_history,
)
from qbit_ops import history_store
from qbit_ops.history_store import (
    HistoryFileError,
    HistoryRecorder,
    HistoryWrite,
    PendingReading,
    Visit,
    history_path,
    load_history,
    note_backup,
    note_visit,
    read_backup,
    read_visit,
    recorder_for,
)
from qbit_ops.tui_preferences import (
    TuiPreferences,
    load_tui_preferences,
    misread_history_choices,
    save_tui_preferences,
    tui_preferences_path,
)
from tests.support import make_torrent

PARIS = ZoneInfo("Europe/Paris")
NOON = datetime(2026, 3, 10, 12, 0, tzinfo=PARIS)
ADDED = int(datetime(2020, 1, 1, tzinfo=PARIS).timestamp())
HOST = "http://UNMISTAKABLE-USER:UNMISTAKABLE-PASSWORD@box.example:8080"
PASSKEY = "UNMISTAKABLE-PASSKEY"
PEER = "203.0.113.77"


@pytest.fixture(autouse=True)
def _homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))


def _torrent(number: int = 1, **fields: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "hash": f"{number:040x}",
        "name": f"Torrent {number}",
        "uploaded": 0,
        "downloaded": 0,
        "added_on": ADDED,
        "tracker": f"https://one.example/{PASSKEY}/announce",
    }
    values.update(fields)
    return make_torrent(**values)


def _read(at: datetime, *items: dict[str, Any]) -> LibraryReading:
    return library_reading(items, at=at)


def _recorder(**options: Any) -> HistoryRecorder:
    return HistoryRecorder(history_path(HOST), zone=PARIS, **options)


def _sent_per_day(path: Path) -> dict[date, int]:
    history = load_history(path)
    return {day: bucket.sent for day, bucket in history.days.items()}


def _minutes(recorder: HistoryRecorder, start: datetime, count: int) -> None:
    for minute in range(count):
        recorder.observe(
            _read(
                start + timedelta(minutes=minute),
                _torrent(uploaded=10 * minute),
            )
        )


def test_the_file_is_private_and_named_without_a_credential() -> None:
    path = history_path(HOST)

    _minutes(_recorder(), NOON, 3)

    assert path.stat().st_mode & 0o777 == 0o600
    assert path == history_path("http://box.example:8080/")
    assert path != history_path("http://box.example:8081")
    assert "box" not in path.name
    assert _sent_per_day(path) == {date(2026, 3, 10): 20}


def test_no_secret_is_anywhere_in_the_whole_directory() -> None:
    link = f"https://one.example/announce?passkey={PASSKEY}"
    recorder = _recorder()
    for minute in range(3):
        item = _torrent(
            uploaded=minute,
            name=link,
            category=link,
            tags=link,
            magnet_uri=f"magnet:?tr={link}",
            trackers=[{"url": link, "status": 4, "msg": f"see {link}"}],
        )
        item["peer_ip"] = PEER
        recorder.observe(
            library_reading(
                [item],
                at=NOON + timedelta(minutes=minute),
                tracker_answers={"one.example": False},
            )
        )

    written = b"".join(
        found.read_bytes() for found in history_path(HOST).parent.iterdir()
    )

    assert b"one.example" in written
    for secret in (PASSKEY, "UNMISTAKABLE", "announce", PEER, "://"):
        assert secret.encode() not in written


@pytest.mark.parametrize("listing", ["magnet_uri", "tracker", "trackers"])
@pytest.mark.parametrize(
    ("announce", "kept"),
    [
        (f"https://{PASSKEY}@one.example/announce", ("one.example",)),
        (f"udp://one.example:80/{PASSKEY}", ("one.example:80",)),
        (f"https://[2001:db8::1]:8080/{PASSKEY}", ("2001:db8::1:8080",)),
        (f"https://one_two.example/a?x={PASSKEY}", ("one_two.example",)),
        (f"https://one.example:{PASSKEY}/announce", ()),
        (f"https://one.example;{PASSKEY}", ()),
        (f"https://one.example\\{PASSKEY}", ()),
        (PASSKEY, ()),
        (f"{PASSKEY}/announce", ()),
        (f"one.example/{PASSKEY}", ()),
    ],
)
def test_only_the_host_of_an_announce_url_reaches_the_file(
    listing: str, announce: str, kept: tuple[str, ...]
) -> None:
    link = f"magnet:?xt=urn:btih:0&tr={quote(announce, safe='')}"
    fields: dict[str, Any] = {
        "magnet_uri": {"magnet_uri": link, "tracker": ""},
        "tracker": {"tracker": announce, "trackers_count": 1},
        "trackers": {"trackers": [{"url": announce, "status": 2}]},
    }[listing]
    recorder = _recorder()
    for minute in range(2):
        recorder.observe(
            _read(
                NOON + timedelta(minutes=minute),
                _torrent(uploaded=minute, **fields),
            )
        )

    path = history_path(HOST)
    assert b"unmistakable" not in path.read_bytes().lower()
    state = load_history(path).state
    assert state is not None
    (counter,) = state.counters.values()
    assert counter.trackers == kept


def test_the_trackers_known_outlive_a_restart() -> None:
    _minutes(_recorder(), NOON, 2)
    unnamed = _torrent(uploaded=700, tracker="", trackers_count=1)

    after = _recorder()
    after.observe(_read(NOON + timedelta(minutes=2), unnamed))

    day = load_history(history_path(HOST)).days[NOON.date()]
    assert {label[0]: sent for label, (sent, _) in day.groups.items()} == {
        ("one.example",): 700
    }


def test_the_clock_of_the_server_outlives_a_restart() -> None:
    # The server runs an hour behind the machine.
    old = _torrent(1, added_on=int((NOON - timedelta(days=1)).timestamp()))
    behind = int((NOON - timedelta(hours=1)).timestamp())
    new = _torrent(2, added_on=behind, uploaded=500)
    first = _recorder()
    first.observe(_read(NOON, old))

    _recorder().observe(_read(NOON + timedelta(minutes=2), old, new))

    assert _sent_per_day(history_path(HOST)) == {NOON.date(): 500}


def test_a_date_that_was_ahead_hides_no_arrival_after_a_restart() -> None:
    # The server ran thirty days ahead when the first torrent was added.
    ahead = int((NOON + timedelta(days=30)).timestamp())
    early = _torrent(1, added_on=ahead)
    now = int((NOON + timedelta(minutes=1)).timestamp())
    new = _torrent(2, added_on=now, uploaded=500)
    _recorder().observe(_read(NOON, early))

    _recorder().observe(_read(NOON + timedelta(minutes=2), early, new))
    _recorder().observe(_read(NOON + timedelta(minutes=4), early, new))

    history = load_history(history_path(HOST))
    assert [(e.kind, e.subject) for e in history.events] == [
        ("arrived", "Torrent 2")
    ]
    assert _sent_per_day(history_path(HOST)) == {NOON.date(): 500}


def test_a_hole_in_a_silence_outlives_a_restart() -> None:
    # Up, down, closed for two days, down again, back five seconds later.
    for seconds, answers in (
        (-60, True),
        (0, False),
        (172_800, False),
        (172_805, True),
    ):
        recorder = _recorder()
        recorder.observe(
            library_reading(
                [_torrent()] if answers else None,
                at=NOON + timedelta(seconds=seconds),
                tracker_answers={"one.example": answers},
            )
        )
        recorder.close()

    events = load_history(history_path(HOST)).events
    assert {event.kind: event.observed for event in events} == {
        "instance_silent": True,
        "tracker_silent": True,
        "instance_back": False,
        "tracker_back": False,
    }


def _refused_and_silent(minute: int, silent: bool) -> LibraryReading:
    reading = replace(
        _read(NOON + timedelta(minutes=minute), _torrent()),
        tracker_answers={"one.example": not silent},
    )
    gone = {f"{1:040x}"} if silent else ()
    return replace(reading, unregistered=frozenset(gone))


@pytest.mark.parametrize("journaled", [False, True])
def test_what_failed_at_the_first_reading_outlives_a_restart(
    journaled: bool,
) -> None:
    path = history_path(HOST)
    recorder = _recorder()
    recorder.observe(library_reading(None, at=NOON))
    first = json.loads(path.read_text())["state"]
    for minute, silent in ((2, True), (4, True), (6, False)):
        if not journaled:
            recorder = _recorder()
        recorder.observe(_refused_and_silent(minute, silent))
        if minute == 4 and not journaled:
            second = json.loads(path.read_text())["state"]
            assert [len(s) for s in second["silent_trackers"].values()] == [3]
    assert load_history(path).events == []

    _recorder().observe(_refused_and_silent(8, True))

    # As an earlier qbit-ops expects them: a silence of three values, a list.
    assert (len(first["silence"]), first["unregistered"]) == (3, [])
    assert [event.kind for event in load_history(path).events] == [
        "tracker_silent",
        "unregistered",
    ]


def test_a_history_begun_by_an_earlier_version_goes_on_as_it_did() -> None:
    """That version told as events what already failed when first read."""
    path = history_path(HOST)
    _recorder().observe(_refused_and_silent(0, True))
    found = json.loads(path.read_text())
    at = int(NOON.timestamp())
    del found["state"]["untold"]
    found["events"] = [[at, "tracker_silent", "one.example", 1, None, True]]
    path.write_text(json.dumps(found))

    _recorder().observe(_refused_and_silent(30, False))

    events = load_history(path).events
    assert [(event.kind, event.seconds) for event in events] == [
        ("tracker_silent", None),
        ("tracker_back", 1800),
    ]


def test_a_refusal_after_a_file_of_an_earlier_version_is_told() -> None:
    path = history_path(HOST)
    _recorder().observe(_read(NOON, _torrent()))
    found = json.loads(path.read_text())
    del found["state"]["registered_unread"]
    path.write_text(json.dumps(found))

    _recorder().observe(_refused(2, 1))

    kinds = [event.kind for event in load_history(path).events]
    assert kinds == ["unregistered"]


@pytest.mark.parametrize(
    ("minutes", "whole"), [(15, True), (65, True), (66, False)]
)
def test_a_silence_read_on_a_schedule_has_no_hole(
    minutes: int, whole: bool
) -> None:
    started = False
    for turn, answers in enumerate((True, False, False, True)):
        recorder = _recorder()
        recorder.observe(
            library_reading(
                [_torrent()],
                at=NOON + timedelta(minutes=minutes * turn),
                tracker_answers={"one.example": answers},
            )
        )
        recorder.close()
        if turn == 1:
            state = load_history(history_path(HOST)).state
            started = state is not None and state.saw_start("one.example")

    events = load_history(history_path(HOST)).events
    assert started is whole
    assert [(event.kind, event.observed) for event in events] == [
        ("tracker_silent", True),
        ("tracker_back", whole),
    ]


def test_the_last_answer_of_a_tracker_outlives_a_restart() -> None:
    def reading(minute: int, answers: bool) -> LibraryReading:
        return library_reading(
            [_torrent()],
            at=NOON + timedelta(minutes=minute),
            tracker_answers={"one.example": answers},
        )

    # The second answer reaches the journal, not the file itself.
    recorder = _recorder()
    recorder.observe(reading(0, True))
    recorder.observe(reading(4, True))
    recorder.close()
    _recorder().observe(reading(8, False))

    state = load_history(history_path(HOST)).state
    assert state is not None
    assert state.saw_start("one.example")


def test_a_reading_is_not_written_more_than_once_a_minute() -> None:
    recorder = _recorder()
    path = history_path(HOST)
    recorder.observe(_read(NOON, _torrent()))
    recorder.observe(_read(NOON + timedelta(seconds=5), _torrent(uploaded=5)))
    early = _sent_per_day(path)

    recorder.close()

    assert early == {}
    assert _sent_per_day(path) == {date(2026, 3, 10): 5}


def test_two_recorders_of_one_instance_count_an_amount_once() -> None:
    first, second = _recorder(), _recorder()

    for minute in range(10):
        reading = _read(
            NOON + timedelta(minutes=minute), _torrent(uploaded=10 * minute)
        )
        first.observe(reading)
        second.observe(reading)
    # One of them is late: its old counters must not become the baseline.
    second.observe(_read(NOON + timedelta(minutes=3), _torrent(uploaded=30)))
    second.close()
    first.observe(_read(NOON + timedelta(minutes=10), _torrent(uploaded=100)))

    assert _sent_per_day(history_path(HOST)) == {date(2026, 3, 10): 100}


def _later(milliseconds: int) -> datetime:
    """An instant after noon, the first ones within the same second."""
    return NOON + timedelta(milliseconds=milliseconds)


def test_a_change_in_the_second_of_the_last_write_is_written() -> None:
    recorder = _recorder()
    recorder.observe(replace(_read(NOON, _torrent()), unregistered=frozenset()))

    recorder.observe(library_reading(None, at=_later(200)))
    recorder.observe(_read(_later(400), _torrent()))
    told = _read(_later(600), _torrent())
    recorder.observe(replace(told, unregistered=frozenset({f"{1:040x}"})))

    kinds = [event.kind for event in load_history(history_path(HOST)).events]
    assert kinds == ["instance_silent", "instance_back", "unregistered"]


def test_closing_writes_a_reading_of_the_second_of_the_last_write() -> None:
    recorder = _recorder()
    recorder.observe(_read(NOON, _torrent()))
    recorder.observe(_read(_later(500), _torrent(uploaded=7)))

    recorder.close()

    assert _sent(history_path(HOST)) == 7


@pytest.mark.parametrize("seen_before", [False, True])
def test_another_writer_of_the_same_second_is_not_written_over(
    seen_before: bool,
) -> None:
    first, second = _recorder(), _recorder()
    if seen_before:
        first.observe(_read(NOON, _torrent()))
    second.observe(_read(_later(120_100), _torrent(uploaded=7)))

    first.observe(_read(_later(120_900), _torrent(uploaded=7)))

    assert first.outcome is HistoryWrite.STALE


def test_a_locked_file_is_left_to_its_writer() -> None:
    recorder = _recorder()
    path = history_path(HOST)
    recorder.observe(_read(NOON, _torrent()))
    with history_store._locked(path.with_suffix(".lock")) as held:
        assert held
        recorder.observe(
            _read(NOON + timedelta(minutes=2), _torrent(uploaded=7))
        )
        busy = recorder.outcome

    recorder.close()

    assert busy is HistoryWrite.BUSY
    assert _sent_per_day(path) == {date(2026, 3, 10): 7}


def test_the_last_reading_of_a_day_is_written_before_the_next_one() -> None:
    late = datetime(2026, 3, 10, 23, 59, tzinfo=PARIS)
    recorder = _recorder()
    recorder.observe(_read(late, _torrent()))
    recorder.observe(_read(late + timedelta(seconds=55), _torrent(uploaded=8)))
    recorder.observe(_read(late + timedelta(seconds=65), _torrent(uploaded=9)))
    recorder.close()

    assert _sent_per_day(history_path(HOST)) == {
        date(2026, 3, 10): 8,
        date(2026, 3, 11): 1,
    }


def test_a_day_with_nothing_read_is_not_in_the_file() -> None:
    recorder = _recorder()
    _minutes(recorder, NOON, 2)
    _minutes(recorder, NOON + timedelta(days=2), 3)
    history = load_history(history_path(HOST))

    assert sorted(history.days) == [date(2026, 3, 10), date(2026, 3, 12)]
    assert history.days[date(2026, 3, 12)].sent == 20


@pytest.mark.parametrize("every", [15, 60])
def test_one_reading_at_a_time_all_day_leaves_nothing_without_a_day(
    every: int,
) -> None:
    path = history_path(HOST)
    # Seven minutes past, as a run that starts late, over three nights.
    start = NOON + timedelta(minutes=7)
    for run in range(72 * 60 // every):
        minutes = run * every
        recorder = _recorder()
        recorder.observe(
            _read(
                start + timedelta(minutes=minutes),
                _torrent(uploaded=10 * minutes),
            )
        )
        recorder.close()

    history = load_history(path)
    report = report_history(history, until=date(2026, 3, 13), zone=PARIS)

    assert history.away == {}
    # Read from noon only, the first day is a part of one.
    assert [day.partial for day in report.days] == [True, False, False, False]
    assert report.sent == 10 * (72 * 60 - every)
    assert abs(history.days[date(2026, 3, 11)].sent - 10 * 24 * 60) <= 600


def test_the_oldest_day_kept_is_not_taken_for_the_first_one_read() -> None:
    path = history_path(HOST)
    for turn in range(4 * 24 * 4):
        recorder = _recorder()
        at = NOON + timedelta(minutes=15 * turn)
        recorder.observe(_read(at, _torrent(uploaded=turn)))
        recorder.close()
    history = load_history(path)

    history_store._forget(history, date(2026, 3, 12), PARIS)
    kept = history_store._decode(json.loads(history_store._encode(history)))
    report = report_history(kept, until=date(2026, 3, 14), zone=PARIS)

    assert kept.first == date(2026, 3, 10)
    assert [day.day.day for day in report.days] == [12, 13, 14]
    assert not any(day.partial for day in report.days)


def test_off_writes_nothing_and_leaves_what_was_there() -> None:
    path = history_path(HOST)
    _minutes(_recorder(keep="off"), NOON, 3)
    nothing = path.parent.exists()
    _minutes(_recorder(), NOON, 3)
    before = path.read_bytes()

    _minutes(_recorder(keep="off"), NOON + timedelta(days=900), 3)

    assert not nothing
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"not json",
        b"\xff\xfe",
        b"[]",
        b"{}",
        b'{"version": "1"}',
        b'{"version": 1, "days": []}',
        b'{"version": 1, "days": {"nope": []}}',
        b"[" * 100_000,
        b'{"version": 1, "labels": [], "days": {}, "away": [], "state": null,'
        b' "names": {}, "events": [], "months": {"soon": {}}}',
        b'{"version": 1, "labels": [], "days": {}, "away": [], "state": null,'
        b' "names": {}, "months": {},'
        b' "events": [[99999999999999, "arrived", "x", 1, null, true]]}',
    ],
)
def test_a_damaged_file_is_set_aside_never_written_over(
    content: bytes,
) -> None:
    path = history_path(HOST)
    path.parent.mkdir(parents=True)
    path.write_bytes(content)

    with pytest.raises(HistoryFileError) as raised:
        load_history(path)
    recorder = _recorder()
    recorder.observe(_read(NOON, _torrent()))

    assert raised.value.reason == "damaged"
    assert recorder.outcome is HistoryWrite.RESTARTED
    assert path.with_suffix(".damaged").read_bytes() == content
    assert load_history(path).state is not None


def test_recording_goes_on_however_often_the_file_is_damaged() -> None:
    path = history_path(HOST)
    path.parent.mkdir(parents=True)
    recorder = _recorder()

    for number in range(5):
        path.write_bytes(b"damaged %d" % number)
        recorder.observe(
            _read(NOON + timedelta(minutes=2 * number), _torrent())
        )

        assert recorder.outcome is HistoryWrite.RESTARTED
        assert load_history(path).state is not None

    # The two oldest stay; the last place takes the latest.
    kept = {
        found.name.partition(".")[2]: found.read_bytes()
        for found in path.parent.glob("*.damaged*")
    }
    assert kept == {
        "damaged": b"damaged 0",
        "damaged-2": b"damaged 1",
        "damaged-3": b"damaged 4",
    }


def test_a_file_from_a_later_version_is_left_as_it_is() -> None:
    path = history_path(HOST)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": 2, "days": "new shape"}))
    before = path.read_bytes()

    with pytest.raises(HistoryFileError) as raised:
        load_history(path)
    recorder = _recorder()
    _minutes(recorder, NOON, 3)

    assert raised.value.reason == "newer"
    assert recorder.outcome is HistoryWrite.NEWER
    assert path.read_bytes() == before


def test_a_place_that_cannot_be_written_stops_nothing(tmp_path: Path) -> None:
    (tmp_path / "state").write_text("a file where the directory should be")
    recorder = _recorder()

    _minutes(recorder, NOON, 3)

    assert recorder.outcome is HistoryWrite.UNWRITABLE


@pytest.mark.parametrize(
    "failure",
    ["disk full", "read-only", "damaged", "newer", "unreadable", "locked"],
)
def test_a_write_that_fails_waits_the_minute_too(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = history_path(HOST)
    path.parent.mkdir(parents=True)
    path.with_suffix(".lock").touch()
    if failure == "disk full":
        monkeypatch.setattr(history_store, "write_private_text", _full)
    elif failure == "damaged":
        path.write_bytes(b"not json")
    elif failure == "newer":
        path.write_text('{"version": 2}')
    elif failure == "unreadable":
        path.mkdir()
    attempts: list[LibraryReading] = []
    apply = history_store.HistoryRecorder._apply

    def counted(recorder: HistoryRecorder, reading: LibraryReading) -> Any:
        attempts.append(reading)
        return apply(recorder, reading)

    monkeypatch.setattr(history_store.HistoryRecorder, "_apply", counted)
    recorder = _recorder()
    held = history_store._locked(path.with_suffix(".lock"))
    if failure == "locked":
        assert held.__enter__()
    if failure in ("read-only", "damaged"):
        path.parent.chmod(0o500)

    try:
        for second in range(0, 90, 2):
            # A tracker changes state at every reading: no reason to retry.
            recorder.observe(
                library_reading(
                    [_torrent(uploaded=second)],
                    at=NOON + timedelta(seconds=second),
                    tracker_answers={"one.example": second % 4 == 0},
                )
            )
        first_tries = len(attempts)
        recorder.close()
    finally:
        path.parent.chmod(0o700)
        if failure == "locked":
            held.__exit__(None, None, None)

    # One at the first reading, one a minute later, and the pending one.
    assert (first_tries, len(attempts)) == (2, 3)
    assert attempts[-1].at == NOON + timedelta(seconds=88)


def _full(*args: Any, **options: Any) -> None:
    raise OSError(28, "No space left on device")


def test_the_reading_a_failed_write_missed_is_written_on_closing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = _recorder()
    recorder.observe(_read(NOON, _torrent()))
    with monkeypatch.context() as full:
        full.setattr(history_store, "write_private_text", _full)
        recorder.observe(
            _read(NOON + timedelta(minutes=2), _torrent(uploaded=7))
        )

    recorder.close()

    assert _sent_per_day(history_path(HOST)) == {date(2026, 3, 10): 7}


def test_the_next_write_removes_what_a_cut_off_write_left() -> None:
    path = history_path(HOST)
    path.parent.mkdir(parents=True)
    left = path.parent / f".history-{path.stem}-{'0' * 32}.tmp"
    others = path.parent / f".history-{'f' * 16}-{'0' * 32}.tmp"
    left.write_text("")
    others.write_text("")
    recorder = _recorder()

    recorder.observe(_read(NOON, _torrent()))

    assert not left.exists() and others.exists()
    assert recorder.history == load_history(path)


def test_a_clock_put_back_does_not_wait_for_the_time_it_showed() -> None:
    recorder = _recorder()
    recorder.observe(_read(NOON + timedelta(days=30), _torrent()))

    recorder.observe(_read(NOON, _torrent()))
    recorder.observe(_read(NOON + timedelta(minutes=2), _torrent(uploaded=7)))

    assert _sent_per_day(history_path(HOST)) == {date(2026, 3, 10): 7}


def test_a_clock_once_ahead_does_not_stop_recording_for_good() -> None:
    _minutes(_recorder(), NOON + timedelta(days=30), 2)

    _minutes(_recorder(), NOON, 3)

    assert _sent_per_day(history_path(HOST))[date(2026, 3, 10)] == 20


def _every_day(recorder: HistoryRecorder, days: int, items: int) -> None:
    """One short session a day, everything sending."""
    for day in range(days):
        start = NOON + timedelta(days=day)
        for minute in (0, 1):
            recorder.observe(
                _read(
                    start + timedelta(minutes=minute),
                    *(
                        _torrent(number, uploaded=day * 100 + minute)
                        for number in range(items)
                    ),
                )
            )


def test_only_the_days_kept_stay() -> None:
    recorder = _recorder(keep="3months")

    _every_day(recorder, 100, 1)

    history = load_history(history_path(HOST))
    last = (NOON + timedelta(days=99)).date()
    assert min(history.days) == last - timedelta(days=91)
    assert all(until >= min(history.days) for _, until in history.away)
    # A month cannot be cut: one that began before the first day is gone.
    assert history.months
    assert all(f"{key}-01" >= str(min(history.days)) for key in history.months)


def test_per_torrent_detail_folds_by_month_and_day_totals_stay() -> None:
    _every_day(_recorder(), 70, 3)

    history = load_history(history_path(HOST))

    detailed = [day for day, bucket in history.days.items() if bucket.torrents]
    assert len(detailed) == history_store.DETAIL_DAYS
    assert all(bucket.sent for bucket in history.days.values())
    assert len(history.days) == 70
    by_torrent = [
        *(b.torrents for b in history.days.values()),
        *(b.torrents for b in history.away.values()),
        *history.months.values(),
    ]
    by_day = [*history.days.values(), *history.away.values()]
    assert sum(a[0] for part in by_torrent for a in part.values()) == sum(
        bucket.sent for bucket in by_day
    )


def test_a_size_limit_lets_detail_go_before_day_totals() -> None:
    limit = 12_000

    _every_day(_recorder(max_bytes=limit), 60, 20)

    path = history_path(HOST)
    history = load_history(path)
    assert path.stat().st_size <= limit
    assert len(history.days) == 60
    assert all(bucket.sent for bucket in history.days.values())


def test_a_size_limit_never_makes_a_partial_day_whole() -> None:
    recorder = _recorder(max_bytes=4_000)

    # Read two minutes a day: every day has something sent around it.
    for day in range(60):
        for minute in (0, 1):
            at = NOON + timedelta(days=day, minutes=minute)
            recorder.observe(_read(at, _torrent(uploaded=1000 * day + minute)))

    history = load_history(history_path(HOST))
    last = (NOON + timedelta(days=59)).date()
    report = report_history(history, until=last, zone=PARIS)
    known = [day for day in report.days if day.sent is not None]
    assert history_path(HOST).stat().st_size <= 4_000
    assert 1 < len(known) < 60
    assert history.away
    assert all(day.partial for day in known)


def test_the_choices_are_kept_beside_the_theme() -> None:
    save_tui_preferences(
        TuiPreferences(keep_history="off", history_max_megabytes=5)
    )
    save_tui_preferences(TuiPreferences("Dusk"))

    assert load_tui_preferences() == TuiPreferences("Dusk", "off", 5)
    recorder = recorder_for(HOST)
    assert (recorder.keep_days, recorder.max_bytes) == (0, 5_000_000)


def _settings(text: str) -> Path:
    path = tui_preferences_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


KEEP, LIMIT = "keep_history", "history_max_megabytes"


@pytest.mark.parametrize(
    ("text", "misread", "kept_days", "megabytes"),
    [
        ('{"keep_history": "Off"}', (), 0, 20),
        ('{"keep_history": " OFF "}', (), 0, 20),
        ('{"keep_history": "3 Years"}', (), 1096, 20),
        ('{"keep_history": null}', (), 366, 20),
        ("{}", (), 366, 20),
        ("", (), 366, 20),
        ('{"keep_history": "2years"}', (KEEP,), None, 20),
        ('{"keep_history": ""}', (KEEP,), None, 20),
        ('{"keep_history": ["off"]}', (KEEP,), None, 20),
        ('{"history_max_megabytes": true}', (LIMIT,), 366, 1024),
        ('{"history_max_megabytes": -1}', (LIMIT,), 366, 1024),
        ('{"history_max_megabytes": 0}', (LIMIT,), 366, 1024),
        ('{"history_max_megabytes": "50"}', (LIMIT,), 366, 1024),
        ('{"history_max_megabytes": 100000}', (LIMIT,), 366, 1024),
        ("broken", (KEEP, LIMIT), None, 1024),
        ("[]", (KEEP, LIMIT), None, 1024),
        ("[" * 100_000, (KEEP, LIMIT), None, 1024),
    ],
)
def test_a_choice_not_understood_costs_nothing_recorded(
    text: str, misread: tuple[str, ...], kept_days: int | None, megabytes: int
) -> None:
    _settings(text)

    recorder = recorder_for(HOST)

    assert misread_history_choices() == misread
    assert recorder.keep_days == kept_days
    assert recorder.max_bytes == megabytes * 1_000_000


@pytest.mark.parametrize(
    "text",
    ['{"keep_history": "3 yeras"}', '{"keep_history": "3years",}'],
)
def test_a_choice_not_understood_drops_nothing_by_age(text: str) -> None:
    long_ago = NOON - timedelta(days=900)
    _minutes(_recorder(keep="3years"), long_ago, 2)
    _settings(text)

    recorder = recorder_for(HOST)
    recorder.observe(_read(NOON, _torrent()))

    assert recorder.outcome is HistoryWrite.WRITTEN
    assert long_ago.date() in _sent_per_day(history_path(HOST))


def test_picking_a_theme_keeps_the_settings_that_cannot_be_read() -> None:
    text = '{"keep_history": "3years",}'
    path = _settings(text)

    assert not save_tui_preferences(TuiPreferences("Dusk"))
    assert path.read_text() == text


#: Written by the code that knew no journal.
BEFORE_JOURNAL = (
    Path(__file__).parent / "fixtures" / "history_without_journal.json"
)


def _journal() -> Path:
    return history_path(HOST).with_suffix(".journal")


def _sent(path: Path) -> int:
    history = load_history(path)
    return sum(
        bucket.sent
        for bucket in (*history.days.values(), *history.away.values())
    )


def _see(recorder: HistoryRecorder, minute: int) -> None:
    """A reading `minute` after noon, the torrent having sent ten a minute."""
    recorder.observe(
        _read(NOON + timedelta(minutes=minute), _torrent(uploaded=10 * minute))
    )


def test_a_file_written_before_the_journal_is_read_without_loss() -> None:
    path = history_path(HOST)
    path.parent.mkdir(parents=True)
    before = BEFORE_JOURNAL.read_text()
    path.write_text(before)

    history = load_history(path)

    written = json.loads(history_store._encode(history))
    # Not in that file: the oldest day it kept.
    assert written.pop("first") == "2026-01-09"
    assert written == json.loads(before)
    sent = _sent(path)
    recorder = _recorder(keep=None)
    for minute, uploaded in ((6, 1900), (7, 1950)):
        recorder.observe(
            _read(NOON + timedelta(minutes=minute), _torrent(uploaded=uploaded))
        )
    after = load_history(path)
    assert _sent(path) == sent + 150
    assert history.months == after.months
    assert history.events == after.events[: len(history.events)]
    assert history.days.keys() == after.days.keys()
    assert history.away == after.away


def test_a_file_written_before_labels_were_kept_names_what_left() -> None:
    path = history_path(HOST)
    path.parent.mkdir(parents=True)
    path.write_text(BEFORE_JOURNAL.read_text())

    _recorder(keep=None).observe(
        _read(NOON + timedelta(minutes=6), _torrent(uploaded=1800))
    )

    left = [e.subject for e in load_history(path).events if e.kind == "removed"]
    assert left == ["Torrent 2", "Torrent 3"]


@pytest.mark.parametrize("appended", [False, True])
def test_a_torrent_that_sent_nothing_is_still_named_when_it_leaves(
    appended: bool,
) -> None:
    path = history_path(HOST)
    other = _torrent(2)
    recorder = _recorder()
    recorder.observe(_read(NOON, _torrent()))
    if not appended:
        recorder = _recorder()
    recorder.observe(_read(NOON + timedelta(minutes=2), _torrent(), other))
    assert _journal().exists() is appended

    _recorder().observe(_read(NOON + timedelta(minutes=4), _torrent()))

    named = [e for e in load_history(path).events if e.kind == "removed"]
    assert [e.subject for e in named] == [other["name"]]


def test_a_write_adds_a_line_and_leaves_the_file_as_it_is() -> None:
    path = history_path(HOST)
    recorder = _recorder()
    _see(recorder, 0)
    whole = path.read_bytes()

    for minute in (1, 2, 3):
        _see(recorder, minute)

    assert path.read_bytes() == whole
    assert _journal().read_bytes().count(b"\n") == 3
    assert _journal().stat().st_mode & 0o777 == 0o600
    assert load_history(path) == recorder.history
    assert _sent(path) == 30


def _eventful_readings() -> list[LibraryReading]:
    """Arrivals, a removal, silences, a relabel and a stretch with nothing
    read, over two days.
    """

    def at(minute: int, *items: Any, **facts: Any) -> LibraryReading:
        when = NOON + timedelta(minutes=minute)
        listing = list(items) if items != (None,) else None
        unregistered = facts.pop("unregistered", None)
        reading = library_reading(listing, at=when, **facts)
        if unregistered is None:
            return reading
        return replace(reading, unregistered=frozenset(unregistered))

    new = int((NOON + timedelta(minutes=2)).timestamp())
    return [
        at(0, _torrent(1), _torrent(2)),
        at(
            1,
            _torrent(1, uploaded=5),
            _torrent(2, downloaded=7),
            tracker_answers={"one.example": False},
        ),
        at(3, None),
        at(
            4,
            _torrent(1, uploaded=9, category="films", tags="a"),
            _torrent(3, uploaded=4, added_on=new),
            tracker_answers={"one.example": True},
            unregistered=[f"{1:040x}"],
        ),
        at(5, _torrent(1, uploaded=20), _torrent(3, uploaded=6)),
        at(60 * 24, _torrent(1, uploaded=70), _torrent(3, uploaded=16)),
        at(60 * 24 + 1, _torrent(1, uploaded=75), _torrent(3, uploaded=18)),
        at(60 * 24 + 2, _torrent(1, uploaded=90), _torrent(2)),
    ]


def test_the_journal_says_what_whole_writes_would_have() -> None:
    journaled = _recorder()
    whole = HistoryRecorder(
        history_path("http://other.example"), zone=PARIS, keep="1year"
    )

    for reading in _eventful_readings():
        journaled.observe(reading)
        # A recorder that has written nothing yet writes the file whole.
        whole = HistoryRecorder(whole.path, zone=PARIS)
        whole.observe(reading)

        assert load_history(journaled.path) == load_history(whole.path)
        assert journaled.history == load_history(journaled.path)

    assert _journal().read_bytes()
    assert not whole.path.with_suffix(".journal").exists()


def _pending(reading: LibraryReading, built: list[datetime]) -> PendingReading:
    def build() -> LibraryReading:
        built.append(reading.at)
        return reading

    return PendingReading(
        at=reading.at,
        build=build,
        answered=reading.torrents is not None,
        tracker_answers=reading.tracker_answers,
        unregistered=reading.unregistered,
    )


def _files(path: Path) -> tuple[bytes, ...]:
    journal = path.with_suffix(".journal")
    return tuple(p.read_bytes() for p in (path, journal) if p.exists())


@pytest.mark.parametrize(("seconds", "builds"), [(60, 8), (20, 7)])
def test_a_reading_built_when_written_leaves_the_same_files(
    seconds: int, builds: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(history_store.secrets, "token_hex", "mark{}".format)
    at_once = HistoryRecorder(history_path("http://other.example"), zone=PARIS)
    on_write = _recorder()
    built: list[datetime] = []

    # Five readings in a day, then three in the next, `seconds` apart.
    for index, reading in enumerate(_eventful_readings()):
        day = timedelta(days=index // 5)
        at = NOON + day + timedelta(seconds=seconds * index)
        reading = replace(reading, at=at)
        at_once.observe(reading)
        on_write.observe(_pending(reading, built))

        assert _files(on_write.path) == _files(at_once.path)
        assert on_write.outcome is at_once.outcome
        assert on_write.history == at_once.history

    at_once.close()
    on_write.close()
    assert _files(on_write.path) == _files(at_once.path)
    assert len(built) == builds and built[-1] == at


def test_a_listing_is_let_go_once_written_or_replaced() -> None:
    class Listing(list[Any]):
        pass

    recorder = _recorder()
    listings = []
    for second in (0, 5, 10, 70):
        listing = Listing([_torrent(uploaded=second)])
        listings.append(weakref.ref(listing))
        at = NOON + timedelta(seconds=second)
        build = partial(library_reading, listing, at=at)
        recorder.observe(PendingReading(at, build))
        del listing, build
        held = [each() is not None for each in listings]
        # Only one not written yet is still to be read.
        assert held == [False] * (len(held) - 1) + [second in (5, 10)]


def _remembered() -> int:
    """How many answers the functions of the history keep from one listing
    to the next."""
    kept = (
        getattr(each, "cache_info", None) for each in vars(history).values()
    )
    return sum(info().currsize for info in kept if info)


@pytest.mark.parametrize("scheme", ["https://", ""])
def test_a_link_is_not_remembered_once_the_listing_is_read(
    scheme: str,
) -> None:
    library_reading([_torrent()], at=NOON)
    before = _remembered()
    address = f"two.example/{PASSKEY}-1/announce"
    url, link = f"https://{address}", scheme + address

    listing = [_torrent(tracker=url, name=f"Torrent {link}", category=link)]
    reading = library_reading(listing, at=NOON)

    assert reading.torrents is not None
    (read,) = reading.torrents
    assert (read.name, read.category) == ("(link)", "(link)")
    assert read.trackers == ("two.example",)
    assert _remembered() == before > 0


def test_recorders_of_one_reading_share_the_journal_of_the_day() -> None:
    lasting = HistoryRecorder(history_path("http://other.example"), zone=PARIS)
    path = history_path(HOST)
    whole, lines = [], 0

    for hour in range(0, 36, 3):
        reading = _read(
            NOON + timedelta(hours=hour), _torrent(uploaded=100 * hour)
        )
        lasting.observe(reading)
        alone = _recorder()
        alone.resume()
        alone.observe(reading)
        assert alone.outcome is HistoryWrite.WRITTEN
        if not _journal().exists():
            whole.append(hour)
            # As if written when it was read.
            written = reading.at.timestamp()
            os.utime(path, (written, written))
        else:
            lines += 1
        assert load_history(path) == load_history(lasting.path)

    # At noon, then at midnight: the days are counted from Paris.
    assert (whole, lines) == ([0, 12], 10)


def test_a_history_already_shown_is_not_changed_by_the_next_write() -> None:
    recorder = _recorder()
    _see(recorder, 0)
    _see(recorder, 1)
    shown = recorder.history
    assert shown is not None
    said = history_store._encode(shown)

    _see(recorder, 2)
    _see(recorder, 3)

    assert history_store._encode(shown) == said


@pytest.mark.parametrize("cut", [1, 2, 40, 200])
@pytest.mark.parametrize("next_session", [False, True])
def test_a_line_cut_off_loses_only_what_it_said(
    cut: int, next_session: bool
) -> None:
    path = history_path(HOST)
    recorder = _recorder()
    for minute in (0, 1, 2, 3):
        _see(recorder, minute)
    os.truncate(_journal(), _journal().stat().st_size - cut)

    # One byte short is the end of line alone: the line still reads.
    assert _sent(path) == (30 if cut == 1 else 20)

    if next_session:
        recorder = _recorder()
    _see(recorder, 4)
    _see(recorder, 5)

    assert recorder.outcome is HistoryWrite.WRITTEN
    assert _sent(path) == 50


@pytest.mark.parametrize(
    "line",
    [
        b"not json",
        b"\xff\xfe",
        b"[]",
        b"null",
        b'"of"',
        b"[" * 100_000,
        b'{"of": MARK}',
        b'{"of": MARK, "gone": [], "state": null}',
        b'{"of": MARK, "gone": "x", "measured": null}',
        b'{"of": MARK, "gone": [], "measured": null, "transfers": 3}',
        b'{"of": MARK, "gone": [], "measured": [1, 2, 3]}',
    ],
    ids=lambda line: line[:40].decode("ascii", "replace"),
)
def test_a_line_that_cannot_be_read_is_skipped(line: bytes) -> None:
    path = history_path(HOST)
    recorder = _recorder()
    _see(recorder, 0)
    _see(recorder, 1)
    mark = json.dumps(json.loads(path.read_text())["journal"]).encode()
    with _journal().open("ab") as journal:
        journal.write(line.replace(b"MARK", mark) + b"\n")

    _see(recorder, 2)

    assert recorder.outcome is HistoryWrite.WRITTEN
    assert _sent(path) == 20


def test_a_journal_left_by_an_older_file_is_not_counted_again() -> None:
    path = history_path(HOST)
    recorder = _recorder()
    for minute in (0, 1, 2):
        _see(recorder, minute)
    left = _journal().read_bytes()
    _see(_recorder(), 3)
    assert not _journal().exists()

    # As a write cut off between the file and its journal leaves it.
    _journal().write_bytes(left)

    assert _sent(path) == 30


def test_two_recorders_taking_turns_count_each_amount_once() -> None:
    path = history_path(HOST)
    first, second = _recorder(), _recorder()

    for minute, recorder in enumerate(
        (first, first, second, second, first, second, first)
    ):
        _see(recorder, minute)
        assert load_history(path) == recorder.history

    assert _sent(path) == 60


def test_a_full_journal_is_written_into_the_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(history_store, "JOURNAL_BYTES", 2000)
    path = history_path(HOST)
    recorder = _recorder()
    files: set[int] = set()

    for minute in range(20):
        _see(recorder, minute)
        files.add(path.stat().st_ino)
        assert history_store._size(_journal()) <= 2000

    assert len(files) > 1
    assert _sent(path) == 190


def test_the_file_and_its_journal_hold_within_the_size_limit() -> None:
    limit = 20_000
    recorder = _recorder(max_bytes=limit)
    _every_day(recorder, 60, 20)
    path = history_path(HOST)

    for minute in range(2, 40):
        recorder.observe(
            _read(
                NOON + timedelta(days=59, minutes=minute),
                *(
                    _torrent(number, uploaded=5900 + minute)
                    for number in range(20)
                ),
            )
        )
        assert path.stat().st_size + history_store._size(_journal()) <= limit


@pytest.mark.parametrize("journalled", [True, False])
def test_a_damaged_file_is_set_aside_with_its_own_journal(
    journalled: bool,
) -> None:
    path = history_path(HOST)
    recorder = _recorder()
    _see(recorder, 0)
    if journalled:
        _see(recorder, 2)
    lines = _journal().read_bytes() if journalled else None
    # Three files already aside: the last place is taken again.
    for suffix in (".damaged", ".damaged-2", ".damaged-3"):
        path.with_suffix(suffix).write_bytes(b"older")
    left = path.with_name(f"{path.stem}.damaged-3.journal")
    left.write_bytes(b"the lines of an older file")
    path.write_bytes(b"not json")

    recorder.observe(_read(NOON + timedelta(minutes=4), _torrent(uploaded=40)))

    assert recorder.outcome is HistoryWrite.RESTARTED
    assert (left.read_bytes() if left.exists() else None) == lines


def test_a_journal_that_cannot_be_read_is_not_written_over() -> None:
    path = history_path(HOST)
    _see(_recorder(), 0)
    whole = path.read_bytes()
    _journal().mkdir()

    recorder = _recorder()
    _see(recorder, 1)

    assert recorder.outcome is HistoryWrite.UNREADABLE
    assert path.read_bytes() == whole
    with pytest.raises(HistoryFileError) as found:
        load_history(path)
    assert found.value.reason == "unreadable"


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="root and Windows read a file whatever its mode",
)
def test_a_file_no_longer_readable_is_said_and_left_as_it_is() -> None:
    path = history_path(HOST)
    recorder = _recorder()
    _see(recorder, 0)
    _see(recorder, 2)
    before = path.read_bytes()
    path.chmod(0)

    try:
        # The first write of a day reads the file again to write it whole.
        recorder.observe(_read(NOON + timedelta(days=1), _torrent(uploaded=30)))
        recorder.close()
    finally:
        path.chmod(0o600)

    assert recorder.outcome is HistoryWrite.UNREADABLE
    assert path.read_bytes() == before


def _visit() -> Path:
    return history_path(HOST).with_suffix(".visit")


def test_the_visit_of_the_history_is_kept_beside_it() -> None:
    assert read_visit(HOST) is None

    note_visit(HOST, Visit(1_600_000_000, 1_650_000_000, 1_700_000_000))
    note_visit(HOST, Visit(1_800_000_000, 1_800_000_060, None))

    assert read_visit(HOST) == (1_800_000_000, 1_800_000_060, None)
    assert read_visit("http://other.example") is None
    assert _visit().stat().st_mode & 0o777 == 0o600 or os.name == "nt"


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"soon",
        b"1",
        b"1 2",
        b"1 2 3 4",
        b"1 2 soon",
        b"1.5 2 3",
        b"1 -2 3",
        b"1 2 " + b"9" * 40,
        b"\xff\xfe \xff \xfe",
        b"[" * 100_000,
    ],
)
def test_a_visit_that_is_not_three_times_is_not_known(content: bytes) -> None:
    _visit().parent.mkdir(parents=True)
    _visit().write_bytes(content)

    assert read_visit(HOST) is None


def test_a_visit_that_cannot_be_kept_stops_nothing(tmp_path: Path) -> None:
    (tmp_path / "state").write_text("a file where the folder should be")

    note_visit(HOST, Visit(events=1_800_000_000))

    assert read_visit(HOST) is None


def test_no_history_kept_means_no_visit_written() -> None:
    save_tui_preferences(TuiPreferences(keep_history="off"))

    note_visit(HOST, Visit(events=1_800_000_000))

    assert not _visit().exists()


def _refused(minute: int, number: int) -> LibraryReading:
    """`number` is no longer registered on its one tracker."""
    torrent = _torrent(
        number,
        size=4096 * number,
        trackers=[
            {
                "url": f"https://one.example/{PASSKEY}/announce",
                "status": 4,
                "msg": "Unregistered torrent",
            }
        ],
    )
    return _read(NOON + timedelta(minutes=minute), torrent)


def _hosts_and_sizes(path: Path) -> list[tuple[str, int | None]]:
    events = load_history(path).events
    return [(e.host, e.size) for e in events if e.kind == "unregistered"]


def test_the_host_and_size_of_a_refused_torrent_outlive_a_restart() -> None:
    path = history_path(HOST)
    recorder = _recorder()
    recorder.observe(_read(NOON, _torrent(1, trackers=[])))
    recorder.observe(_refused(1, 1))

    # In the journal, then in the file the next recorder writes whole.
    assert _journal().read_bytes()
    assert _hosts_and_sizes(path) == [("one.example", 4096)]
    _see(_recorder(), 2)

    assert not _journal().exists()
    assert _hosts_and_sizes(path) == [("one.example", 4096)]
    assert PASSKEY.encode() not in path.read_bytes()


def test_the_last_answer_and_what_a_refusal_left_share_a_file() -> None:
    """A file written with the last answer of each tracker alone is read and
    written again with it, beside events an earlier qbit-ops reads as before.
    """
    path = history_path(HOST)
    recorder = _recorder()
    recorder.observe(_read(NOON, _torrent(1, trackers=[])))
    for minute, answers in ((4, True), (8, False)):
        heard = {"one.example": answers}
        recorder.observe(
            replace(_refused(minute, 1), tracker_answers=heard),
        )
    recorder.close()
    _see(_recorder(), 9)

    found = json.loads(path.read_text())
    answered = int((NOON + timedelta(minutes=4)).timestamp())
    assert found["state"]["answered"] == {"one.example": answered}
    assert {len(event) for event in found["events"]} == {6}
    assert _hosts_and_sizes(path) == [("one.example", 4096)]

    del found["gone_from"]
    path.write_text(json.dumps(found))
    _see(_recorder(), 10)
    state = load_history(path).state

    assert state is not None and state.saw_start("one.example")


def _with_gone_from(gone_from: list[Any]) -> Path:
    path = history_path(HOST)
    recorder = _recorder()
    recorder.observe(_read(NOON, _torrent(1, trackers=[])))
    recorder.observe(_refused(1, 1))
    _see(_recorder(), 2)
    found = json.loads(path.read_text())
    found["gone_from"] = gone_from
    path.write_text(json.dumps(found))
    return path


@pytest.mark.parametrize(
    "host",
    [
        f"one.example/{PASSKEY}",
        "one.example\x1b[31m",
        "user@one.example",
        "a" * 300,
    ],
    ids=["a path", "a control", "a credential", "too long"],
)
def test_a_host_read_again_is_judged_like_one_written(host: str) -> None:
    path = _with_gone_from([[0, host, 4096]])

    assert _hosts_and_sizes(path) == [("", 4096)]


@pytest.mark.parametrize(
    "gone_from",
    [
        [[7, "one.example", 1]],
        [[-1, "one.example", 1]],
        [[0, 7, 1]],
        [[0, "one.example", -1]],
        [[0, "one.example", "1"]],
        [[0, "one.example"]],
        7,
    ],
)
def test_what_is_out_of_shape_beside_the_events_damages_the_file(
    gone_from: Any,
) -> None:
    path = _with_gone_from(gone_from)

    with pytest.raises(HistoryFileError) as raised:
        load_history(path)

    assert raised.value.reason == "damaged"


def test_the_last_backup_is_kept_with_the_visit() -> None:
    note_backup(HOST, 1_700_000_000)

    # A backup is no visit of the History page.
    assert read_backup(HOST) == 1_700_000_000
    assert read_visit(HOST) is None

    note_visit(HOST, Visit(1_800_000_000, None, 1_800_000_060))
    note_backup(HOST, 1_750_000_000)
    note_visit(HOST, Visit(1_800_000_001, None, 1_800_000_061))

    assert read_backup(HOST) == 1_750_000_000
    assert read_visit(HOST) == (1_800_000_001, None, 1_800_000_061)
    assert read_backup("http://other.example") is None


@pytest.mark.parametrize(
    "content",
    [
        b"1 2 3",
        b"1 2 3 4",
        b"1 2 3 backup=soon",
        b"1 2 3 backup=-4",
        b"1 2 3 backup=" + b"9" * 40,
        b"\xff\xfe \xff \xfe",
    ],
)
def test_a_backup_that_was_not_noted_is_not_known(content: bytes) -> None:
    _visit().parent.mkdir(parents=True)
    _visit().write_bytes(content)

    assert read_backup(HOST) is None

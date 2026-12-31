"""`qbit-ops report`: the recorded history, read back."""

from __future__ import annotations

import csv
import io
import json
import os
import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from qbit_core.features.history import library_reading
from qbit_core.shared.parsers import format_bytes
from qbit_ops.cli import error_boundary
from qbit_ops.cli.app import app
from qbit_ops.cli.commands import report as report_commands
from qbit_ops.config import _forget_project_env_history, load_qbit_config
from qbit_ops.history_store import HistoryRecorder, history_path
from qbit_ops.tui_preferences import (
    TuiPreferences,
    save_tui_preferences,
    tui_preferences_path,
)
from tests.support import make_config, make_torrent

runner = CliRunner()

TODAY = date(2026, 6, 20)
ONE = "https://one.example/announce?passkey=UNMISTAKABLE-PASSKEY"
TWO = "https://two.example/announce"


@pytest.fixture(autouse=True)
def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(error_boundary, "load_qbit_config", make_config)
    monkeypatch.setattr(error_boundary, "create_qbit_client", _no_client)
    monkeypatch.setattr(report_commands, "_today", lambda: TODAY)


def _no_client(*_: Any, **__: Any) -> Any:
    raise AssertionError("report contacts nothing")


def _path() -> Path:
    return history_path(make_config().host)


def _at(day: date, hour: int = 12, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute).astimezone()


def _torrent(number: int = 1, sent: int = 0, **fields: Any) -> dict[str, Any]:
    return make_torrent(
        hash=f"{number:040x}",
        name=f"Torrent {number}",
        uploaded=sent,
        downloaded=0,
        added_on=1_500_000_000,
        **{"tracker": ONE, "category": "linux", "tags": "iso", **fields},
    )


def _record(*readings: tuple[datetime, list[dict[str, Any]]]) -> None:
    recorder = HistoryRecorder(_path(), keep="3years")
    for at, items in readings:
        recorder.observe(library_reading(items, at=at))
        recorder.close()


def _session(
    day: date, before: dict[int, int], after: dict[int, int], **fields: Any
) -> list[tuple[datetime, list[dict[str, Any]]]]:
    """Two readings a minute apart: torrent numbers to bytes sent."""
    return [
        (
            _at(day, 12, minute),
            [
                _torrent(number, sent, **fields)
                for number, sent in sent_by.items()
            ],
        )
        for minute, sent_by in enumerate((before, after))
    ]


def _days_before(count: int) -> date:
    return TODAY - timedelta(days=count)


def _run(*arguments: str) -> Any:
    return runner.invoke(app, ["report", *arguments])


def _json(*arguments: str) -> dict[str, Any]:
    result = _run(*arguments, "--format", "json")
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def _rows(payload: dict[str, Any]) -> dict[str, int]:
    return {row["name"]: row["sent_bytes"] for row in payload["rows"]}


def test_each_torrent_has_what_it_sent_and_unknown_days_are_counted() -> None:
    _record(
        *_session(_days_before(9), {1: 0, 2: 0}, {1: 100, 2: 5}),
        *_session(TODAY, {1: 100, 2: 5}, {1: 130, 2: 5}),
    )

    payload = _json()

    assert _rows(payload) == {"Torrent 1": 130, "Torrent 2": 5}
    assert (payload["days_known"], payload["days_total"]) == (2, 10)
    assert payload["sent_bytes"] == 135
    assert payload["not_broken_down"]["sent_bytes"] == 0


@pytest.mark.parametrize(
    ("by", "expected"),
    [
        ("tracker", {"one.example": 40, "two.example": 40}),
        ("category", {"linux": 40}),
        ("tag", {"iso": 40, "live": 40}),
    ],
)
def test_amounts_are_broken_down_by_label(
    by: str, expected: dict[str, int]
) -> None:
    both = {
        "tags": "iso, live",
        "trackers": [{"url": ONE}, {"url": TWO}],
    }
    _record(*_session(TODAY, {1: 0}, {1: 40}, **both))

    payload = _json("--by", by)

    assert _rows(payload) == expected
    assert payload["sent_bytes"] == 40
    assert payload["by"] == by


def test_a_day_with_nothing_recorded_is_unknown_never_zero() -> None:
    _record(
        *_session(_days_before(2), {1: 0}, {1: 7}),
        *_session(TODAY, {1: 7}, {1: 7}),
    )

    days = _json("--calendar")["days"]
    table = _run("--calendar")
    written = _run("--calendar", "--format", "csv")

    assert [day["sent_bytes"] for day in days] == [7, None, 0]
    assert "unknown" in table.stdout
    cells = [row[1] for row in csv.reader(io.StringIO(written.stdout))]
    assert cells == ["sent_bytes", "7", "", "0"]


def test_a_day_read_for_a_minute_does_not_pass_for_a_whole_one() -> None:
    _record(*_session(_days_before(2), {1: 0}, {1: 7}))

    days = _json("--calendar")["days"]
    table = _run("--calendar")

    assert [day["partial"] for day in days] == [True, False, False]
    assert "at least 7 B" in table.stdout


@pytest.mark.parametrize(("ago", "partial"), [(1, True), (0, False)])
def test_the_day_the_readings_stop_is_partial_once_it_is_over(
    ago: int, partial: bool
) -> None:
    _record(
        *_session(_days_before(ago + 1), {1: 0}, {1: 1}),
        *_session(_days_before(ago), {1: 1}, {1: 2}),
    )

    days = _json("--calendar")["days"]

    assert [day["partial"] for day in days[:2]] == [True, partial]


def test_what_was_sent_while_nothing_was_read_is_shown_apart() -> None:
    _record(
        *_session(_days_before(4), {1: 0}, {1: 10}),
        *_session(TODAY, {1: 1000}, {1: 1001}),
    )

    payload = _json()
    calendar = _json("--calendar")["days"]

    assert payload["sent_bytes"] == 1001
    assert payload["while_not_recording"]["sent_bytes"] == 990
    assert _rows(payload) == {"Torrent 1": 1001}
    assert [day["sent_bytes"] for day in calendar] == [10, None, None, None, 1]
    assert [day["partial"] for day in calendar] == [
        True,
        False,
        False,
        False,
        True,
    ]


def test_since_keeps_only_what_is_known_to_be_after_it() -> None:
    _record(
        *_session(_days_before(6), {1: 0}, {1: 10}),
        *_session(_days_before(2), {1: 100}, {1: 101}),
        *_session(TODAY, {1: 201}, {1: 202}),
    )

    # The first gap may hold amounts from before; the second cannot.
    payload = _json("--since", _days_before(3).isoformat())

    assert payload["since"] == _days_before(3).isoformat()
    assert payload["sent_bytes"] == 1 + 100 + 1
    assert payload["while_not_recording"]["sent_bytes"] == 100
    # From the next day on, the second gap may hold earlier amounts too.
    late = _json("--since", _days_before(1).isoformat())
    assert late["sent_bytes"] == 1
    assert late["while_not_recording"]["sent_bytes"] == 0


def test_a_period_before_the_history_is_unknown() -> None:
    _record(*_session(TODAY, {1: 0}, {1: 7}))

    payload = _json("--since", _days_before(30).isoformat())

    assert (payload["days_known"], payload["days_total"]) == (1, 31)
    assert payload["sent_bytes"] == 7


def test_a_period_with_nothing_known_has_no_amount() -> None:
    _record(*_session(_days_before(30), {1: 0}, {1: 7}))

    payload = _json("--since", _days_before(5).isoformat())

    assert payload["days_known"] == 0
    assert payload["sent_bytes"] is None
    assert payload["received_bytes"] is None
    assert payload["rows"] == []


@pytest.mark.parametrize("view", [[], ["--calendar"], ["--by", "tracker"]])
def test_the_table_opens_on_the_recorded_days(view: list[str]) -> None:
    _record(*_session(TODAY, {1: 0}, {1: 7}))

    result = _run(*view)

    assert result.stdout.splitlines()[0] == (
        "Recorded days: 1 of 1 (2026-06-20 to 2026-06-20)"
    )


def _unwrapped(text: str) -> str:
    return "".join(text.split())


def test_the_calendar_csv_says_what_its_days_do_not_hold() -> None:
    _record(
        *_session(_days_before(2), {1: 0}, {1: 10}),
        *_session(TODAY, {1: 1010}, {1: 1010}),
    )

    result = _run("--calendar", "--format", "csv")

    days = list(csv.DictReader(io.StringIO(result.stdout)))
    assert sum(int(day["sent_bytes"] or 0) for day in days) == 10
    assert _unwrapped(format_bytes(1000)) in _unwrapped(result.stderr)


def test_the_breakdown_csv_says_what_its_rows_do_not_hold() -> None:
    _record(
        *_session(date(2026, 1, 5), {1: 0}, {1: 1000}),
        *_session(date(2026, 1, 20), {1: 1000}, {1: 3000}),
        (_at(date(2026, 4, 15)), [_torrent(1, 3000)]),
    )

    result = _run("--since", "2026-01-10", "--format", "csv")

    assert list(csv.DictReader(io.StringIO(result.stdout))) == []
    assert _unwrapped(format_bytes(2000)) in _unwrapped(result.stderr)


def test_a_csv_that_holds_everything_says_nothing_more() -> None:
    _record(*_session(TODAY, {1: 0}, {1: 7}))

    for arguments in (["--calendar"], []):
        result = _run(*arguments, "--format", "csv")

        assert (result.exit_code, result.stderr) == (0, "")


def _absences() -> list[tuple[datetime, list[dict[str, Any]]]]:
    """Every day read from 2 January to 1 February, but for two absences
    where the month starts and ends, and one across its boundary.
    """
    sent = 0
    readings: list[tuple[datetime, list[dict[str, Any]]]] = []
    for day in (2, 3):
        readings += _session(date(2026, 1, day), {1: sent}, {1: sent + 10})
        sent += 1010
    for offset in range(4, 29):
        readings += _session(date(2026, 1, offset), {1: sent}, {1: sent + 1})
        sent += 1
    sent += 2000
    readings += _session(date(2026, 1, 29), {1: sent}, {1: sent + 1})
    sent += 1 + 500
    readings += _session(date(2026, 2, 1), {1: sent}, {1: sent + 1})
    return readings


def _what_the_report_says(since: str) -> list[Any]:
    calendar = _json("--since", since, "--calendar")
    tracker = _json("--since", since, "--by", "tracker")
    torrent = _json("--since", since)
    listed = sum(row["sent_bytes"] for row in torrent["rows"])
    assert torrent["sent_bytes"] in (
        None,
        listed + torrent["not_broken_down"]["sent_bytes"],
    )
    # Which torrent sent what is the one thing a folded month may not say.
    torrent.pop("rows")
    torrent.pop("not_broken_down")
    return [calendar, tracker, torrent]


@pytest.mark.parametrize(
    "since",
    [
        "2026-01-01",
        "2026-01-02",
        "2026-01-10",
        "2026-01-29",
        "2026-01-30",
        "2026-02-01",
    ],
)
def test_a_report_says_the_same_once_old_detail_is_folded(since: str) -> None:
    readings = _absences()
    _record(*readings)
    before = _what_the_report_says(since)

    # Nothing more was sent: this reading only makes the rest old.
    last = readings[-1][1]
    _record((_at(date(2026, 4, 15)), last))

    assert _what_the_report_says(since) == before


def test_closed_every_night_a_cut_month_keeps_the_nights_after_since() -> None:
    sent = 0
    readings: list[tuple[datetime, list[dict[str, Any]]]] = []
    first = date(2026, 1, 1)
    for offset in range(90):
        day = first + timedelta(days=offset)
        readings += _session(day, {1: sent}, {1: sent + 1})
        sent += 1 + 100
    _record(*readings)

    payload = _json("--since", "2026-02-15")
    calendar = _json("--since", "2026-02-15", "--calendar")["days"]

    # 45 days are read from 15 February on, and the 44 nights between them.
    assert payload["while_not_recording"]["sent_bytes"] == 44 * 100
    assert payload["sent_bytes"] == 45 + 44 * 100
    # The night into the last day read is the last one anything is unsure of.
    assert [day["partial"] for day in calendar[:45]] == [True] * 45
    assert not any(day["partial"] for day in calendar[45:])


def test_a_month_folded_by_torrent_counts_only_when_it_is_whole() -> None:
    _record(
        *_session(date(2026, 3, 1), {1: 0}, {1: 1}),
        *_session(date(2026, 3, 20), {1: 1}, {1: 3}),
        *_session(TODAY, {1: 3}, {1: 7}),
    )

    everything = _json()
    whole = _json("--since", "2026-03-01")
    cut = _json("--since", "2026-03-10")

    assert _rows(everything) == {"Torrent 1": 7}
    assert _rows(whole) == {"Torrent 1": 7}
    # March is kept as one amount per torrent: the 20th cannot be told apart.
    assert _rows(cut) == {"Torrent 1": 4}
    assert cut["sent_bytes"] == 4 + 2 + 0
    assert cut["not_broken_down"]["sent_bytes"] == 2
    by_tracker = _json("--since", "2026-03-10", "--by", "tracker")
    assert _rows(by_tracker) == {"one.example": 6}


def _two_labels(
    day: date, before: int, after: int
) -> list[tuple[datetime, list[dict[str, Any]]]]:
    """Torrent 1, linux on one tracker, and torrent 2, without a category
    or a tag on the other, which sends twice as much.
    """
    other = {"category": "", "tags": "", "tracker": TWO}
    return [
        (
            _at(day, 12, minute),
            [_torrent(1, sent), _torrent(2, 2 * sent, **other)],
        )
        for minute, sent in enumerate((before, after))
    ]


@pytest.mark.parametrize(
    ("selectors", "rows"),
    [
        (["--category", "linux"], {"Torrent 1": 10}),
        (["--category", "uncategorized"], {"Torrent 2": 20}),
        (["--exclude-category", "linux"], {"Torrent 2": 20}),
        (["--tag", "ISO"], {"Torrent 1": 10}),
        (["--tag-all", "iso", "--tag-all", "live"], {}),
        (["--exclude-tag", "iso"], {"Torrent 2": 20}),
        (["--tracker", TWO], {"Torrent 2": 20}),
        (["--exclude-tracker", "two.example"], {"Torrent 1": 10}),
        (["--category", "linux", "--tracker", "two.example"], {}),
    ],
)
def test_a_selector_keeps_what_was_sent_under_it(
    selectors: list[str], rows: dict[str, int]
) -> None:
    _record(*_two_labels(TODAY, 0, 10))

    payload = _json(*selectors)

    assert _rows(payload) == rows
    assert payload["sent_bytes"] == sum(rows.values())
    assert payload["not_broken_down"]["sent_bytes"] == 0


def test_a_selector_holds_for_every_view_and_for_folded_months() -> None:
    _record(
        *_two_labels(_days_before(100), 0, 10),
        *_two_labels(TODAY, 10, 15),
    )

    other = ["--tracker", "two.example"]

    assert _rows(_json(*other)) == {"Torrent 2": 30}
    assert _rows(_json(*other, "--by", "category")) == {"": 30}
    days = _json(*other, "--calendar")["days"]
    assert [day["sent_bytes"] for day in (days[0], days[-1])] == [20, 10]


def _cause(output: str) -> str:
    """What the sentence about the amounts in no row gives as their cause."""
    found = re.search(r"torrent\((.*?)\):|row,(.*?):", _unwrapped(output))
    assert found, output
    return found[1] or found[2]


def test_a_torrent_moved_since_is_not_said_to_have_lost_its_detail() -> None:
    _record(
        *_session(date(2026, 1, 5), {1: 0}, {1: 500}),
        *_session(date(2026, 1, 20), {1: 500}, {1: 1500}),
        *_session(TODAY, {2: 0}, {2: 1000}, category="tv"),
        (_at(TODAY, 13), [_torrent(2, 1001, category="films")]),
    )
    # The same amount is in no row, its detail really gone or not.
    cut = ["--since", "2026-01-10"]
    moved = ["--category", "tv"]

    payload = _json(*moved)
    assert (payload["rows"], payload["sent_bytes"]) == ([], 1000)
    assert payload["not_broken_down"]["sent_bytes"] == 1000
    assert _json(*cut)["not_broken_down"]["sent_bytes"] == 1000

    causes = []
    for arguments in (moved, cut):
        table = _cause(_run(*arguments).stdout)
        assert _cause(_run(*arguments, "--format", "csv").stderr) == table
        causes.append(table)
    assert causes[0] != causes[1]


def test_a_removed_torrent_is_told_by_name_first_like_an_arrival() -> None:
    _record(
        (_at(TODAY, 12), [_torrent(1)]),
        (_at(TODAY, 13), [_torrent(2)]),
    )

    facts = _unwrapped(_run().stdout)

    assert [e["kind"] for e in _json()["events"]] == ["removed"]
    assert "Torrent1" in facts and "removedTorrent1" not in facts


def test_the_advice_names_the_instance_asked_for(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _record((_at(TODAY), [_torrent()]))
    monkeypatch.setattr(report_commands, "selected_instance", lambda: "nas")

    assert "qbit-opstui--instancenas" in _nothing_yet()


def test_facts_are_listed_with_their_dates() -> None:
    recorder = HistoryRecorder(_path())
    answers = ({"one.example": True}, {"one.example": False})
    for minute, answered in enumerate(answers):
        recorder.observe(
            library_reading(
                [_torrent()],
                at=_at(TODAY, 12, minute),
                tracker_answers=answered,
            )
        )
    recorder.close()

    payload = _json()
    table = _run()

    assert [(e["kind"], e["subject"]) for e in payload["events"]] == [
        ("tracker_silent", "one.example")
    ]
    assert datetime.fromisoformat(payload["events"][0]["at"]) == _at(
        TODAY, 12, 1
    )
    assert "one.example" in table.stdout


@pytest.mark.parametrize("output_format", ["table", "json", "jsonl", "csv"])
@pytest.mark.parametrize("view", [[], ["--calendar"], ["--by", "tracker"]])
def test_every_format_of_every_view_shows_no_secret(
    view: list[str], output_format: str
) -> None:
    _record(*_session(TODAY, {1: 0}, {1: 7}))

    result = _run(*view, "--format", output_format)

    assert result.exit_code == 0, result.output
    for secret in ("UNMISTAKABLE", "announce", "secret-password"):
        assert secret not in result.output


def test_a_name_from_a_torrent_cannot_drive_the_terminal() -> None:
    name = "a\x1b]0;owned\x07[red]b"
    _record(
        (_at(TODAY, 12, 0), [_torrent() | {"name": name}]),
        (_at(TODAY, 12, 1), [_torrent(sent=3) | {"name": name}]),
    )

    result = _run()

    assert result.exit_code == 0
    assert "\x1b]0;" not in result.stdout
    assert "[red]" in result.stdout


def _code() -> str:
    assert error_boundary.last_app_error is not None
    return error_boundary.last_app_error.code


def _nothing_yet() -> str:
    """Run on an empty history; return what it says to do, unwrapped."""
    result = _run("--format", "json")

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert (payload["days_known"], payload["rows"]) == (0, [])
    assert payload["sent_bytes"] is None
    return "".join(result.stderr.split())


def test_without_any_history_it_says_what_to_do() -> None:
    said = _nothing_yet()

    assert "`qbit-opstui`" in said
    assert "--canvas" not in said
    assert not _path().parent.exists()


def test_one_reading_measures_nothing_yet() -> None:
    _record((_at(TODAY), [_torrent()]))

    said = _nothing_yet()

    assert "tworeadings" in said
    assert "`qbit-opstui`" in said


def test_off_without_history_says_how_to_turn_it_on() -> None:
    save_tui_preferences(TuiPreferences(keep_history="off"))

    assert "tui.json" in _nothing_yet()


def test_a_setting_not_understood_is_named_beside_the_report() -> None:
    _record(*_session(TODAY, {1: 0}, {1: 7}))
    tui_preferences_path().parent.mkdir(parents=True, exist_ok=True)
    tui_preferences_path().write_text('{"history_max_megabytes": "50"}')

    result = _run("--format", "json")

    assert json.loads(result.stdout)["sent_bytes"] == 7
    assert "history_max_megabytes" in result.stderr
    assert "keep_history" not in result.stderr


def test_off_still_shows_what_was_recorded_and_says_it() -> None:
    _record(*_session(TODAY, {1: 0}, {1: 7}))
    save_tui_preferences(TuiPreferences(keep_history="off"))

    result = _run("--format", "json")

    assert result.exit_code == 0
    assert json.loads(result.stdout)["sent_bytes"] == 7
    assert result.stderr


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"not json", "history_damaged"),
        (b'{"version": 99}', "history_newer"),
    ],
)
def test_a_file_it_cannot_use_is_left_as_it_is(
    content: bytes, code: str
) -> None:
    _path().parent.mkdir(parents=True)
    _path().write_bytes(content)

    result = _run()

    assert (result.exit_code, _code()) == (1, code)
    assert _path().read_bytes() == content
    assert list(_path().parent.iterdir()) == [_path()]


@pytest.mark.parametrize(
    "arguments",
    [
        ["--since", "2026/01/01"],
        ["--since", "20260101"],
        ["--since", "2026-W01-1"],
        ["--since", "2026-02-30"],
        ["--since", "yesterday"],
        ["--since", ""],
        ["--since", "0001-01-01"],
        ["--since", "2026-06-21"],
        ["--calendar", "--by", "tag"],
    ],
)
def test_a_value_it_cannot_follow_is_refused(arguments: list[str]) -> None:
    result = _run(*arguments)

    assert (result.exit_code, _code()) == (1, "invalid_input")


def test_an_unknown_breakdown_is_a_usage_error() -> None:
    assert _run("--by", "size").exit_code == 4


_UNREADABLE_ADDRESSES = [
    "http://[x",
    "http://x]",
    "http://[not-an-ip]:8080",
    "http://a\u2100b",
    "someone:UNMISTAKABLE-userinfo@[x",
]


@pytest.mark.parametrize("host", _UNREADABLE_ADDRESSES)
def test_an_address_that_cannot_be_read_is_a_configuration_error(
    monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    monkeypatch.setattr(
        error_boundary,
        "load_qbit_config",
        lambda: replace(make_config(), host=host),
    )

    result = _run()

    assert (result.exit_code, _code()) == (4, "configuration")
    assert "QBIT_HOST" in result.stderr
    assert host not in result.output
    assert "UNMISTAKABLE" not in result.output


def test_an_address_that_cannot_be_read_leaves_the_other_instances_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in list(os.environ):
        if name.startswith("QBIT_"):
            monkeypatch.delenv(name)
    path = tmp_path / "config" / "qbit-ops" / ".env"
    path.parent.mkdir(parents=True)
    path.write_text(
        'QBIT_INSTANCES="main,box"\n'
        "QBIT_MAIN_HOST=http://[x\nQBIT_MAIN_USER=someone\n"
        "QBIT_MAIN_PASSWORD=UNMISTAKABLE-main\n"
        "QBIT_BOX_HOST=http://box.example\nQBIT_BOX_USER=someone\n"
        "QBIT_BOX_PASSWORD=UNMISTAKABLE-box\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(error_boundary, "load_qbit_config", load_qbit_config)
    _forget_project_env_history()

    result = _run("--instance", "all")
    _forget_project_env_history()

    assert result.exit_code == 1, result.output
    assert "QBIT_MAIN_HOST" in result.stderr
    assert "box" in result.stdout
    assert "[x" not in result.output
    assert "UNMISTAKABLE" not in result.output

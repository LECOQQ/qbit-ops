from __future__ import annotations

from datetime import date, timedelta

import pytest

from qbit_core.features.history import Bucket, RecordedHistory
from qbit_ops.tui.canvas.pages.history import HistoryPage
from qbit_ops.tui.canvas.pages.history_data import (
    report_of,
    sums_of,
    totals_of,
)
from qbit_ops.tui.canvas.shell import Shell
from qbit_ops.tui.data import Reading
from tests.canvas_library import library_client, screen, shell_on

_GIB = 1024**3
_TODAY = date.today()


def _ago(days: int) -> date:
    return _TODAY - timedelta(days=days)


def _recorded(**sent: int) -> RecordedHistory:
    """A history with `d<days ago>=<GiB sent>`."""
    return RecordedHistory(
        days={
            _ago(int(name[1:])): Bucket(sent=size * _GIB, received=_GIB)
            for name, size in sent.items()
        }
    )


def _shell(history: RecordedHistory) -> Shell:
    shell = shell_on(library_client())
    state = shell.stage.controller.state
    state.history = Reading(history)
    state.history_recording = True
    shell.press_key("5")
    return shell


def _page(shell: Shell) -> HistoryPage:
    assert isinstance(shell.page, HistoryPage)
    return shell.page


# -- the days ----------------------------------------------------------------


@pytest.mark.parametrize("size", [(120, 36), (160, 45), (240, 70)])
def test_a_day_nothing_read_is_not_a_day_at_zero(
    size: tuple[int, int],
) -> None:
    shell = _shell(_recorded(d1=0, d2=5))

    image = screen(shell, *size)
    rows = image.split("\n")[5:12]
    signs = "".join(row[5:] for row in rows)

    wide = max(2, min(4, (size[0] - 8) // 53)) - 1
    assert signs.count("○") == wide
    assert signs.count("·") == 362 * wide
    assert "· unknown  ○ nothing" in image


def test_the_day_chosen_says_what_it_moved() -> None:
    shell = _shell(_recorded(d0=8, d1=0))

    today = screen(shell)
    shell.press_key("left")
    yesterday = screen(shell)
    shell.press_key("left")
    before = screen(shell)

    assert "Today" in today and "Buffer gained" in today
    assert "Yesterday" in yesterday and "Buffer spent" in yesterday
    assert "Unknown: qbit-ops was not recording." in before


def test_the_arrows_go_round_the_year_and_escape_comes_back() -> None:
    shell = _shell(_recorded(d0=8))
    page = _page(shell)

    shell.press_key("right")
    assert page._chosen == _ago(364)
    shell.press_key("left")
    assert page._chosen == _TODAY
    shell.press_key("left")
    shell.press_key("escape")
    assert page._chosen == _TODAY


def test_a_day_can_be_clicked() -> None:
    shell = _shell(_recorded(d3=8))
    wanted = _ago(3)
    row = screen(shell).split("\n")[5 + wanted.weekday()]
    column = next(x for x in range(5, 120) if row[x] not in " ·○•")

    shell.press(column, 5 + wanted.weekday())

    assert _page(shell)._chosen == wanted


def test_a_history_of_nothing_says_nothing_is_known() -> None:
    shell = _shell(RecordedHistory())

    image = screen(shell)

    assert "Sent unknown" in image
    assert "Days Known 0 of 365" in image
    assert "Best Day" not in image


def test_a_partial_day_says_so() -> None:
    history = _recorded(d0=2)
    history.away[(_ago(1), _ago(0))] = Bucket(sent=_GIB, received=0)

    image = screen(_shell(history))

    assert "More moved while nothing was read." in image


@pytest.mark.parametrize(
    ("recording", "failure", "said"),
    [
        (False, None, "Keep History is off"),
        (True, "the file is damaged", "the file is damaged"),
    ],
)
def test_what_stops_the_days_is_said(
    recording: bool, failure: str | None, said: str
) -> None:
    shell = _shell(_recorded(d0=8))
    state = shell.stage.controller.state
    state.history_recording = recording
    state.history = Reading(state.history.value, failure)

    assert said in screen(shell)


def test_a_history_that_cannot_be_read_draws_no_year() -> None:
    shell = _shell(RecordedHistory())
    shell.stage.controller.state.history = Reading(None, "\x1b[2Jdamaged")

    image = screen(shell)

    assert "The history can't be read" in image
    assert "\x1b" not in image
    assert "Days Known" not in image


# -- the figures -------------------------------------------------------------


@pytest.mark.parametrize(
    "today",
    [date(2028, 2, 29), date(2028, 3, 1), date(2026, 12, 28)],
)
def test_a_year_is_365_days_leap_or_not(today: date) -> None:
    report = report_of(RecordedHistory(), today)

    assert len(report.days) == 365
    assert report.days[-1].day == today


def test_more_than_a_year_keeps_the_last_one() -> None:
    today = date(2026, 6, 1)
    history = RecordedHistory(
        days={
            today - timedelta(days=back): Bucket(sent=_GIB)
            for back in range(800)
        }
    )

    totals = totals_of(report_of(history, today))
    said = {total.name: total.value for total in totals}

    assert said["Days Known"] == "365 of 365"
    assert said["Sent"] == "365 GiB"


def test_a_single_day() -> None:
    today = date(2026, 6, 1)
    history = RecordedHistory(days={today: Bucket(sent=_GIB, received=0)})

    report = report_of(history, today)

    assert [total.value for total in totals_of(report)][2:] == [
        "1.0 GiB, Jun 1",
        "1 of 365",
    ]
    assert sums_of(report.days[-1]).lines[-1] == ("Buffer gained", "1.0 GiB")
    assert sums_of(report.days[-2]).lines == ()

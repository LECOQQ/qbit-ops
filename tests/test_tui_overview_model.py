"""The rate window, checked without a running app: a span of time whose
unmeasured slots are told apart from a measured zero.
"""

from __future__ import annotations

import pytest

from qbit_ops.tui.state import RateHistory

pytestmark = pytest.mark.tui


def test_a_fresh_window_has_measured_nothing_rather_than_measured_zero() -> (
    None
):
    history = RateHistory()

    assert history.measured == 0
    assert history.downloads == ()
    # Asked for a window, it pads with unmeasured slots rather than
    # returning a shorter one: the plot is always as wide as the panel.
    downloads, uploads = history.window(10)
    assert downloads == [None] * 10
    assert uploads == [None] * 10


def test_a_recorded_zero_counts_as_a_measurement() -> None:
    history = RateHistory()
    history.record_transfer(download=0, upload=0)

    assert history.measured == 1
    assert history.downloads == (0,)


def test_the_window_never_grows_past_its_slots() -> None:
    history = RateHistory(slots=8)
    for value in range(20):
        history.record_transfer(download=value, upload=0)

    assert history.measured == 8
    assert history.downloads[-1] == 19


def test_a_negative_reading_never_enters_the_window() -> None:
    history = RateHistory()
    history.record_transfer(download=-1, upload=-5)

    assert history.downloads == (0,)
    assert history.uploads == (0,)

"""The rate measured every second, on every page, each in the column of its
second."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from qbit_ops.tui.canvas import app as canvas_app
from qbit_ops.tui.state import TransferRates
from tests.canvas_app import SIZE, app_on, until
from tests.canvas_library import library_client

pytestmark = pytest.mark.tui

_EVERY = 0.05


async def test_the_rate_is_measured_on_every_page_whatever_the_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # One column of the graph is one second.
    assert canvas_app.SAMPLE_SECONDS == 1.0
    monkeypatch.setattr(canvas_app, "SAMPLE_SECONDS", _EVERY)
    app = app_on(library_client(), refresh_interval=3600)
    async with app.run_test(size=SIZE) as pilot:
        history = app.controller.state.rate_history
        await until(pilot, lambda: history.measured > 0)

        for page in "23451":
            await pilot.press(page)
            await pilot.pause()
            wanted = history.measured + 3
            await until(pilot, lambda n=wanted: history.measured >= n)


async def test_a_measure_keeps_its_second_when_the_next_is_asked_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No timer: each measure is asked for here.
    monkeypatch.setattr(canvas_app, "SAMPLE_SECONDS", 3600)
    app = app_on(library_client(), refresh_interval=3600)
    answers = [TransferRates(111, 222), TransferRates(333, 444)]
    monkeypatch.setattr(
        app.controller,
        "collect_transfer_rates",
        lambda still_wanted=None: answers.pop(0),
    )
    apply = app._apply_rates
    held: list[tuple[Any, ...]] = []
    monkeypatch.setattr(app, "_apply_rates", lambda *got: held.append(got))
    async with app.run_test(size=SIZE) as pilot:
        history = app.controller.state.rate_history
        app._sample(app.controller)
        await until(pilot, lambda: len(held) == 1)
        app._sample(app.controller)
        await until(pilot, lambda: len(held) == 2)
        for got in held:
            apply(*got)

        assert history.downloads == (111, 333)
        assert history.uploads == (222, 444)


async def test_a_late_measure_is_written_at_the_second_that_asked_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(canvas_app, "SAMPLE_SECONDS", _EVERY)
    app = app_on(library_client(), refresh_interval=3600)
    collect = app.controller.collect_transfer_rates
    answer = threading.Event()
    asked: list[None] = []

    def late_the_first_time(still_wanted: Any = None) -> TransferRates | None:
        asked.append(None)
        if len(asked) > 1:
            return collect(still_wanted)
        answer.wait(10)
        return TransferRates(111, 222)

    monkeypatch.setattr(
        app.controller, "collect_transfer_rates", late_the_first_time
    )
    async with app.run_test(size=SIZE) as pilot:
        history = app.controller.state.rate_history
        await until(pilot, lambda: len(history.downloads) > 3)
        answer.set()
        await until(pilot, lambda: history.measured > 0)

        assert history.downloads[:2] == (111, None)
        assert history.uploads[:2] == (222, None)

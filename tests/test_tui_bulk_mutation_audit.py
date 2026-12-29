"""Adversarial regression tests for TUI bulk-mutation safety: the frozen
plan surviving a refresh, a reordered table, and a reconciled selection;
`Ctrl+A`/`Ctrl+D` inside a text `Input`; a late worker result after
shutdown; the import boundary; and the concurrency/staleness guards
around applying a plan.

Every concurrency proof uses real `threading.Event` barriers, never a
sleep, matching `tests/test_tui_app.py`'s existing style.
"""

from __future__ import annotations

import ast
import asyncio
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import qbittorrentapi
from textual.widgets import Button, Input, Static
from textual.worker import Worker, WorkerState

import qbit_ops.tui
from qbit_core.errors import ErrorCategory, QbitConnectionError
from qbit_core.shared.execution import MutationStatus
from qbit_ops.config import ConfigError
from qbit_ops.tui.app import (
    MUTATION_WORKER_GROUP,
    HelpScreen,
    LastActionBar,
    PreviewScreen,
    QbitOpsTuiApp,
    ResultScreen,
)
from qbit_ops.tui.formatting import _format_result_text
from qbit_ops.tui.modals.preview import AimingScreen
from qbit_ops.tui.state import (
    ConnectionState,
    MutationUiResult,
    _classify_mutation_error,
)
from tests.support import (
    FakeQbitClient,
    make_torrent,
    production_python_files,
)
from tests.test_tui_app import (
    LARGE_INTERVAL,
    WAIT_TIMEOUT,
    WIDE_SIZE,
    _AnotherModal,
    _app,
    _FakeCompletedWorker,
    _goto_torrents,
    _held_event,
    _release_held_calls,  # noqa: F401  (autouse: releases every held call)
    _settle,
    asyncio_wait_for_event,
)

pytestmark = pytest.mark.tui

HASH_A = "a" * 40
HASH_B = "b" * 40


async def _select_all_and_open_preview(
    app: Any, pilot: Any, button_id: str = "actions-pause"
) -> None:
    await pilot.press("ctrl+a")
    await pilot.press("a")
    await pilot.pause()
    await pilot.click(app.screen.query_one(f"#{button_id}", Button))
    await _settle(app, pilot)
    assert isinstance(app.screen, PreviewScreen)


def _current_plan(app: Any) -> Any:
    screen = app.screen
    assert isinstance(screen, PreviewScreen)
    return screen.plan


async def _pump_until(pilot: Any, predicate: Any, limit: int = 200) -> None:
    for _ in range(limit):
        if predicate():
            return
        await pilot.pause()


def _result_text(app: Any) -> str:
    return str(app.screen.query_one("#result-content", Static).content)


async def _await_flag(
    flag: threading.Event, what: str, timeout: float = WAIT_TIMEOUT
) -> None:
    """Wait for a *positive* fact, with a deadline that can fail.

    Polling `all(worker.is_finished for worker in app.workers)` is not
    safe here: Textual empties its worker registry on shutdown, so after
    `action_quit()` that `all(...)` runs over an **empty** collection,
    is vacuously true, and returns in ~0 ms -- before an unguarded
    mutation could possibly land, letting a shutdown assertion run too
    early to observe anything.

    Waiting on a real event that the worker itself sets, with a bounded
    deadline that raises on timeout, cannot pass vacuously: either the
    fact happened, or the test fails saying which one did not.
    """
    deadline = time.monotonic() + timeout
    while not flag.is_set():
        if time.monotonic() > deadline:
            raise AssertionError(
                f"timed out after {timeout}s waiting for: {what}"
            )
        await asyncio.sleep(0.002)


class _AuthorityProbe:
    """Test seam observing the post-lock authority check and worker exit.

    Wraps `TuiController.apply_bulk_plan`, replacing its `should_proceed`
    predicate with an instrumented one. The wrapper is transparent: it
    calls the real predicate and forwards its verdict unchanged, so the
    production decision is observed, never altered -- and no permanent
    instrumentation is added to production code.

    `returned` is set from a `finally`, i.e. strictly *after* the real
    `apply_bulk_plan` (including any qBittorrent call it makes) has
    completed. Waiting on it is therefore the positive fact a shutdown
    test needs: if the guard were bypassed, the endpoint call would have
    already happened by the time the flag fires, and the zero-call
    assertion would catch it.
    """

    def __init__(self, app: Any) -> None:
        self.log: list[str] = []
        self.evaluated = threading.Event()
        self.entered = threading.Event()
        self.returned = threading.Event()
        self.verdicts: list[bool] = []
        self._original = app.controller.apply_bulk_plan
        app.controller.apply_bulk_plan = self._wrapper

    def _wrapper(
        self, plan: Any, *, should_proceed: Any = None, **kwargs: Any
    ) -> bool:
        self.entered.set()
        self.log.append("mutation-worker-entered")

        def probe() -> bool:
            verdict = True if should_proceed is None else bool(should_proceed())
            self.verdicts.append(verdict)
            self.log.append(f"authority:{str(verdict).lower()}")
            self.evaluated.set()
            return verdict

        try:
            return self._original(plan, should_proceed=probe, **kwargs)
        finally:
            self.log.append("mutation-worker-returned")
            self.returned.set()


# -- a preview aims from its own read ---------------------------------------


async def test_preview_and_apply_never_aim_from_the_kept_listing() -> None:
    """Between the last refresh and the preview, one selected torrent is
    removed, one is stopped elsewhere and one appears: the plan follows
    qBittorrent, not the listing on screen."""
    removed, stopped, running, added = (letter * 40 for letter in "abcd")
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=removed, name="Removed", state="downloading"),
            make_torrent(hash=stopped, name="Stopped", state="downloading"),
            make_torrent(hash=running, name="Running", state="downloading"),
        ]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await pilot.press("ctrl+a")
        await pilot.press("a")
        await pilot.pause()
        client.torrents = [
            make_torrent(hash=stopped, name="Stopped", state="stoppedDL"),
            make_torrent(hash=running, name="Running", state="downloading"),
            make_torrent(hash=added, name="Added", state="downloading"),
        ]
        await pilot.click(app.screen.query_one("#actions-pause", Button))
        await _settle(app, pilot)

        plan = _current_plan(app)
        assert [change.hash for change in plan.changes] == [running]
        assert {skip.hash: skip.reason for skip in plan.skipped} == {
            removed: "not_found",
            stopped: "already_stopped",
        }

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)
        assert client.paused_hashes == [[running]]


class _DeltaLosesRemovalsClient(FakeQbitClient):
    def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
        response = super().sync_maindata(rid)
        response.pop("torrents_removed", None)
        return response


async def test_a_removal_the_delta_never_reported_is_not_aimed() -> None:
    removed, running = "a" * 40, "c" * 40
    client = _DeltaLosesRemovalsClient(
        torrents=[
            make_torrent(hash=removed, name="Removed", state="downloading"),
            make_torrent(hash=running, name="Running", state="downloading"),
        ]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        client.torrents = client.torrents[1:]
        app._start_periodic_refresh()
        await _settle(app, pilot)
        # The kept library still lists it.
        assert app.controller.state.total_torrents == 2

        await _select_all_and_open_preview(app, pilot)
        plan = _current_plan(app)
        assert [change.hash for change in plan.changes] == [running]
        assert [skip.hash for skip in plan.skipped] == [removed]

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)
        assert client.paused_hashes == [[running]]


async def _click_pause_with_the_read_held(
    app: Any, pilot: Any, *, read_first: bool = False
) -> tuple[threading.Event, list[None]]:
    """Ask for a Pause preview and keep its library read in flight until
    the returned gate opens: held before qBittorrent is asked, or after it
    answered with `read_first`. The list grows by one per read asked for."""
    reading = threading.Event()
    release = _held_event()
    reads: list[None] = []
    original = app.controller.collect_aim_read

    def held(**kwargs: Any) -> Any:
        reads.append(None)
        read = original(**kwargs) if read_first else None
        reading.set()
        assert release.wait(WAIT_TIMEOUT)
        return read if read_first else original(**kwargs)

    app.controller.collect_aim_read = held
    await pilot.press("ctrl+a")
    await pilot.press("a")
    await pilot.pause()
    await pilot.click(app.screen.query_one("#actions-pause", Button))
    await asyncio_wait_for_event(reading)
    return release, reads


def _one_downloading() -> FakeQbitClient:
    return FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, state="downloading")]
    )


async def test_escape_while_aiming_gives_the_preview_up() -> None:
    app = _app(_one_downloading())

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        release, _ = await _click_pause_with_the_read_held(app, pilot)
        assert isinstance(app.screen, AimingScreen)

        await pilot.press("escape")
        release.set()
        await _settle(app, pilot)

        assert len(app.screen_stack) == 1


async def test_nothing_else_opens_while_a_preview_is_aimed() -> None:
    app = _app(_one_downloading())

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        release, reads = await _click_pause_with_the_read_held(app, pilot)

        app._open_preview_for_action("resume", (HASH_A,))
        await pilot.press("question_mark")
        await pilot.press("ctrl+o")
        await pilot.press("a")
        assert isinstance(app.screen, AimingScreen)
        assert len(app.screen_stack) == 2
        release.set()
        await _settle(app, pilot)

        assert len(reads) == 1
        assert _current_plan(app).action == "pause"
        assert len(app.screen_stack) == 2


async def test_a_read_from_the_configuration_just_left_opens_nothing() -> None:
    app = _app(_one_downloading())

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        release, _ = await _click_pause_with_the_read_held(app, pilot)

        app.controller.reset_connection("http://other")
        release.set()
        await _settle(app, pilot)

        assert len(app.screen_stack) == 1


async def test_a_failed_aim_read_leaves_nothing_to_apply() -> None:
    client = _one_downloading()
    app = _app(client)
    notices: list[tuple[str, dict[str, Any]]] = []

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        app.notify = (  # type: ignore[method-assign]
            lambda message, **kwargs: notices.append((message, kwargs))
        )

        def unreachable(*args: Any, **kwargs: Any) -> Any:
            raise QbitConnectionError("gone")

        client.torrents_info = unreachable  # type: ignore[method-assign]
        await pilot.press("ctrl+a")
        await pilot.press("a")
        await pilot.pause()
        await pilot.click(app.screen.query_one("#actions-pause", Button))
        await _settle(app, pilot)

        assert len(app.screen_stack) == 1
        assert [kwargs["severity"] for _, kwargs in notices] == ["error"]
        assert client.paused_hashes == []


async def test_a_connection_lost_while_aiming_births_a_stale_preview() -> None:
    client = _one_downloading()
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        release, _ = await _click_pause_with_the_read_held(
            app, pilot, read_first=True
        )

        app.controller.apply_refresh_failure(QbitConnectionError("gone"))
        release.set()
        await _settle(app, pilot)

        screen = app.screen
        assert isinstance(screen, PreviewScreen)
        assert not screen.can_apply


async def test_a_preview_asked_on_a_stale_screen_is_born_stale() -> None:
    app = _app(_one_downloading())

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        app.controller.state.stale = True
        release, _ = await _click_pause_with_the_read_held(app, pilot)

        app.controller.state.stale = False
        release.set()
        await _settle(app, pilot)

        screen = app.screen
        assert isinstance(screen, PreviewScreen)
        assert not screen.can_apply


class _HeldCycleClient(FakeQbitClient):
    """Holds a refresh cycle, and with it the remote lock, while
    `holding`."""

    def __init__(self, *, holding: bool = False, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.holding = holding
        self.held = threading.Event()
        self.release = _held_event()

    def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
        if self.holding:
            self.held.set()
            assert self.release.wait(WAIT_TIMEOUT)
        return super().sync_maindata(rid)


def _second_instance(**kwargs: Any) -> _HeldCycleClient:
    return _HeldCycleClient(
        torrents=[make_torrent(hash=HASH_A, state="downloading")], **kwargs
    )


def _app_over(instances: list[FakeQbitClient]) -> QbitOpsTuiApp:
    """An app whose next login reaches the last of `instances`."""
    return QbitOpsTuiApp(
        client_factory=lambda: instances[-1],
        host="http://localhost:8080",
        refresh_interval=LARGE_INTERVAL,
        system_clipboard_copy=lambda _text: True,
    )


async def _apply_whatever_opened(app: Any, pilot: Any) -> None:
    if isinstance(app.screen, PreviewScreen):
        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)


@pytest.mark.parametrize(
    "reconfigured_host",
    [None, "http://localhost:8080", "http://other:8080"],
    ids=["connection_lost", "reconfigured_same_host", "reconfigured"],
)
async def test_a_preview_asked_during_a_reconnection_never_aims_the_new_one(
    reconfigured_host: str | None,
) -> None:
    second = _second_instance(holding=True)
    instances: list[FakeQbitClient] = [_one_downloading()]
    app = _app_over(instances)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await pilot.press("ctrl+a")
        instances.append(second)
        if reconfigured_host is None:
            app.controller.apply_refresh_failure(QbitConnectionError("gone"))
        else:
            app.controller.reset_connection(reconfigured_host)
        app._start_periodic_refresh()
        await asyncio_wait_for_event(second.held)

        await pilot.press("a")
        await pilot.pause()
        await pilot.click(app.screen.query_one("#actions-pause", Button))
        second.release.set()
        await _settle(app, pilot)
        await _apply_whatever_opened(app, pilot)

        assert second.paused_hashes == []


async def test_a_menu_opened_before_a_reconnection_aims_nothing() -> None:
    second = _second_instance()
    instances: list[FakeQbitClient] = [_one_downloading()]
    app = _app_over(instances)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await pilot.press("ctrl+a")
        await pilot.press("a")
        await pilot.pause()
        instances.append(second)
        app.controller.apply_refresh_failure(QbitConnectionError("gone"))
        app._start_periodic_refresh()
        await _settle(app, pilot)

        await pilot.click(app.screen.query_one("#actions-pause", Button))
        await _settle(app, pilot)
        await _apply_whatever_opened(app, pilot)

        assert second.paused_hashes == []


async def test_rows_listed_by_a_dropped_client_open_nothing() -> None:
    """The speed graph may log in again before any refresh listed the new
    client's library: the rows on screen are still the old client's."""
    second = _second_instance()
    instances: list[FakeQbitClient] = [_one_downloading()]
    app = _app_over(instances)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await pilot.press("ctrl+a")
        instances.append(second)
        app.controller.apply_refresh_failure(QbitConnectionError("gone"))
        app.controller.collect_transfer_rates()

        await pilot.press("a")
        await pilot.pause()
        app._start_periodic_refresh()
        await _settle(app, pilot)
        await pilot.click(app.screen.query_one("#actions-pause", Button))
        await _settle(app, pilot)
        await _apply_whatever_opened(app, pilot)

        assert second.paused_hashes == []


async def test_a_preview_refused_for_a_new_client_can_be_asked_again() -> None:
    second = _second_instance()
    instances: list[FakeQbitClient] = [_one_downloading()]
    app = _app_over(instances)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await pilot.press("ctrl+a")
        instances.append(second)
        app.controller.apply_refresh_failure(QbitConnectionError("gone"))

        for _ in range(2):
            await pilot.press("a")
            await pilot.pause()
            await pilot.click(app.screen.query_one("#actions-pause", Button))
            await _settle(app, pilot)

        assert isinstance(app.screen, PreviewScreen)
        assert app.screen.can_apply


@pytest.mark.parametrize("screen_caught_up", [True, False])
async def test_apply_sends_nothing_after_a_reconnection(
    screen_caught_up: bool,
) -> None:
    """With `screen_caught_up` false, the new login is made by Apply itself,
    under the lock, on a screen that still looks fresh."""
    first, second = _one_downloading(), _second_instance()
    instances: list[FakeQbitClient] = [first]
    app = _app_over(instances)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        instances.append(second)
        app.controller.apply_refresh_failure(QbitConnectionError("gone"))
        if screen_caught_up:
            app.controller.refresh()
        else:
            app.controller.state.connection = ConnectionState.CONNECTED
            app.controller.state.stale = False

        await _apply_whatever_opened(app, pilot)

        assert (first.paused_hashes, second.paused_hashes) == ([], [])


class _Unreadable:
    """A field value no reader can turn into text."""

    def __str__(self) -> str:
        raise ValueError("unreadable value")


@pytest.mark.parametrize("field", ["name", "category"])
async def test_a_plan_that_cannot_be_built_leaves_the_app_open(
    field: str,
) -> None:
    marker = "UNMISTAKABLE-passkey"
    client = _one_downloading()
    app = _app(client)
    notices: list[tuple[str, dict[str, Any]]] = []

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        app.notify = (  # type: ignore[method-assign]
            lambda message, **kwargs: notices.append((message, kwargs))
        )
        client.torrents = [
            make_torrent(
                hash=HASH_A,
                state="downloading",
                tracker=f"http://tracker.example/{marker}/announce",
                magnet_uri=f"magnet:?tr=http://tracker.example/{marker}",
                **{field: _Unreadable()},
            )
        ]
        await pilot.press("ctrl+a")
        await pilot.press("a")
        await pilot.pause()
        await pilot.click(app.screen.query_one("#actions-pause", Button))
        await _settle(app, pilot)

        assert app.is_running
        assert not isinstance(app.screen, PreviewScreen)
        assert notices[0][1]["severity"] == "error"
        assert marker not in str(notices)
        assert marker not in str(app.controller.state.last_error)
        assert client.paused_hashes == []


async def test_reads_given_up_are_never_sent() -> None:
    client = _HeldCycleClient(
        torrents=[make_torrent(hash=HASH_A, state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        client.holding = True
        app._start_periodic_refresh()
        await asyncio_wait_for_event(client.held)
        reads = client.torrents_info_calls
        await pilot.press("ctrl+a")

        for given_up in (True, True, True, True, True, False):
            await pilot.press("a")
            await pilot.pause()
            await pilot.click(app.screen.query_one("#actions-pause", Button))
            await pilot.pause()
            assert isinstance(app.screen, AimingScreen)
            if given_up:
                await pilot.press("escape")
                await pilot.pause()
        client.release.set()
        await _settle(app, pilot)

        assert client.torrents_info_calls == reads + 1
        assert isinstance(app.screen, PreviewScreen)


async def test_a_failed_aim_read_shows_a_short_cleaned_reason() -> None:
    marker = "UNMISTAKABLE-passkey"
    body = f"https://tracker.example/announce/{marker} " + "x" * 3000
    client = _one_downloading()
    app = _app(client)
    notices: list[str] = []

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        app.notify = (  # type: ignore[method-assign]
            lambda message, **kwargs: notices.append(message)
        )

        def failing(*args: Any, **kwargs: Any) -> Any:
            raise qbittorrentapi.InternalServerError500Error(body)

        client.torrents_info = failing  # type: ignore[method-assign]
        await pilot.press("ctrl+a")
        await pilot.press("a")
        await pilot.pause()
        await pilot.click(app.screen.query_one("#actions-pause", Button))
        await _settle(app, pilot)

        assert marker not in notices[0]
        assert len(notices[0]) < 300


async def test_quitting_while_a_read_waits_its_turn_sends_nothing() -> None:
    client = _HeldCycleClient(
        torrents=[make_torrent(hash=HASH_A, state="downloading")]
    )
    app = _app(client)
    finished = threading.Event()

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        original = app.controller.collect_aim_read

        def watched(**kwargs: Any) -> Any:
            try:
                return original(**kwargs)
            finally:
                finished.set()

        app.controller.collect_aim_read = watched  # type: ignore[method-assign]
        client.holding = True
        app._start_periodic_refresh()
        await asyncio_wait_for_event(client.held)
        reads = client.torrents_info_calls
        await pilot.press("ctrl+a")
        await pilot.press("a")
        await pilot.pause()
        await pilot.click(app.screen.query_one("#actions-pause", Button))
        await pilot.pause()

        await app.action_quit()

    # The screens close with the app, before the cycle lets the lock go.
    client.release.set()
    await asyncio_wait_for_event(finished)

    assert client.torrents_info_calls == reads


# -- properties attacked and confirmed to hold -----------------------------


async def test_apply_sends_frozen_plan_despite_refresh_and_reorder() -> None:
    """While the Preview is open, a refresh renames the torrents (flipping
    the table's sort order) and drops one selected torrent from view via
    `reconcile_selection`; Apply must still send exactly the two hashes
    the frozen preview displayed."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="Alpha", state="downloading"),
            make_torrent(hash=HASH_B, name="Beta", state="downloading"),
        ]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)

        plan_hashes = [change.hash for change in _current_plan(app).changes]
        assert sorted(plan_hashes) == [HASH_A, HASH_B]

        # A refresh lands while the Preview is open: names swap (so the
        # name-sorted table order reverses) and a search hides Alpha.
        client.torrents = [
            make_torrent(hash=HASH_A, name="Zulu", state="downloading"),
            make_torrent(hash=HASH_B, name="Aaron", state="downloading"),
        ]
        app.controller.state.search = "aaron"
        app._start_periodic_refresh()
        await _settle(app, pilot)

        assert app.controller.state.selected_hashes == {HASH_B}
        assert [c.hash for c in _current_plan(app).changes] == plan_hashes

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)

        assert client.paused_hashes == [plan_hashes]
        assert isinstance(app.screen, ResultScreen)
        # Wording is deliberately "submitted", not "applied": qBittorrent's
        # bulk endpoints confirm acceptance of the request, not a per-hash
        # state transition (documented accepted limitation).
        text = _result_text(app)
        assert "Submitted" in text
        assert f"submitted for {len(plan_hashes)} torrent(s)" in text


async def test_skipped_hashes_never_reach_the_client() -> None:
    """A mixed plan sends `plan.changes` only -- never a skipped hash."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="Alpha", state="downloading"),
            make_torrent(hash=HASH_B, name="Beta", state="pausedUP"),
        ]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)

        plan = _current_plan(app)
        assert [c.hash for c in plan.changes] == [HASH_A]
        assert [(s.hash, s.reason) for s in plan.skipped] == [
            (HASH_B, "already_stopped")
        ]

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)

        assert client.paused_hashes == [[HASH_A]]


async def test_ctrl_a_and_ctrl_d_in_a_text_input_never_touch_selection() -> (
    None
):
    """`Ctrl+A`/`Ctrl+D` typed in the search box edit text, nothing else.

    Textual's own `Input.BINDINGS` shadows both chords (`home` /
    `delete_right`), which is what keeps the App-level
    `select_all_visible`/`deselect_all` bindings from firing while a text
    field has focus. qbit-ops does not enforce that shadowing itself, so
    this test is the guard against a future Textual release changing it.
    """
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="Alpha"),
            make_torrent(hash=HASH_B, name="Beta"),
        ]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await pilot.press("space")  # select Alpha from the table
        assert app.controller.state.selected_hashes == {HASH_A}

        await pilot.press("slash")
        await pilot.pause()
        search = app.query_one("#search-input", Input)
        await pilot.press(*"al")
        await pilot.pause()

        await pilot.press("ctrl+a")
        await pilot.pause()
        assert app.controller.state.selected_hashes == {HASH_A}
        assert search.cursor_position == 0

        await pilot.press("ctrl+d")
        await pilot.pause()
        assert app.controller.state.selected_hashes == {HASH_A}
        assert search.value == "l"


async def test_late_mutation_result_after_shutdown_never_touches_the_ui() -> (
    None
):
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)

        await app.action_quit()
        await pilot.pause()
        assert app.is_running is False

        calls_before = (client.sync_maindata_calls, client.torrents_info_calls)
        fake_worker = _FakeCompletedWorker(
            MUTATION_WORKER_GROUP, (1, True, None)
        )
        event = Worker.StateChanged(fake_worker, WorkerState.SUCCESS)  # type: ignore[arg-type]
        app.on_worker_state_changed(event)

        assert (
            client.sync_maindata_calls,
            client.torrents_info_calls,
        ) == calls_before
        assert client.paused_hashes == []


def test_tui_imports_no_mutation_surface_beyond_the_allowed_names() -> None:
    """Rule-based companion to `tests/test_tui_security.py`: that module
    intersects imports with a *fixed* forbidden list, so a mutation
    function that does not exist yet would be invisible to it. This
    checks the *shape* of every imported name instead -- anything that
    looks like a planner or an applier must be one of the sanctioned
    functions: the bulk pair, the pair that adds a torrent, the pair that
    undoes a change, and in `tui/state.py` alone the tracker changes.
    `inspected` is asserted non-zero so a module filter that stops
    matching anything cannot pass this vacuously."""
    allowed = {
        "qbit_core.features.torrents.apply_bulk_torrent_action",
        "qbit_core.features.torrents.build_bulk_action_plan_from_snapshot",
        "qbit_core.features.torrent_import.apply_torrent_add",
        "qbit_core.features.torrent_import.plan_torrent_add",
        "qbit_core.features.undo.apply_undo",
        "qbit_core.features.undo.plan_undo",
    }
    state = Path(qbit_ops.tui.__file__).parent / "state.py"
    allowed_in_state = {
        "qbit_core.features.trackers.plan_tracker_addition",
        "qbit_core.features.trackers.apply_tracker_addition",
        "qbit_core.features.trackers.plan_tracker_removal",
        "qbit_core.features.trackers.apply_tracker_removal",
        "qbit_core.features.trackers.plan_tracker_replacement",
        "qbit_core.features.trackers.apply_tracker_replacement",
        "qbit_core.features.trackers.plan_passkey_rotation",
        "qbit_core.features.trackers.apply_tracker_passkey_replacement",
        "qbit_core.features.torrent_import.apply_torrent_import",
        "qbit_core.features.transfer.set_alternative_mode",
        "qbit_core.features.backup.plan_backup_restore",
        "qbit_core.features.backup.apply_backup_restore",
    }
    prefixes = ("plan_", "apply_", "delete_", "remove_", "edit_", "set_")
    offenders: set[str] = set()
    inspected = 0

    tui_files = production_python_files(Path(qbit_ops.tui.__file__).parent)
    assert tui_files, "expected at least one .py file under qbit_ops/tui/"

    for path in tui_files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if not node.module.startswith("qbit_core"):
                continue
            for alias in node.names:
                inspected += 1
                name = f"{node.module}.{alias.name}"
                if name in allowed:
                    continue
                if path == state and name in allowed_in_state:
                    continue
                if alias.name.startswith(prefixes):
                    offenders.add(name)

    assert inspected, (
        "no `from qbit_core... import ...` was inspected at all -- the "
        "module filter no longer matches anything, so this guard is "
        "vacuous and would pass whatever the TUI imports"
    )
    assert not offenders, (
        "TUI modules import mutation-shaped names beyond the "
        f"sanctioned functions: {sorted(offenders)}"
    )


# -- confirmed findings, deliberately not remediated ----------------------


async def test_refresh_during_a_filter_draft_preserves_the_selection() -> None:
    """A periodic tick landing mid-edit cannot erase a selection: a filter
    draft never reaches `state.filters` until `enter`, so
    `apply_refresh_success` reconciles unconditionally and has nothing
    to react to while the draft is still open."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="Alpha", category="films"),
            make_torrent(hash=HASH_B, name="Beta", category="tv"),
        ]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await pilot.press("ctrl+a")
        await pilot.pause()
        assert len(app.controller.state.selected_hashes) == 2

        await pilot.press("f")
        await pilot.pause()
        app.screen.query_one("#f-categories", Input).focus()
        await pilot.press("f")  # incomplete draft of "films", never applied
        await pilot.pause()

        app._start_periodic_refresh()  # one ordinary tick
        await _settle(app, pilot)
        assert len(app.controller.state.selected_hashes) == 2

        await pilot.press(*"ilms")
        await pilot.pause()
        await pilot.press("enter")  # commit the filter the user meant
        await pilot.pause()

        assert app.controller.state.selected_hashes == {HASH_A}


class _CallLogClient(FakeQbitClient):
    """Records an ordered `+name` / `-name` log of every remote call.

    Proving "no overlap" alone is vacuous: a mutation that never
    happened also never overlaps anything. Asserting the *order* of
    entries and exits, plus the exact hashes finally sent, makes the
    serialization tests fail if Apply were silently refused.

    Reads and tracker fetches can each be blocked on a real
    `threading.Event`. Deliberately one class rather than a subclass
    per blocked call: an override that logs and then delegates to a
    logging parent would record the same call twice and look like
    concurrency that never happened.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.log: list[str] = []
        self._depth = 0
        self.max_depth = 0
        self._lock = threading.Lock()
        self.block_reads = False
        self.read_entered = threading.Event()
        self.read_release = _held_event()
        self.block_trackers = False
        self.tracker_entered = threading.Event()
        self.tracker_release = _held_event()
        self.pause_calls = 0

    def _enter(self, name: str) -> None:
        with self._lock:
            self.log.append(f"+{name}")
            self._depth += 1
            self.max_depth = max(self.max_depth, self._depth)

    def _exit(self, name: str) -> None:
        with self._lock:
            self._depth -= 1
            self.log.append(f"-{name}")

    def _wait(self, entered: threading.Event, release: threading.Event) -> None:
        entered.set()
        if not release.wait(timeout=WAIT_TIMEOUT):
            raise TimeoutError("test forgot to release a blocked call")

    def _read(self, call: Callable[[], Any]) -> Any:
        self._enter("read")
        try:
            if self.block_reads:
                self._wait(self.read_entered, self.read_release)
            return call()
        finally:
            self._exit("read")

    def torrents_info(self) -> list[dict[str, Any]]:
        return self._read(lambda: FakeQbitClient.torrents_info(self))

    def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
        # The one library call every refresh makes.
        return self._read(lambda: FakeQbitClient.sync_maindata(self, rid))

    def torrents_trackers(self, torrent_hash: str) -> list[dict[str, Any]]:
        self._enter("trackers")
        try:
            if self.block_trackers:
                self._wait(self.tracker_entered, self.tracker_release)
            return FakeQbitClient.torrents_trackers(self, torrent_hash)
        finally:
            self._exit("trackers")

    def torrents_pause(self, torrent_hashes: Any) -> None:
        self._enter("pause")
        self.pause_calls += 1
        try:
            FakeQbitClient.torrents_pause(self, torrent_hashes)
        finally:
            self._exit("pause")


def _assert_serialized_after(log: list[str], blocker: str) -> None:
    assert f"+{blocker}" in log, f"the {blocker} never started: {log}"
    assert "+pause" in log, f"the mutation was never dispatched: {log}"
    assert log.index("+pause") > log.index(
        f"-{blocker}"
    ), f"the mutation did not wait for the {blocker} to finish: {log}"
    assert log.count("+pause") == 1, f"mutation dispatched twice: {log}"


async def test_apply_is_serialized_after_an_in_flight_refresh() -> None:
    """Proven non-vacuously.

    Asserts the full chain, not merely the absence of overlap: the read
    started, the mutation waited for it to finish, the mutation was
    eventually dispatched exactly once with exactly `plan.changes`, no
    skipped hash was sent, one post-mutation refresh followed, and the
    observed peak concurrency on the client was 1. Any of those failing
    -- including Apply being silently ignored -- fails the test.
    """
    client = _CallLogClient(
        torrents=[
            make_torrent(hash=HASH_A, name="Alpha", state="downloading"),
            make_torrent(hash=HASH_B, name="Beta", state="pausedUP"),
        ]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        plan_hashes = [c.hash for c in _current_plan(app).changes]
        assert plan_hashes == [HASH_A]  # Beta is skipped, already stopped

        client.block_reads = True
        app._start_periodic_refresh()
        await pilot.pause()
        await asyncio_wait_for_event(client.read_entered)

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await pilot.pause()
        # Still queued: the blocked read owns the client.
        assert client.paused_hashes == []

        client.block_reads = False
        client.read_release.set()
        await _settle(app, pilot)
        await _pump_until(pilot, lambda: bool(client.paused_hashes))
        await _settle(app, pilot)

        _assert_serialized_after(client.log, "read")
        assert client.max_depth == 1, client.log
        assert app.controller.max_concurrent_remote_operations == 1
        # Exactly the frozen plan, once -- never the skipped hash.
        assert client.paused_hashes == [plan_hashes]
        assert HASH_B not in client.paused_hashes[0]
        # One post-mutation refresh followed the mutation.
        assert client.log.index("+read", client.log.index("-pause")) > 0


async def test_apply_is_serialized_after_an_in_flight_detail_fetch() -> None:
    """Detail-fetch half, proven non-vacuously -- same full chain as the
    refresh test above."""
    client = _CallLogClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")],
        trackers_by_hash={HASH_A: []},
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _settle(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        plan_hashes = [c.hash for c in _current_plan(app).changes]
        assert plan_hashes == [HASH_A]

        client.log.clear()
        client.block_trackers = True
        app.action_refresh_details()
        await pilot.pause()
        await asyncio_wait_for_event(client.tracker_entered)

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await pilot.pause()
        assert client.paused_hashes == []

        client.block_trackers = False
        client.tracker_release.set()
        await _settle(app, pilot)
        await _pump_until(pilot, lambda: bool(client.paused_hashes))
        await _settle(app, pilot)

        _assert_serialized_after(client.log, "trackers")
        assert client.max_depth == 1, client.log
        assert app.controller.max_concurrent_remote_operations == 1
        assert client.paused_hashes == [plan_hashes]


# -- cancellation tests: zero dispatch is the *expected* outcome ----------
#
# Deliberately separate from the serialization-success tests above. These
# assert `paused_hashes == []` because the mutation must be abandoned,
# not because serialization was proven -- conflating the two is exactly
# the vacuity the closure review flagged.


async def test_shutdown_while_queued_behind_a_refresh_sends_nothing() -> None:
    """Cancellation proof, behind a blocked refresh.

    **Cancellation test**: the expected endpoint call count is zero, and
    that zero is only meaningful because every preceding milestone is
    positively observed. Asserting `paused_hashes == []` on its own
    would pass trivially (T-1) -- the point is to prove the mutation
    worker really did wake up, really did reach the post-lock authority
    check, really was told "no", and really returned without calling
    qBittorrent.
    """
    client = _CallLogClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        probe = _AuthorityProbe(app)

        # 1. A blocking refresh starts and takes the shared remote lock.
        client.block_reads = True
        app._start_periodic_refresh()
        await pilot.pause()
        await asyncio_wait_for_event(client.read_entered)
        # The refresh actually started -- and since the client call runs
        # inside `_remote_operation()`, being inside it means the shared
        # remote lock is held. No production introspection hook needed.
        assert "+read" in client.log

        # 2. Apply dispatches a mutation worker, which queues behind it.
        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await pilot.pause()
        probe.log.append("apply-requested")
        await _await_flag(
            probe.entered, "the mutation worker to enter apply_bulk_plan"
        )
        # It is waiting for the lock: it has entered, but the authority
        # check (which happens *after* acquisition) has not run yet.
        assert probe.evaluated.is_set() is False
        assert client.paused_hashes == []

        # 3. Shutdown removes the worker's authority while it waits.
        await app.action_quit()
        await pilot.pause()
        probe.log.append("shutdown-requested")
        assert app.is_running is False

        # 4. The refresh releases the lock; the mutation may now proceed.
        client.block_reads = False
        client.read_release.set()

        # 5. Wait for a *positive* fact with a failing deadline: the
        #    worker returning. Never the worker registry, which Textual
        #    empties on shutdown (see `_await_flag`).
        await _await_flag(
            probe.evaluated, "the post-lock authority check to be evaluated"
        )
        await _await_flag(probe.returned, "the mutation worker to return")

        # 6. The guard was reached and said no...
        assert probe.verdicts == [False], probe.log
        # ...and nothing whatsoever reached qBittorrent.
        assert client.paused_hashes == []
        assert "+pause" not in client.log
        assert client.pause_calls == 0

        # Ordering: shutdown preceded the release, which preceded the
        # authority check, which preceded the worker returning.
        assert probe.log.index("shutdown-requested") < probe.log.index(
            "authority:false"
        )
        assert probe.log.index("authority:false") < probe.log.index(
            "mutation-worker-returned"
        )


async def test_shutdown_while_queued_behind_details_sends_nothing() -> None:
    """Cancellation proof, behind a blocked tracker-detail fetch.

    **Cancellation test**: same full lifecycle observation as the
    refresh variant, with `torrents_trackers()` owning the shared lock.
    """
    client = _CallLogClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")],
        trackers_by_hash={HASH_A: []},
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _settle(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        probe = _AuthorityProbe(app)

        client.log.clear()
        client.block_trackers = True
        app.action_refresh_details()
        await pilot.pause()
        await asyncio_wait_for_event(client.tracker_entered)
        assert "+trackers" in client.log  # holds the shared lock

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await pilot.pause()
        probe.log.append("apply-requested")
        await _await_flag(
            probe.entered, "the mutation worker to enter apply_bulk_plan"
        )
        assert probe.evaluated.is_set() is False
        assert client.paused_hashes == []

        await app.action_quit()
        await pilot.pause()
        probe.log.append("shutdown-requested")
        assert app.is_running is False

        client.block_trackers = False
        client.tracker_release.set()

        await _await_flag(
            probe.evaluated, "the post-lock authority check to be evaluated"
        )
        await _await_flag(probe.returned, "the mutation worker to return")

        assert probe.verdicts == [False], probe.log
        assert client.paused_hashes == []
        assert "+pause" not in client.log
        assert client.pause_calls == 0
        assert probe.log.index("shutdown-requested") < probe.log.index(
            "authority:false"
        )


# -- positive controls: without shutdown, the mutation *must* land --------
#
# Deliberately separate from the cancellation tests above: these assert
# an endpoint call count of exactly one with exactly `plan.changes`.
# Sharing an assertion helper that tolerated both zero and one call is
# precisely how a zero-dispatch result could masquerade as proof that
# serialization works.


async def test_normal_queue_behind_refresh_dispatches_exactly_once() -> None:
    """Positive control for the refresh path: the authority check is
    reached, returns true, and the frozen plan is dispatched once."""
    client = _CallLogClient(
        torrents=[
            make_torrent(hash=HASH_A, name="Alpha", state="downloading"),
            make_torrent(hash=HASH_B, name="Beta", state="pausedUP"),
        ]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        plan_hashes = [c.hash for c in _current_plan(app).changes]
        assert plan_hashes == [HASH_A]  # Beta is skipped: already stopped
        probe = _AuthorityProbe(app)

        client.block_reads = True
        app._start_periodic_refresh()
        await pilot.pause()
        await asyncio_wait_for_event(client.read_entered)

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await pilot.pause()
        await _await_flag(
            probe.entered, "the mutation worker to enter apply_bulk_plan"
        )
        # Queued behind the read: nothing dispatched yet.
        assert probe.evaluated.is_set() is False
        assert client.paused_hashes == []

        client.block_reads = False
        client.read_release.set()
        await _await_flag(
            probe.evaluated, "the post-lock authority check to be evaluated"
        )
        await _await_flag(probe.returned, "the mutation worker to return")
        await _settle(app, pilot)

        # Asked after the lock and again before the send, allowed both times.
        assert probe.verdicts == [True, True], probe.log
        # Exactly once, with exactly the frozen plan.
        assert client.pause_calls == 1
        assert client.paused_hashes == [plan_hashes]
        assert HASH_B not in client.paused_hashes[0]  # skipped hash absent
        # Serialization ordering, and the post-mutation refresh.
        _assert_serialized_after(client.log, "read")
        assert client.max_depth == 1, client.log
        assert app.controller.max_concurrent_remote_operations == 1
        assert "+read" in client.log[client.log.index("-pause") :], client.log


async def test_normal_queue_behind_details_dispatches_exactly_once() -> None:
    """Positive control for the tracker-detail path."""
    client = _CallLogClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")],
        trackers_by_hash={HASH_A: []},
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _settle(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        plan_hashes = [c.hash for c in _current_plan(app).changes]
        probe = _AuthorityProbe(app)

        client.log.clear()
        client.block_trackers = True
        app.action_refresh_details()
        await pilot.pause()
        await asyncio_wait_for_event(client.tracker_entered)

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await pilot.pause()
        await _await_flag(
            probe.entered, "the mutation worker to enter apply_bulk_plan"
        )
        assert probe.evaluated.is_set() is False
        assert client.paused_hashes == []

        client.block_trackers = False
        client.tracker_release.set()
        await _await_flag(
            probe.evaluated, "the post-lock authority check to be evaluated"
        )
        await _await_flag(probe.returned, "the mutation worker to return")
        await _settle(app, pilot)

        assert probe.verdicts == [True, True], probe.log
        assert client.pause_calls == 1
        assert client.paused_hashes == [plan_hashes]
        _assert_serialized_after(client.log, "trackers")
        assert client.max_depth == 1, client.log
        assert app.controller.max_concurrent_remote_operations == 1


async def test_max_simultaneous_remote_client_operations_is_one() -> None:
    """A detail fetch, a periodic refresh and a mutation all contend at
    once. Asserts not only that the high-water mark of concurrent remote
    operations stays at 1, but that the mutation genuinely happened --
    a peak of 1 is otherwise trivially satisfied by a single operation,
    or by an Apply that was silently refused."""
    client = _CallLogClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")],
        trackers_by_hash={HASH_A: []},
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _settle(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        plan_hashes = [c.hash for c in _current_plan(app).changes]

        client.block_trackers = True
        app.action_refresh_details()
        await pilot.pause()
        await asyncio_wait_for_event(client.tracker_entered)

        app._start_periodic_refresh()
        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await pilot.pause()

        client.block_trackers = False
        client.tracker_release.set()
        await _settle(app, pilot)
        await _pump_until(pilot, lambda: bool(client.paused_hashes))
        await _settle(app, pilot)

        assert app.controller.max_concurrent_remote_operations == 1
        assert client.max_depth == 1, client.log
        # ...and the mutation really did happen, with exactly the plan.
        assert client.paused_hashes == [plan_hashes]


async def test_vanished_torrents_are_not_reported_as_already_satisfied() -> (
    None
):
    """An all-`not_found` plan classifies as NO_MATCH and says the
    torrents were not found, never 'already satisfied'."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="Alpha", state="downloading"),
            make_torrent(hash=HASH_B, name="Beta", state="downloading"),
        ]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await pilot.press("space")  # select Alpha only
        await pilot.press("a")
        await pilot.pause()

        # Alpha disappears between the Actions snapshot and the plan build.
        client.torrents = [
            make_torrent(hash=HASH_B, name="Beta", state="downloading")
        ]
        app._start_periodic_refresh()
        await _settle(app, pilot)

        await pilot.click(app.screen.query_one("#actions-pause", Button))
        await pilot.pause()
        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)

        assert client.paused_hashes == []
        text = _result_text(app)
        assert "already satisfied" not in text


class _RaisingMutationClient(FakeQbitClient):
    """Raises a chosen error from the mutating call itself.

    Breaking client *creation* via a failed refresh is not usable here:
    a failed refresh makes the open preview sticky-stale and Apply is
    withdrawn before any client work happens. Raising from the mutation
    instead keeps the connection healthy so Apply genuinely dispatches,
    which is what these tests are actually about: how the failure is
    *classified*.
    """

    def __init__(self, *args: Any, error: BaseException, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._error = error

    def torrents_pause(self, torrent_hashes: Any) -> None:
        raise self._error


async def test_config_error_during_apply_is_not_an_internal_defect() -> None:
    """`ConfigError` is classified CONFIGURATION, never as a qbit-ops
    defect."""
    text = await _apply_failure_result_text(
        ConfigError("QBIT_HOST is not set.")
    )
    assert "Internal error" not in text
    assert "qbit-ops defect" not in text
    assert "Configuration invalid" in text
    assert "Fix .env" in text


async def test_connection_error_with_opaque_cause_stays_unavailable() -> None:
    """The *outer* error is classified before its cause, so a
    recoverable connection failure stays UNAVAILABLE even when it carries
    an opaque, unclassifiable cause."""
    connection_error = QbitConnectionError("Unable to connect to qBittorrent.")
    connection_error.__cause__ = ValueError("malformed JSON in login response")

    # The ordering itself, asserted directly on the pure classifier: the
    # outer QbitConnectionError must win over the ValueError cause.
    category, _message = _classify_mutation_error(connection_error)
    assert category is ErrorCategory.UNAVAILABLE

    text = await _apply_failure_result_text(connection_error)
    assert "Internal error" not in text
    assert "qbit-ops defect" not in text
    assert "Unavailable" in text


async def test_unexpected_runtime_defect_is_still_reported_as_internal() -> (
    None
):
    """The safe direction must not be over-corrected: a genuine
    programming defect stays INTERNAL rather than being laundered into
    a recoverable remote failure."""
    text = await _apply_failure_result_text(TypeError("a real defect"))
    assert "Internal error" in text
    assert "qbit-ops defect" in text


async def _apply_failure_result_text(error: BaseException) -> str:
    client = _RaisingMutationClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")],
        error=error,
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)

        assert isinstance(app.screen, ResultScreen)
        return _result_text(app)


# -- targeted modal lifecycle ----------------------------------------------


class _BlockingPauseClient(FakeQbitClient):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.entered = threading.Event()
        self.release = _held_event()

    def torrents_pause(self, torrent_hashes: Any) -> None:
        self.entered.set()
        if not self.release.wait(timeout=WAIT_TIMEOUT):
            raise TimeoutError("test forgot to release the pause")
        super().torrents_pause(torrent_hashes)


async def test_completion_never_pops_an_unrelated_modal() -> None:
    """The extra screen is pushed programmatically because no key reaches
    it today: the guard must rely on targeting the right screen, not on
    that unreachability."""
    client = _BlockingPauseClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await pilot.pause()
        await asyncio_wait_for_event(client.entered)

        # Something else lands on top of the applying Preview.
        app.push_screen(_AnotherModal())
        await pilot.pause()
        assert isinstance(app.screen, _AnotherModal)

        client.release.set()
        await _settle(app, pilot)

        # The unrelated modal is untouched...
        assert isinstance(app.screen, _AnotherModal)
        # ...and the mutation still really happened...
        assert client.paused_hashes == [[HASH_A]]
        # ...and its outcome was preserved rather than dropped.
        assert app._last_mutation_result is not None
        assert app._last_mutation_result.submitted_hashes == (HASH_A,)


async def test_old_operation_completion_cannot_replace_a_newer_preview() -> (
    None
):
    """A completion carrying a superseded `operation_id` never touches a
    newer Preview."""
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)

        stale_preview = app.screen
        assert isinstance(stale_preview, PreviewScreen)
        app._preview_screen = stale_preview
        app._active_mutation_plan = stale_preview.plan

        # A completion arrives quoting an operation id that is not this
        # preview's -- it must be discarded outright.
        superseded = _FakeCompletedWorker(
            MUTATION_WORKER_GROUP,
            (stale_preview.operation_id + 999, True, None),
        )
        event = Worker.StateChanged(superseded, WorkerState.SUCCESS)  # type: ignore[arg-type]
        app.on_worker_state_changed(event)
        await pilot.pause()

        assert app.screen is stale_preview
        assert app._last_mutation_result is None


# -- stale preview cannot Apply ---------------------------------------------


class _FailAfterFirstReadClient(FakeQbitClient):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fail_reads = False

    def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
        if self.fail_reads:
            raise OSError("connection reset")
        return super().sync_maindata(rid)


async def test_stale_preview_refuses_apply_by_button_and_keyboard() -> None:
    """Once the snapshot goes stale the Preview stays readable but Apply
    is genuinely withdrawn -- by button *and* by keyboard, since
    `action_apply_plan` checks `can_apply` itself."""
    client = _FailAfterFirstReadClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        preview = app.screen
        assert isinstance(preview, PreviewScreen)
        assert preview.can_apply is True

        client.fail_reads = True
        app._start_periodic_refresh()
        await _settle(app, pilot)

        assert preview.stale is True
        assert preview.can_apply is False
        assert app.screen.query_one("#preview-apply", Button).disabled is True
        text = str(app.screen.query_one("#preview-content", Static).content)
        assert "Snapshot stale" in text
        assert "rebuild the preview" in text.lower()

        # Neither the button nor the keyboard may dispatch.
        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)
        await pilot.press("enter")
        await _settle(app, pilot)
        app.action_apply_plan()
        await _settle(app, pilot)

        assert client.paused_hashes == []
        assert isinstance(app.screen, PreviewScreen)


async def test_recovery_does_not_reactivate_a_stale_preview() -> None:
    """Staleness is sticky: recovery leaves the old preview
    non-applicable; a rebuilt one is applicable again."""
    client = _FailAfterFirstReadClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        preview = app.screen
        assert isinstance(preview, PreviewScreen)

        client.fail_reads = True
        app._start_periodic_refresh()
        await _settle(app, pilot)
        assert preview.can_apply is False

        # Recovery.
        client.fail_reads = False
        app._start_periodic_refresh()
        await _settle(app, pilot)
        assert app.controller.state.stale is False
        # The old preview remains non-applicable, by design.
        assert preview.can_apply is False
        assert client.paused_hashes == []

        # Rebuilding it restores Apply.
        await pilot.press("escape")
        await pilot.pause()
        await _select_all_and_open_preview(app, pilot)
        rebuilt = app.screen
        assert isinstance(rebuilt, PreviewScreen)
        assert rebuilt.can_apply is True

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)
        assert client.paused_hashes == [[HASH_A]]


# -- Cancel after refreshes -------------------------------------------------


async def test_cancel_after_refreshes_preserves_filter_and_selection() -> None:
    """Same root cause as
    `test_refresh_during_a_filter_draft_preserves_the_selection`: several
    ticks land while the draft is still open, so there is nothing for
    them to react to; `esc` then closes without applying it."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="Alpha", category="films"),
            make_torrent(hash=HASH_B, name="Beta", category="tv"),
        ]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await pilot.press("ctrl+a")
        await pilot.pause()
        before = set(app.controller.state.selected_hashes)
        assert len(before) == 2

        await pilot.press("f")
        await pilot.pause()
        app.screen.query_one("#f-categories", Input).focus()
        await pilot.press(*"fil")
        await pilot.pause()

        for _ in range(3):
            app._start_periodic_refresh()
            await _settle(app, pilot)

        await pilot.press("escape")  # Cancel
        await pilot.pause()

        assert app.controller.state.selected_hashes == before
        assert app.controller.state.filters.categories == ()


# -- selection policy after each outcome ----------------------------------


async def test_applied_clears_only_submitted_hashes() -> None:
    """APPLIED drops exactly what the frozen plan submitted; a skipped
    (already-satisfied) torrent keeps its selection."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="Alpha", state="downloading"),
            make_torrent(hash=HASH_B, name="Beta", state="pausedUP"),
        ]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)
        await pilot.press("escape")  # dismiss the Result
        await _settle(app, pilot)

        assert client.paused_hashes == [[HASH_A]]
        assert app.controller.state.selected_hashes == {HASH_B}


async def test_failure_retains_the_live_selection() -> None:
    """Any failure keeps the selection so the operator can retry
    deliberately -- nothing is silently dropped."""
    client = _RaisingMutationClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")],
        error=QbitConnectionError("Unable to connect to qBittorrent."),
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)
        assert isinstance(app.screen, ResultScreen)
        await pilot.press("escape")
        await _settle(app, pilot)

        assert app.controller.state.selected_hashes == {HASH_A}


async def test_dismissing_a_result_never_dispatches_again() -> None:
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)
        assert client.paused_hashes == [[HASH_A]]

        for _ in range(3):
            await pilot.press("escape")
            await _settle(app, pilot)

        assert client.paused_hashes == [[HASH_A]]


async def test_one_refresh_follows_a_successful_mutation() -> None:
    """Exactly one immediate refresh is triggered after a real
    mutation -- not zero (state would look stale), not several."""
    client = FakeQbitClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        reads_before = client.sync_maindata_calls

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)

        assert client.sync_maindata_calls == reads_before + 1


# -- hidden Preview must never stay stuck in `applying` ---------------------


async def test_hidden_preview_is_not_stranded_after_completion() -> None:
    """A mutation completing while an unrelated modal sits above its
    Preview must (a) leave that unrelated modal completely alone, and
    (b) still terminate the Preview's logical `applying` state -- so
    that once the overlay is closed, Escape and Cancel can dismiss it."""
    client = _BlockingPauseClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        preview = app.screen
        assert isinstance(preview, PreviewScreen)

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await pilot.pause()
        await asyncio_wait_for_event(client.entered)

        app.push_screen(_AnotherModal())
        await pilot.pause()

        client.release.set()
        await _settle(app, pilot)

        # The unrelated modal is untouched and still on top.
        assert isinstance(app.screen, _AnotherModal)
        # The Preview exists, is no longer applying, and its controls
        # are usable again.
        assert preview in app.screen_stack
        assert preview.applying is False
        assert preview.query_one("#preview-cancel", Button).disabled is False
        assert "Applying" not in str(
            preview.query_one("#preview-apply", Button).label
        )

        await pilot.press("escape")  # close the other modal
        await pilot.pause()
        assert app.screen is preview

        await pilot.press("escape")  # dismiss the revealed Preview
        await pilot.pause()
        assert not any(isinstance(s, PreviewScreen) for s in app.screen_stack)
        # Still exactly one dispatch, and the result survived.
        assert client.paused_hashes == [[HASH_A]]
        assert app._last_mutation_result is not None


async def test_hidden_preview_cancel_button_dismisses_after_reveal() -> None:
    """The visible Cancel control works too, not just Escape."""
    client = _BlockingPauseClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        preview = app.screen

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await pilot.pause()
        await asyncio_wait_for_event(client.entered)
        app.push_screen(_AnotherModal())
        await pilot.pause()
        client.release.set()
        await _settle(app, pilot)

        await pilot.press("escape")  # close the other modal
        await pilot.pause()
        assert app.screen is preview

        await pilot.click(app.screen.query_one("#preview-cancel", Button))
        await pilot.pause()
        assert not any(isinstance(s, PreviewScreen) for s in app.screen_stack)


async def test_completion_with_no_surviving_preview_touches_no_screen() -> None:
    """Missing-Preview case: the result is preserved globally, no other
    screen is manipulated, the Preview is not recreated."""
    client = _BlockingPauseClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)

        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await pilot.pause()
        await asyncio_wait_for_event(client.entered)

        app.pop_screen()  # the Preview is gone entirely
        app.push_screen(HelpScreen())
        await pilot.pause()

        client.release.set()
        await _settle(app, pilot)

        assert isinstance(app.screen, HelpScreen)
        assert not any(isinstance(s, PreviewScreen) for s in app.screen_stack)
        assert app._last_mutation_result is not None
        assert app._last_mutation_result.submitted_hashes == (HASH_A,)


# -- persistent last-action indicator ---------------------------------------


async def test_persistent_result_outlives_the_transient_notification() -> None:
    """The durable record is a rendered line in the Torrents
    workspace, not a five-second toast.

    Textual toasts are dropped from the DOM on timeout; the last-action
    line is asserted to still be mounted, visible, and truthful after
    every notification has been cleared.
    """
    client = _BlockingPauseClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        bar = app.query_one("#last-action", LastActionBar)
        assert "visible" not in bar.classes  # hidden until a result exists

        await _select_all_and_open_preview(app, pilot)
        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await pilot.pause()
        await asyncio_wait_for_event(client.entered)
        app.push_screen(HelpScreen())  # the Preview is hidden
        await pilot.pause()
        client.release.set()
        await _settle(app, pilot)

        # Simulate every transient notification expiring.
        app._notifications.clear()
        app.refresh()
        await pilot.pause()

        assert "visible" in bar.classes
        text = str(bar.content)
        assert "Last action" in text
        assert "Pause" in text
        assert "submitted for 1 torrent(s)" in text


async def test_persistent_result_reflects_only_the_latest_operation() -> None:
    """A stored result never alters a later operation, and the indicator
    shows the latest contract only -- no history."""
    client = FakeQbitClient(
        torrents=[
            make_torrent(hash=HASH_A, name="Alpha", state="downloading"),
            make_torrent(hash=HASH_B, name="Beta", state="pausedUP"),
        ]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)

        # Operation A: pause Alpha (Beta is skipped).
        await _select_all_and_open_preview(app, pilot)
        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)
        await pilot.press("escape")
        await _settle(app, pilot)
        first = app._last_mutation_result
        assert first is not None and first.submitted_hashes == (HASH_A,)

        # Operation B: resume Beta.
        await pilot.press("ctrl+d")
        await pilot.pause()
        await _settle(app, pilot)
        visible = app.controller.state.visible
        assert visible is not None
        rows = {t.hash for t in visible.matched}
        assert HASH_B in rows
        await pilot.press("ctrl+a")
        await pilot.press("a")
        await pilot.pause()
        await pilot.click(app.screen.query_one("#actions-resume", Button))
        await pilot.pause()
        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await _settle(app, pilot)

        second = app._last_mutation_result
        assert second is not None
        # The stored result was replaced, not appended to, and the older
        # one could not influence the newer operation.
        assert second.operation_id != first.operation_id
        assert second.action == "resume"
        bar = app.query_one("#last-action", LastActionBar)
        assert "Resume" in str(bar.content)
        assert "Pause" not in str(bar.content)


# -- unexpected refresh exception fails closed -------------------------------


class _UnclassifiableRefreshClient(FakeQbitClient):
    """Raises an exception `classify_recoverable_qbit_failure` rejects."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fail_reads = False

    def sync_maindata(self, rid: str | int = 0) -> dict[str, Any]:
        if self.fail_reads:
            raise RuntimeError("unclassifiable refresh defect")
        return super().sync_maindata(rid)


async def test_unexpected_refresh_exception_invalidates_open_preview() -> None:
    """Every unsuccessful refresh fails closed: an unclassifiable
    exception still invalidates the open Preview."""
    client = _UnclassifiableRefreshClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        preview = app.screen
        assert isinstance(preview, PreviewScreen)
        assert preview.can_apply is True

        client.fail_reads = True
        app._start_periodic_refresh()
        await _settle(app, pilot)

        assert preview.stale is True
        assert preview.can_apply is False
        assert preview.query_one("#preview-apply", Button).disabled is True

        # Keyboard Apply is rejected too, not just the button.
        app.action_apply_plan()
        await _settle(app, pilot)
        await pilot.press("enter")
        await _settle(app, pilot)
        assert client.paused_hashes == []

        # The instance answering again does not revive the old Preview.
        client.fail_reads = False
        app._start_periodic_refresh()
        await _settle(app, pilot)
        assert preview.can_apply is False

        # An internal error halts the TUI: a rebuilt Preview is stale
        # from birth, and only a restart makes Apply available again.
        await pilot.press("escape")
        await pilot.pause()
        await _select_all_and_open_preview(app, pilot)
        rebuilt = app.screen
        assert isinstance(rebuilt, PreviewScreen)
        assert rebuilt.can_apply is False
        assert rebuilt.query_one("#preview-apply", Button).disabled is True
        app.action_apply_plan()
        await _settle(app, pilot)
        assert client.paused_hashes == []


# -- cancelled-before-dispatch is a distinct, truthful outcome ------------


async def test_cancelled_before_dispatch_is_distinct_from_unavailable() -> None:
    client = _CallLogClient(
        torrents=[make_torrent(hash=HASH_A, name="Alpha", state="downloading")]
    )
    app = _app(client)

    async with app.run_test(size=WIDE_SIZE) as pilot:
        await _settle(app, pilot)
        await _goto_torrents(app, pilot)
        await _select_all_and_open_preview(app, pilot)
        selected_before = set(app.controller.state.selected_hashes)
        probe = _AuthorityProbe(app)

        client.block_reads = True
        app._start_periodic_refresh()
        await pilot.pause()
        await asyncio_wait_for_event(client.read_entered)
        await pilot.click(app.screen.query_one("#preview-apply", Button))
        await pilot.pause()
        await _await_flag(
            probe.entered, "the mutation worker to enter apply_bulk_plan"
        )

        await app.action_quit()
        await pilot.pause()
        client.block_reads = False
        client.read_release.set()
        await _await_flag(probe.returned, "the mutation worker to return")

        # Zero dispatch, and the selection was never treated as submitted.
        assert probe.verdicts == [False], probe.log
        assert client.pause_calls == 0
        assert client.paused_hashes == []
        assert app.controller.state.selected_hashes == selected_before

        # The classification itself is distinct from UNAVAILABLE.
        plan = app._active_mutation_plan or _frozen_plan_for(app)
        outcome = app._classify_mutation_outcome(plan, None, False)
        assert outcome.cancelled_before_dispatch is True
        assert outcome.error_category is None
        assert outcome.status is not MutationStatus.APPLIED
        assert outcome.submitted_hashes == ()
        text = _format_result_text(outcome)
        assert "Cancelled before dispatch" in text
        assert "Unavailable" not in text


def _frozen_plan_for(app: Any) -> Any:
    return app.controller.build_bulk_plan(
        "pause", (HASH_A,), read=app.controller.collect_aim_read()
    )


def test_cancelled_before_dispatch_never_reports_success() -> None:
    """Pure classification check, no UI: a non-dispatched mutation is
    never APPLIED and never carries submitted hashes."""
    from qbit_core.features.torrents import build_bulk_action_plan_from_snapshot

    plan = build_bulk_action_plan_from_snapshot(
        [make_torrent(hash=HASH_A, name="Alpha", state="downloading")],
        "pause",
        (HASH_A,),
    )
    outcome = MutationUiResult.from_plan(
        plan,
        MutationStatus.CANCELLED,
        operation_id=1,
        cancelled_before_dispatch=True,
    )
    assert outcome.submitted_hashes == ()
    assert outcome.cancelled_before_dispatch is True
    assert outcome.error_category is None
    assert "submitted for" not in _format_result_text(outcome)


@pytest.mark.parametrize(
    ("refusal", "host_check_named"),
    [
        (qbittorrentapi.Unauthorized401Error, True),
        (qbittorrentapi.Forbidden403Error, False),
    ],
)
def test_the_refused_request_screen_names_the_host_check_on_a_401_only(
    refusal: type[Exception], host_check_named: bool
) -> None:
    from qbit_core.features.torrents import build_bulk_action_plan_from_snapshot

    plan = build_bulk_action_plan_from_snapshot(
        [make_torrent(hash=HASH_A, name="Alpha", state="downloading")],
        "pause",
        (HASH_A,),
    )
    category, message = _classify_mutation_error(refusal("server words"))
    outcome = MutationUiResult.from_plan(
        plan,
        MutationStatus.CANCELLED,
        operation_id=1,
        error_category=category,
        error_message=message,
    )

    text = _format_result_text(outcome)

    assert "Authentication failed" in text
    assert ("Host header" in text) is host_check_named
    assert "server words" not in text

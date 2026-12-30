"""An answer that arrives late is never shown under another torrent, and never
over a newer one."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from qbit_ops.tui.canvas.app import CanvasApp
from tests.canvas_app import SIZE, app_on, screen_of, settled, until
from tests.canvas_library import library_client, torrent
from tests.support import FakeQbitClient

pytestmark = pytest.mark.tui


def _tracker(host: str) -> list[dict[str, Any]]:
    return [{"url": f"http://{host}/announce", "status": 2, "msg": ""}]


def _client() -> FakeQbitClient:
    return library_client(
        torrents=[torrent(n) for n in (1, 2)],
        trackers_by_hash={
            torrent(1)["hash"]: _tracker("alpha.example"),
            torrent(2)["hash"]: _tracker("beta.example"),
        },
    )


class _Held:
    """One read of a detail, made at once and handed back when told."""

    def __init__(self) -> None:
        self.asked, self.answer = threading.Event(), threading.Event()


def _hold_details(app: CanvasApp, count: int) -> list[_Held]:
    """The first `count` reads of a detail are held, the others are not."""
    real = app.controller.collect_torrent_detail
    reads = [_Held() for _ in range(count)]
    waiting = iter(reads)

    def read(torrent_hash: str) -> Any:
        held = next(waiting, None)
        read_then = real(torrent_hash)
        if held is not None:
            held.asked.set()
            held.answer.wait(10)
        return read_then

    app.controller.collect_torrent_detail = read  # type: ignore[method-assign]
    return reads


@pytest.mark.parametrize("moving", [("down",), ("escape", "down", "enter")])
async def test_a_late_detail_is_not_shown_under_another_torrent(
    moving: tuple[str, ...],
) -> None:
    app = app_on(_client())
    late, following = _hold_details(app, 2)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        await until(pilot, lambda: "example-1.iso" in screen_of(app))
        await pilot.press("enter")
        await until(pilot, late.asked.is_set)
        await pilot.press(*moving)
        await pilot.pause()

        # The next read starts once the late answer has been applied.
        late.answer.set()
        await until(pilot, following.asked.is_set)
        await pilot.pause()
        assert "alpha.example" not in screen_of(app)

        following.answer.set()
        await until(pilot, lambda: "beta.example" in screen_of(app))
        assert "alpha.example" not in screen_of(app)


async def test_a_detail_read_again_wins_over_the_read_still_under_way() -> None:
    client = _client()
    app = app_on(client)
    (held,) = _hold_details(app, 1)
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("2")
        await until(pilot, lambda: "example-1.iso" in screen_of(app))
        await pilot.press("enter")
        await until(pilot, held.asked.is_set)
        client.trackers_by_hash[torrent(1)["hash"]] = _tracker("gamma.example")

        await pilot.press("r")
        held.answer.set()
        await until(pilot, lambda: "gamma.example" in screen_of(app))
        await settled(pilot, app)

        assert "gamma.example" in screen_of(app)
        assert "alpha.example" not in screen_of(app)

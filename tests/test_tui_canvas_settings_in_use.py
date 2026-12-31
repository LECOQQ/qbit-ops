"""The proxy of the instance in use while the canvas tries another address."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from textual import events

from qbit_ops import config, connecting
from qbit_ops.app_services import create_qbit_client
from qbit_ops.config import _forget_project_env_history
from qbit_ops.tui.canvas.app import CanvasApp, connect_instance
from tests.canvas_library import HOST
from tests.test_qbit_client import _FakeQbit
from tests.test_tui_canvas_instances import (
    KEY,
    SIZE,
    _address,
    _until,
    _without_shared_settings,
    server,
    target,
)

pytestmark = pytest.mark.tui

__all__ = ["server", "target"]


@pytest.fixture
def others() -> Iterator[tuple[_FakeQbit, _FakeQbit, _FakeQbit]]:
    """The proxy in use, the one the file names afterwards, and the address
    typed into the sheet."""
    fakes = (_FakeQbit(), _FakeQbit(), _FakeQbit())
    yield fakes
    for fake in fakes:
        fake.close()


@pytest.mark.parametrize("launched", ["home", "nas"])
def test_an_instance_opened_later_uses_its_own_proxy(
    launched: str, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The shell names another `home` than the file, whose proxy is then for
    `nas` alone, whichever one the session started on."""
    _without_shared_settings(monkeypatch)
    home, nas, proxy = _FakeQbit(), _FakeQbit(), _FakeQbit()
    monkeypatch.setenv("QBIT_HOME_HOST", _address(home))
    monkeypatch.setenv("QBIT_HOME_API_KEY", KEY)
    target.parent.mkdir(parents=True)
    target.write_text(
        "QBIT_INSTANCES=home,nas\n"
        "QBIT_HOME_HOST=http://home.invalid:8080\n"
        f"QBIT_NAS_HOST={_address(nas)}\n"
        f"QBIT_NAS_API_KEY={KEY}\n"
        f"HTTP_PROXY={_address(proxy)}\n"
    )
    target.chmod(0o600)
    config.select_instance(launched)
    try:
        config.load_qbit_config()

        for name in ("home", "nas"):
            factory, _ = connect_instance(name)
            factory()

        assert home.requests
        assert not nas.requests
        assert proxy.requests
        for _, address in proxy.requests:
            assert address.startswith(_address(nas))
    finally:
        for fake in (home, nas, proxy):
            fake.close()


def _holding_its_first_read(
    fake: _FakeQbit, monkeypatch: pytest.MonkeyPatch
) -> tuple[threading.Event, threading.Event]:
    """Set once asked, and what lets the answer go."""
    asked, answer = threading.Event(), threading.Event()
    answered = fake._answer_to

    def slow(request: Any, body: bytes, cookie: str | None) -> Any:
        if request[0] == "GET" and not asked.is_set():
            asked.set()
            answer.wait()
        return answered(request, body, cookie)

    monkeypatch.setattr(fake, "_answer_to", slow)
    return asked, answer


@pytest.mark.parametrize("ending", ["refused", "escaped"])
async def test_a_try_never_changes_the_proxy_of_the_instance_in_use(
    ending: str,
    target: Path,
    server: _FakeQbit,
    others: tuple[_FakeQbit, _FakeQbit, _FakeQbit],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before, after, moved = others
    _without_shared_settings(monkeypatch)
    monkeypatch.setenv("XDG_STATE_HOME", str(target.parent.parent / "state"))
    # The test alone ends the read and the try, never a delay.
    monkeypatch.setattr(connecting, "TRY_SECONDS", 3600.0)
    patient = partial(create_qbit_client, request_timeout=3600.0)
    connection = f"QBIT_HOST={_address(server)}\nQBIT_API_KEY={KEY}\n"
    target.parent.mkdir(parents=True)
    target.write_text(f"{connection}HTTP_PROXY={_address(before)}\n")
    target.chmod(0o600)
    asked, answer = _holding_its_first_read(before, monkeypatch)
    tried, verdict = _holding_its_first_read(after, monkeypatch)
    held = threading.Event()

    try:
        config.load_qbit_config()
        app = CanvasApp(
            client_factory=patient, host=HOST, refresh_interval=3600.0
        )
        wait = app._may_send.wait

        def asked_to_wait(timeout: float | None = None) -> bool:
            if not app._may_send.is_set():
                held.set()
            return wait(timeout)

        monkeypatch.setattr(app._may_send, "wait", asked_to_wait)
        async with app.run_test(size=SIZE) as pilot:
            await _until(pilot, asked.is_set)
            await _until(pilot, lambda: app.instances.value is not None)
            # The file is changed by hand to name another server behind
            # another proxy, then the sheet opened on it.
            target.write_text(
                f"QBIT_HOST={_address(moved)}\nQBIT_API_KEY={KEY}\n"
                f"HTTP_PROXY={_address(after)}\n"
            )
            await pilot.press("o", "e")
            await pilot.pause()
            # Read first: a failure must not print the environment.
            opened = os.environ.get("HTTP_PROXY")
            assert opened == _address(before)

            await pilot.press("down", "down", "down")
            app.canvas.post_message(events.Paste(KEY))
            await pilot.press("enter")
            # The try goes through what the file gives now.
            await _until(pilot, tried.is_set)
            sent = len(after.requests)
            read = len(before.requests)

            def left() -> tuple[int, int]:
                return len(before.requests), len(after.requests)

            answer.set()
            await _until(pilot, lambda: held.is_set() or left() != (read, sent))

            assert left() == (read, sent)
            if ending == "escaped":
                await pilot.press("escape")
            else:
                after.revoked = True
                verdict.set()
            await _until(pilot, app._may_send.is_set)

            # What the read under way asks next, once the try is over.
            await _until(pilot, lambda: len(before.requests) > read)
            assert len(after.requests) == sent
            # Nothing went past a proxy.
            assert not server.requests and not moved.requests
    finally:
        answer.set()
        verdict.set()
        _forget_project_env_history()

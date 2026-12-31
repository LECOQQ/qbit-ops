"""Holding a call of a test double until a test lets it go."""

from __future__ import annotations

import math
import threading
import time
from typing import Any

from qbit_ops.tui.state import TuiController

#: Wide: a loaded machine is slow, and a test that passes waits for none of it.
PATIENCE = 30.0


class Held:
    """`owner.name`, which answers only once released."""

    def __init__(
        self, owner: Any, name: str, log: list[str] | None = None
    ) -> None:
        answer = getattr(owner, name)
        self.entered = threading.Event()
        self.released = threading.Event()

        def held(*args: Any, **kwargs: Any) -> Any:
            if log is not None:
                log.append(f"+{name}")
            self.entered.set()
            assert self.released.wait(PATIENCE)
            try:
                return answer(*args, **kwargs)
            finally:
                if log is not None:
                    log.append(f"-{name}")

        setattr(owner, name, held)


class _Lock:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.waited = threading.Event()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if self._lock.acquire(blocking=False):
            return True
        if not blocking:
            return False
        self.waited.set()
        until = math.inf if timeout < 0 else time.monotonic() + timeout
        # Slow to wake: a thread that asks again at once comes first.
        while not self._lock.acquire(blocking=False):
            if time.monotonic() >= until:
                return False
            time.sleep(0.01)
        return True

    def release(self) -> None:
        self._lock.release()

    def __enter__(self) -> None:
        self.acquire()

    def __exit__(self, *_: object) -> None:
        self.release()


def watched_turns(controller: TuiController) -> threading.Event:
    """Set once a request of `controller` has to wait for another to end.
    To call before any request is under way."""
    lock = _Lock()
    controller._remote_lock = lock  # type: ignore[assignment]
    return lock.waited

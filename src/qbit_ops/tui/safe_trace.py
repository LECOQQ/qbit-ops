"""What the TUI prints when it crashes."""

from __future__ import annotations

import rich
from rich.segment import Segments
from rich.traceback import Traceback
from textual.app import App


class SafeTraceApp(App[None]):
    """An application whose crash trace leaves the local variables out:
    they may hold a password or an announce URL."""

    def _fatal_error(self) -> None:
        # Replaces a private method of Textual, so a test crashes the app
        # and reads what is printed.
        self.bell()
        trace = Traceback(show_locals=False, width=None, suppress=[rich])
        self._exit_renderables.append(
            Segments(self.console.render(trace, self.console.options))
        )
        self._close_messages_no_wait()

"""The canvas TUI without its terminal: one page, one window, one image.

It takes the time, keys and pointer as plain values and gives a `Frame`
back, so everything but `app.py` is tested without Textual.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from qbit_ops.tui.canvas.chrome import (
    Corner,
    Hint,
    Zone,
    draw_corner,
    draw_footer,
    draw_tabs,
)
from qbit_ops.tui.canvas.colours import stepped
from qbit_ops.tui.canvas.frame import Frame, clipped
from qbit_ops.tui.canvas.pages.overview import OverviewPage
from qbit_ops.tui.canvas.pages.pending import (
    HistoryPage,
    SpacePage,
    TrackersPage,
)
from qbit_ops.tui.canvas.pages.torrents import TorrentsPage
from qbit_ops.tui.canvas.palettes import DEFAULT_PALETTE, PALETTES
from qbit_ops.tui.canvas.stage import MOVING, Page, Stage
from qbit_ops.tui.canvas.window import Window
from qbit_ops.tui.canvas.windows.help import HelpWindow
from qbit_ops.tui.canvas.windows.star import StarWindow
from qbit_ops.tui.canvas.windows.statistics import StatisticsWindow
from qbit_ops.tui.canvas.windows.theme import ThemeWindow
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import ConnectionState, TuiController

MIN_WIDTH, MIN_HEIGHT = 120, 36

ALWAYS = (Hint("i", "Stats"), Hint("*", "Star"), Hint("t", "Theme"))

#: The digits of an AZERTY keyboard, without shift.
_AZERTY_DIGITS = {
    "&": "1",
    "é": "2",  # ai-hygiene: allow-french-in-src
    '"': "3",
    "'": "4",
    "(": "5",
}

#: The most a page moves in one image. Above the longest `pace`, so that
#: only a suspended terminal is held back.
_LONGEST_STEP = 2.0

_FADE = 0.5
#: How a page steps back while what it shows is old.
_OLD = 0.5

_LOST: Mapping[ConnectionState, str] = {
    ConnectionState.RECONNECTING: "No answer from qBittorrent",
    ConnectionState.AUTH_FAILED: "Login refused",
    ConnectionState.CONFIG_FAILED: "Not configured",
    ConnectionState.HALTED: "Internal error",
}


class Shell:
    """Own the pages, and hand them what the operator does."""

    def __init__(
        self,
        controller: TuiController,
        *,
        theme: str = DEFAULT_PALETTE,
        calm: bool = False,
        keep_theme: Callable[[str], bool] = lambda name: True,
    ) -> None:
        self.stage = Stage(
            controller=controller,
            calm=calm,
            palette=PALETTES.get(theme, PALETTES[DEFAULT_PALETTE]),
            go_to=self.go_to,
            keep_theme=keep_theme,
        )
        self.pages: tuple[Page, ...] = (
            OverviewPage(self.stage),
            TorrentsPage(self.stage),
            TrackersPage(self.stage),
            SpacePage(self.stage),
            HistoryPage(self.stage),
        )
        self.current = 0
        self.finished = False
        self._zones: list[Zone] = []
        self._held: Page | None = None
        self._lost_at: float | None = None
        self._changed_at = -1.0

    @property
    def page(self) -> Page:
        return self.pages[self.current]

    # -- time ----------------------------------------------------------------

    def advance(self, now: float) -> None:
        """Bring everything to `now`, a monotonic reading in seconds."""
        dt = max(0.0, min(_LONGEST_STEP, now - self.stage.now))
        self.stage.now = now
        for page in self.pages:
            page.advance(dt)
        lost = self.stage.state.connection in _LOST
        if lost != (self._lost_at is not None):
            self._lost_at = now if lost else None
            self._changed_at = now

    def pace(self) -> float:
        """Seconds until the image may change with nothing done."""
        if self._held or self.stage.now - self._changed_at < _FADE:
            return MOVING
        window = self.stage.window
        if window is not None and window.age < 1.0:
            return MOVING
        return self.page.pace()

    # -- the image -------------------------------------------------------------

    def draw(self, width: int, height: int) -> Frame:
        frame = Frame(width, height, self.stage.palette)
        self._zones = []
        if width < MIN_WIDTH or height < MIN_HEIGHT:
            said = (
                f"qbit-ops needs {MIN_WIDTH} x {MIN_HEIGHT}, "
                f"this window is {width} x {height}"
            )
            said = clipped(said, width)
            frame.write_centred(0, height // 2, width, said)
            return frame
        self._zones += self.page.draw(frame)
        self._draw_loss(frame)
        self._draw_notice(frame)
        window = self.stage.window
        hints = self.page.hints()
        if window is not None:
            window.draw(frame)
            hints = window.hints()
        starts = draw_tabs(
            frame, [page.title for page in self.pages], self.current
        )
        draw_corner(frame, self._corner(), starts[-1])
        busy = window is not None or self.page.typing
        always = () if busy else ALWAYS
        for start, end, key in draw_footer(frame, hints, always):
            if len(key) == 1 or key in ("enter", "esc"):
                name = "escape" if key == "esc" else key
                self._zones.append(
                    Zone(
                        start,
                        height - 1,
                        end,
                        height,
                        lambda name=name: self.press_key(name),
                    )
                )
        if window is None:
            for number, start in enumerate(starts[:-1]):
                self._zones.append(
                    Zone(
                        start - 1,
                        0,
                        starts[number + 1] - 2,
                        2,
                        lambda number=number: self._show(number),
                    )
                )
        else:
            self._zones = [
                *window.zones,
                *(zone for zone in self._zones if zone.top == height - 1),
            ]
        frame.close()
        return frame

    def _corner(self) -> Corner:
        state, palette = self.stage.state, self.stage.palette
        name = "qBittorrent"
        if state.status is not None and state.status.host:
            name = visible(state.status.host).partition("://")[2] or name
        elif state.connection is ConnectionState.CONNECTING:
            name = "Connecting"
        if state.connection in _LOST:
            return Corner(name, "×", palette.error)
        if state.connection is ConnectionState.CONNECTING:
            return Corner(name, "○", palette.faint)
        # What waits in the library is said by the page: this is whether
        # the instance itself works.
        stats = state.instance_stats
        reachable = stats is None or stats.connection_status == "connected"
        return Corner(name, "●", palette.ok if reachable else palette.warning)

    def _draw_loss(self, frame: Frame) -> None:
        """Without an answer, the page steps back: it is the last one read."""
        state, since = self.stage.state, self.stage.now - self._changed_at
        part = 1.0 if self.stage.calm else stepped(since / _FADE)
        if self._lost_at is None:
            part = 1 - part
        if part > 0:
            height = frame.height - 5
            frame.recede(0, 2, frame.width, height, _OLD * part)
        if state.connection not in _LOST:
            return
        row, palette = frame.height - 3, frame.palette
        frame.clear(0, row, frame.width, 1)
        x = frame.write(2, row, "×", palette.error, bold=True) + 1
        said = _LOST[state.connection]
        x = frame.write(x, row, said) + 2
        if state.last_error is not None:
            why = clipped(
                visible(state.last_error.message), frame.width - x - 2
            )
            frame.write(x, row, why, palette.faint)

    def _draw_notice(self, frame: Frame) -> None:
        said, lost = self.stage.notice, self.stage.state.connection in _LOST
        if not said or lost:
            return
        row, palette = frame.height - 3, frame.palette
        frame.clear(0, row, frame.width, 1)
        x = frame.write(2, row, "!", palette.warning, bold=True) + 1
        frame.write(x, row, clipped(said, frame.width - x - 2))

    # -- keys and pointer ------------------------------------------------------

    def press_key(self, key: str) -> None:
        if self.stage.window is None and self.page.typing:
            self.page.press_key(key)
            return
        key = _AZERTY_DIGITS.get(key, key)
        key = key.lower() if len(key) == 1 else key
        window = self.stage.window
        if window is not None:
            if not window.press_key(key) and key == "q":
                self.finished = True
            return
        if self.page.press_key(key):
            return
        if key == "q":
            self.finished = True
        elif key.isdecimal() and 1 <= int(key) <= len(self.pages):
            self._show(int(key) - 1)
        elif key in ("shift+left", "shift+right"):
            step = 1 if key == "shift+right" else -1
            self._show((self.current + step) % len(self.pages))
        elif key == "/":
            self.go_to("Torrents")
            self.page.press_key(key)
        else:
            self._open(key)

    def paste(self, text: str) -> None:
        if self.stage.window is None:
            self.page.paste(text)

    def _open(self, key: str) -> None:
        stage = self.stage
        windows: Mapping[str, Callable[[], Window]] = {
            "i": lambda: StatisticsWindow(stage),
            "t": lambda: ThemeWindow(stage),
            "*": lambda: StarWindow(stage),
            "?": lambda: HelpWindow(stage, self.pages, self.current),
            "f1": lambda: HelpWindow(stage, self.pages, self.current),
        }
        if key in windows:
            stage.show(windows[key]())

    def go_to(self, title: str, key: str = "") -> None:
        self._show([page.title for page in self.pages].index(title))
        if key:
            self.page.open_on(key)

    def _show(self, number: int) -> None:
        self.stage.close()
        self.page.leave()
        self.current = number

    def press(self, x: int, y: int) -> None:
        """The button went down."""
        for zone in reversed(self._zones):
            if zone.holds(x, y):
                zone.press()
                return
        if self.stage.window is None and y >= 2 and self.page.grab(x, y):
            self._held = self.page

    def drag(self, x: int, y: int) -> None:
        """To the page that was grabbed, even if another one shows now."""
        if self._held is not None:
            self._held.drag(x, y)

    def release(self, x: int, y: int) -> None:
        if self._held is not None:
            self._held.release(x, y)
            self._held = None

    def scroll(self, step: int) -> None:
        self.press_key("down" if step > 0 else "up")

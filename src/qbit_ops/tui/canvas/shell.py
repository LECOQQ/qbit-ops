"""The canvas TUI without its terminal: one page, one window, one image.

It takes the time, keys and pointer as plain values and gives a `Frame`
back, so everything but `app.py` is tested without Textual.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager

from qbit_ops.tui.canvas import narrow, together
from qbit_ops.tui.canvas.chrome import (
    LOST,
    Corner,
    Hint,
    Zone,
    draw_corner,
    draw_footer,
    draw_tabs,
    health,
)
from qbit_ops.tui.canvas.colours import stepped
from qbit_ops.tui.canvas.frame import Frame, clipped, spelled, width_of
from qbit_ops.tui.canvas.pages.history import HistoryPage
from qbit_ops.tui.canvas.pages.overview import OverviewPage
from qbit_ops.tui.canvas.pages.space import SpacePage
from qbit_ops.tui.canvas.pages.torrents import TorrentsPage
from qbit_ops.tui.canvas.pages.trackers import TrackersPage
from qbit_ops.tui.canvas.pages.welcome import WelcomePage
from qbit_ops.tui.canvas.palettes import DEFAULT_PALETTE, PALETTES
from qbit_ops.tui.canvas.stage import (
    MOVING,
    Instance,
    Page,
    Stage,
    hold_nothing,
    never_reads,
    run_now,
)
from qbit_ops.tui.canvas.window import Window
from qbit_ops.tui.canvas.windows.add import AddWindow, as_source
from qbit_ops.tui.canvas.windows.connection import Connected, ConnectWindow
from qbit_ops.tui.canvas.windows.help import HelpWindow
from qbit_ops.tui.canvas.windows.instances import (
    InstanceMenu,
    InstancesWindow,
)
from qbit_ops.tui.canvas.windows.settings import SettingsWindow
from qbit_ops.tui.canvas.windows.star import BugWindow, StarWindow
from qbit_ops.tui.canvas.windows.statistics import StatisticsWindow
from qbit_ops.tui.canvas.windows.theme import ThemeWindow
from qbit_ops.tui.canvas.windows.undo import undo_latest
from qbit_ops.tui.state import ConnectionState, TuiController
from qbit_ops.tui_preferences import load_tui_preferences

ALWAYS = (
    Hint("*", "Star"),
    Hint("i", "Stats"),
    Hint("t", "Theme"),
    Hint("q", "Quit"),
)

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

#: The states a connection typed again can end.
_MENDED = (ConnectionState.AUTH_FAILED, ConnectionState.CONFIG_FAILED)
#: What to press in such a state: every second part is a key.
_TO_EDIT = ("", "o", " then ", "e", " Edit Connection")
_TO_EDIT_ONE_OF_SEVERAL = ("", "o", ", ", *_TO_EDIT[1:])
_TO_CHOOSE = ("", "o", " Choose an Instance")


class Shell:
    """Own the pages, and hand them what the operator does."""

    def __init__(
        self,
        controller: TuiController,
        *,
        theme: str = DEFAULT_PALETTE,
        calm: bool = False,
        keep_theme: Callable[[str], bool] = lambda name: True,
        run: Callable[..., bool] = run_now,
        refresh: Callable[[], None] = lambda: None,
        leaving: Callable[[], bool] = lambda: False,
        read: Callable[..., bool] = run_now,
        copy: Callable[[str], bool] = lambda text: False,
        interval: float = 5.0,
        retime: Callable[[float], None] = lambda seconds: None,
        choose_history: Callable[[bool], None] = lambda recording: None,
        forget_peers: Callable[[], None] | None = None,
        hold: Callable[
            [Callable[[], bool]], AbstractContextManager[object]
        ] = hold_nothing,
        first_run: Connected | None = None,
        instances: Callable[[], Sequence[Instance]] = tuple,
        show_instance: Callable[[str], None] = lambda name: None,
        look: Callable[[], None] = lambda: None,
        leave: Callable[..., None] = lambda typed: None,
        connected: Connected = lambda typed, saved, version: None,
        member: Callable[[str], TuiController] | None = None,
        scan: Callable[..., bool] = never_reads,
        recount: Callable[..., bool] = run_now,
    ) -> None:
        kept = load_tui_preferences()
        self.stage = Stage(
            controller=controller,
            # A choice made in Settings comes before what the terminal asks.
            calm=calm if kept.motion is None else not kept.motion,
            palette=PALETTES.get(theme, PALETTES[DEFAULT_PALETTE]),
            go_to=self.go_to,
            keep_theme=keep_theme,
            run=run,
            refresh=refresh,
            leaving=leaving,
            read=read,
            copy=copy,
            interval=interval,
            retime=retime,
            choose_history=choose_history,
            peers_by_country=kept.peers_by_country is not False,
            forget_peers=forget_peers or controller.forget_peers,
            quit=self._finish,
            hold=hold,
            instances=instances,
            show_instance=show_instance,
            look=look,
            leave=leave,
            connected=connected,
            member=member,
            scan=scan,
            recount=recount,
        )
        self.pages: tuple[Page, ...] = (
            OverviewPage(self.stage),
            TorrentsPage(self.stage),
            TrackersPage(self.stage),
            SpacePage(self.stage),
            HistoryPage(self.stage),
        )
        self.stage.openable = tuple(page.title for page in self.pages)
        self.current = next(
            (
                number
                for number, title in enumerate(self.stage.openable)
                if title.lower() == kept.open_on
            ),
            0,
        )
        #: In place of the tabs while an install has no connection.
        self.welcome: WelcomePage | None = None
        if first_run is not None:
            self.welcome = WelcomePage(self.stage)
            sheet = ConnectWindow(
                self.stage, connected=first_run, first_run=True
            )
            self.stage.show(sheet)
        (self.welcome or self.pages[self.current]).shown = True
        self.finished = False
        #: Whether the last image was drawn. Nothing acts unseen.
        self._fits = True
        #: The size of the last image.
        self._size: tuple[int, int] | None = None
        self._zones: list[Zone] = []
        self._held: Page | None = None
        self._lost_at: float | None = None
        self._changed_at = -1.0

    @property
    def page(self) -> Page:
        return self.welcome or self.pages[self.current]

    def _finish(self) -> None:
        self.finished = True

    # -- time ----------------------------------------------------------------

    def advance(self, now: float) -> None:
        """Bring everything to `now`, a monotonic reading in seconds."""
        dt = max(0.0, min(_LONGEST_STEP, now - self.stage.now))
        self.stage.now = now
        for page in (*self.pages, *([self.welcome] if self.welcome else ())):
            page.advance(dt)
        window = self.stage.window
        if window is not None and window.moved():
            self.stage.close()
            self.stage.warn(
                "The address of qBittorrent changed: the window was closed."
            )
            window = None
        if window is not None:
            window.advance()
            if window.arming is not None:
                window.arming.step()
        if not self._fits:
            self.stage.hold_notice()
        lost = together.connection(self.stage) in LOST
        if lost != (self._lost_at is not None):
            self._lost_at = now if lost else None
            self._changed_at = now

    def pace(self) -> float:
        """Seconds until the image may change with nothing done."""
        if self._held or self.stage.now - self._changed_at < _FADE:
            return MOVING
        window = self.stage.window
        pace = self.page.pace()
        return pace if window is None else min(pace, window.pace())

    # -- the image -------------------------------------------------------------

    def draw(self, width: int, height: int) -> Frame:
        frame = Frame(width, height, self.stage.palette)
        self._zones = []
        self._fits = width >= narrow.MIN_WIDTH and height >= narrow.MIN_HEIGHT
        if (width, height) != self._size:
            self._size = (width, height)
            # What a window offers may be elsewhere: it is read again.
            window = self.stage.window
            if window is not None and window.arming is not None:
                window.arming.reset()
        if not self._fits:
            if self.stage.window is not None:
                self.stage.window.hidden()
            said = (
                f"qbit-ops needs {narrow.MIN_WIDTH} x {narrow.MIN_HEIGHT}, "
                f"this window is {width} x {height}"
            )
            row = (height - 1) // 2
            frame.write_centred(0, row, width, clipped(said, width))
            ways = "q Quit"
            if self._closes() and width >= 20:
                ways = f"esc Close   {ways}"
            faint = frame.palette.faint
            frame.write_centred(0, row + 1, width, ways, faint)
            return frame
        self._zones += self.page.draw(frame)
        if self.welcome is None:
            self._draw_loss(frame)
        self._draw_notice(frame)
        starts: list[int] = []
        if self.welcome is None:
            titles = [page.title for page in self.pages]
            starts = draw_tabs(frame, titles, self.current)
            left = draw_corner(frame, self._corner(), starts[-1])
            corner = Zone(left, 0, width, 2, lambda: self.press_key("o"))
            self._zones.append(corner)
        window = self.stage.window
        hints = self.page.hints()
        if window is not None:
            # The bar steps back with the page. Without an answer its first
            # line stays lit: the corner is what says so.
            window.draw(frame, top=int(together.connection(self.stage) in LOST))
            hints = window.hints()
        busy = window is not None or self.page.typing
        always = () if busy else narrow.everywhere(ALWAYS, width)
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

    def _closes(self) -> bool:
        """Whether a window is open above a page: leaving the first sheet
        leaves the TUI."""
        return self.stage.window is not None and self.welcome is None

    def _corner(self) -> Corner:
        if together.shown(self.stage):
            return together.corner(self.stage)
        state, rows = self.stage.state, self.stage.instances()
        shown = next((each.name for each in rows if each.current), None)
        name = "qBittorrent"
        # One instance that was never named is known by its address.
        if shown is not None and (len(rows) > 1 or shown != "default"):
            name = spelled(shown)
        elif state.status is not None and state.status.host:
            name = spelled(state.status.host).partition("://")[2] or name
        elif state.connection is ConnectionState.CONNECTING:
            name = "Connecting"
        return Corner(name, *health(state, self.stage.palette))

    def _draw_loss(self, frame: Frame) -> None:
        """Without an answer, the page steps back: it is the last one read."""
        state, since = self.stage.state, self.stage.now - self._changed_at
        part = 1.0 if self.stage.calm else stepped(since / _FADE)
        if self._lost_at is None:
            part = 1 - part
        if part > 0:
            height = frame.height - 5
            frame.recede(0, 2, frame.width, height, _OLD * part)
        if together.connection(self.stage) not in LOST:
            return
        row, palette = frame.height - 3, frame.palette
        frame.clear(0, row, frame.width, 1)
        x = frame.write(2, row, "×", palette.error, bold=True) + 1
        said = LOST[state.connection]
        x = frame.write(x, row, said) + 2
        error = state.last_error
        why = "" if error is None else spelled(error.message)
        if state.connection is ConnectionState.SESSION_ENDED:
            # The refusal names settings to check: nothing says they are wrong.
            why = "Signing in again."
        end = frame.width - 2
        # Over a window or a filter being typed, the same keys do else.
        busy = self.stage.window is not None or self.page.typing
        if state.connection in _MENDED and not busy:
            end = self._write_way_back(frame, row, x + width_of(why))
        frame.write(x, row, clipped(why, end - x), palette.faint)

    def _write_way_back(self, frame: Frame, row: int, taken: int) -> int:
        """The keys which lead to the connection, after the reason when it
        ends at `taken` with room left, else on the line above. Returns where
        the reason has to end."""
        if together.shown(self.stage):
            parts = _TO_CHOOSE
        elif len(self.stage.instances()) > 1:
            parts = _TO_EDIT_ONE_OF_SEVERAL
        else:
            parts = _TO_EDIT
        end = frame.width - 2
        x = end - width_of("".join(parts))
        if taken <= x - 3:
            end = x - 3
        else:
            row -= 1
            frame.clear(0, row, frame.width, 1)
        for number, part in enumerate(parts):
            key = number % 2 == 1
            x = frame.write(x, row, part, frame.palette.soft, bold=key)
        return end

    def _draw_notice(self, frame: Frame) -> None:
        """What was just done comes before a lost connection, which the
        corner tells too."""
        said = self.stage.notice
        if said is None:
            return
        row, palette = frame.height - 3, frame.palette
        frame.clear(0, row, frame.width, 1)
        sign, ink = ("✓", palette.ok) if said.good else ("!", palette.warning)
        x = frame.write(2, row, sign, ink, bold=True) + 1
        offered = said.undo if self._offers_undo() else ""
        gesture = f"Undo {offered}"
        room = frame.width - x - 2 - (len(gesture) + 5 if offered else 0)
        x = frame.write(x, row, clipped(said.text, room))
        if offered:
            start = x + 3
            x = frame.write(start, row, "u", palette.soft, bold=True) + 1
            end = frame.write(x, row, gesture, palette.soft)
            self._zones.append(
                Zone(start, row, end, row + 1, lambda: self.press_key("u"))
            )

    def _offers_undo(self) -> bool:
        """Whether `u` means the latest change where the user is."""
        if self.stage.window is not None or self.page.typing:
            return False
        return not isinstance(self.page, HistoryPage)

    # -- keys and pointer ------------------------------------------------------

    def press_key(self, key: str) -> None:
        window = self.stage.window
        front = window or self.page
        if not self._fits:
            # No field is on screen to type in.
            if key == "q" and self.welcome is None:
                self.finished = True
            elif key in ("q", "escape") and window is not None:
                window.press_key("escape")
            return
        self._heard()
        # Before the field of a search: it is not a character.
        if window is None and key == "ctrl+r":
            self.page.reset()
            self.stage.warn(
                "This page is back to how it opens. Nothing else changed."
            )
            return
        if front.typing:
            front.press_key(key)
            return
        key = _AZERTY_DIGITS.get(key, key)
        key = key.lower() if len(key) == 1 else key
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
        window = self.stage.window
        if not self._fits:
            return
        if window is not None or self.page.typing:
            (window or self.page).paste(text)
        elif as_source(text):
            self.stage.show(AddWindow(self.stage, text))

    def _open(self, key: str) -> None:
        stage = self.stage
        if key == "u" and self._offers_undo():
            undo_latest(stage)
            return
        windows: Mapping[str, Callable[[], Window]] = {
            "+": lambda: AddWindow(stage),
            "i": lambda: StatisticsWindow(stage),
            ",": lambda: SettingsWindow(stage),
            "t": lambda: ThemeWindow(stage),
            "*": lambda: StarWindow(stage),
            "!": lambda: BugWindow(stage),
            "?": lambda: HelpWindow(stage, self.pages, self.current),
            "f1": lambda: HelpWindow(stage, self.pages, self.current),
            # One instance leaves nothing to choose.
            "o": lambda: (
                InstancesWindow(stage)
                if len(stage.instances()) == 1
                else InstanceMenu(stage)
            ),
        }
        if key in windows:
            stage.show(windows[key]())
        if key == "o":
            stage.look()

    def go_to(self, title: str, key: str = "") -> None:
        self._show([page.title for page in self.pages].index(title))
        if key:
            self.page.open_on(key)

    def _show(self, number: int) -> None:
        self.stage.close()
        left = self.pages[self.current]
        left.leave()
        if number != self.current:
            left.gone()
        left.shown = False
        self.current = number
        shown = self.pages[number]
        shown.shown = True
        # What it left aside while hidden, before it is drawn.
        shown.advance(0)

    def _heard(self) -> None:
        """A key or a click: a window still waiting to be read waits more."""
        window = self.stage.window
        if window is not None and window.arming is not None:
            window.arming.heard()

    def press(self, x: int, y: int) -> None:
        """The button went down."""
        self._heard()
        for zone in reversed(self._zones):
            if zone.holds(x, y):
                zone.press()
                return
        if not self._fits or self.stage.window is not None:
            return
        if y >= 2 and self.page.grab(x, y):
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

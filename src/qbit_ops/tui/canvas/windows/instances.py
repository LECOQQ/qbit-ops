"""The configured instances: the menu under their corner, and the window
that manages them."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from functools import partial
from typing import NamedTuple

from qbit_core.features.status import InstanceStats
from qbit_core.shared.parsers import format_byte_rate, format_bytes
from qbit_ops.connecting import current_connection
from qbit_ops.tui.canvas.chrome import LOST, Hint, Zone, health
from qbit_ops.tui.canvas.colours import Colour
from qbit_ops.tui.canvas.figures import counted, time_left
from qbit_ops.tui.canvas.frame import Frame, clipped
from qbit_ops.tui.canvas.limits import (
    LIMITS_HINT,
    switch_limits,
    unreachable,
)
from qbit_ops.tui.canvas.queue import QueueReads, queue_said
from qbit_ops.tui.canvas.stage import STILL, Instance, Stage
from qbit_ops.tui.canvas.strokes import figure
from qbit_ops.tui.canvas.window import (
    Switch,
    Value,
    Window,
    draw_box,
    draw_group,
    highlight,
)
from qbit_ops.tui.canvas.windows.backup import BackUpWindow, RestoreWindow
from qbit_ops.tui.canvas.windows.connection import ConnectWindow
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import ConnectionState, TuiController, TuiState

#: Why an instance gives nothing, in the few words of a row.
_SILENT = dict(
    zip(
        LOST,
        ("no answer", "login refused", "not configured", "stopped"),
        strict=True,
    )
)
#: Samples looked back for a rate: the newest one is still being asked.
_RATES_HOLD = 5
#: As long as a notice stays: what it takes to read that a change was not
#: confirmed.
_UNSURE_SECONDS = 6.0
#: The cursor on the entry under the instances: no instance can be named so.
_ENTRY = "+"
#: What the window takes around its rows, and the rows of one column.
_AROUND_THE_ROWS, _DETAILS = 20, 6
_NOTHING = "–"


def rates(state: TuiState) -> tuple[int, int] | None:
    """What an instance sends and receives, `None` when not measured."""
    history = state.rate_history
    newest = zip(
        history.uploads[-_RATES_HOLD:],
        history.downloads[-_RATES_HOLD:],
        strict=True,
    )
    for up, down in reversed(tuple(newest)):
        if up is not None and down is not None:
            return up, down
    return None


def _write_rates(
    frame: Frame,
    end: int,
    y: int,
    now: tuple[int, int],
    apart: int,
    lead: int,
) -> None:
    """Both directions, the second stopping before `end`, each sign
    `lead` columns before the end of its figure."""
    palette = frame.palette
    ramps: tuple[tuple[str, Colour], ...] = (
        ("↑", palette.upload[1]),
        ("↓", palette.download[1]),
    )
    for (sign, ink), rate, stop in zip(
        ramps, now, (end - apart, end), strict=True
    ):
        moves = ink if rate >= 1 else palette.faint
        frame.write(stop - lead, y, sign, moves)
        said = format_byte_rate(rate).replace("iB/s", "")
        figure(frame, stop, y, said, moves)


class _Listing(Window):
    """The instances, one entry under them, and a cursor over both. All
    are read while it is open."""

    watches_instances = True

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        #: The name under the cursor, the one on screen until it moves.
        self._under: str | None = None

    def pace(self) -> float:
        return min(super().pace(), STILL)

    def _cursor(self) -> str:
        rows = self.stage.instances()
        if self._under == _ENTRY or any(
            each.name == self._under for each in rows
        ):
            return str(self._under)
        return next((each.name for each in rows if each.current), _ENTRY)

    def press_key(self, key: str) -> bool:
        if key in ("up", "down", "tab", "shift+tab"):
            step = 1 if key in ("down", "tab") else -1
            names = [*(each.name for each in self.stage.instances()), _ENTRY]
            at = names.index(self._cursor())
            self._under = names[(at + step) % len(names)]
        elif key == "enter":
            self._confirm(self._cursor())
        elif key == "escape":
            self.stage.close()
        else:
            return False
        return True

    def _confirm(self, under: str) -> None:
        raise NotImplementedError

    def _show(self, name: str) -> None:
        self.stage.close()
        self.stage.show_instance(name)


class InstanceMenu(_Listing):
    """Changing instance in one gesture."""

    veil = 0.4

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        names = [len(each.name) for each in stage.instances()]
        self.width = max(38, 32 + max(names, default=0))

    def place(self, frame: Frame, width: int, height: int) -> tuple[int, int]:
        """Under the corner that opened it."""
        return frame.width - 2 - width, 3

    def draw(self, frame: Frame, top: int = 0) -> None:
        """The bar stays lit: the menu hangs from its corner."""
        super().draw(frame, top=2)

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        palette = frame.palette
        frame.write(x + 3, y, "Instances", palette.faint)
        frame.write(x + 3, y + 1, "─" * (width - 6), palette.line)
        rows, under = self.stage.instances(), self._cursor()
        line = y + 2
        if not rows:
            frame.write(x + 3, line, "Reading…", palette.faint)
            line += 1
        for each in rows:
            here = each.name == under
            if here:
                highlight(frame, x + 1, line, width - 2)
            self._draw_row(frame, x + 3, line, x + width - 3, each, here)
            press = partial(self._show, each.name)
            self.zones.append(Zone(x, line, x + width, line + 1, press))
            line += 1
        frame.write(x + 3, line, "─" * (width - 6), palette.line)
        line += 1
        here = under == _ENTRY
        if here:
            highlight(frame, x + 1, line, width - 2)
        frame.write(x + 3, line, "Manage Instances…", bold=here)
        ink = palette.text if here else palette.faint
        frame.write_right(x + width - 3, line, "o", ink)
        self.zones.append(Zone(x, line, x + width, line + 1, self._manage))
        return line + 1

    def _draw_row(
        self,
        frame: Frame,
        x: int,
        y: int,
        end: int,
        each: Instance,
        here: bool,
    ) -> None:
        palette = frame.palette
        if each.current:
            frame.write(x, y, "✓", bold=True)
        sign, colour = health(each.state, palette)
        frame.write(x + 3, y, sign, colour, bold=True)
        lit = here or each.current
        ink = palette.text if lit else palette.soft
        name = clipped(visible(each.name), end - x - 24)
        frame.write(x + 5, y, name, ink, bold=lit)
        state = each.state
        if state is None or state.connection is ConnectionState.CONNECTING:
            return
        if state.connection in LOST:
            said = _SILENT[state.connection]
            ink = palette.soft if here else palette.faint
            frame.write_right(end, y, said, ink)
            return
        now = rates(state)
        if now is not None:
            _write_rates(frame, end, y, now, 10, 8)

    def hints(self) -> Sequence[Hint | None]:
        verb = "Open" if self._cursor() == _ENTRY else "Show"
        return (
            Hint("↑↓", "Move"),
            Hint("enter", verb),
            None,
            Hint("o", "Manage"),
            Hint("esc", "Close"),
        )

    def press_key(self, key: str) -> bool:
        if key == "o":
            self._manage()
            return True
        return super().press_key(key)

    def _manage(self) -> None:
        self.stage.show(InstancesWindow(self.stage))

    def _confirm(self, under: str) -> None:
        if under == _ENTRY:
            self._manage()
        else:
            self._show(under)


class _Said(NamedTuple):
    """What the last change asked of a row came to, and what its instance
    showed then."""

    name: str
    text: str
    #: The mode read back, `None` when the text says why nothing was.
    mode: bool | None
    #: A change was asked, and whether it was applied is not known.
    unsure: bool
    connection: ConnectionState
    reading: InstanceStats | None
    since: float

    def holds(self, state: TuiState, at: float) -> bool:
        """Whether the instance still is as the text says."""
        now = state.instance_stats
        if self.unsure:
            # Long enough to be read, then until a later reading shows the
            # mode, however long the instance is silent.
            return (
                at - self.since < _UNSURE_SECONDS
                or state.connection is not ConnectionState.CONNECTED
                or now is None
                or now is self.reading
            )
        if state.connection is not self.connection:
            return False
        # Only a later reading tells another mode: the one on screen when
        # this was said predates the change.
        return (
            self.mode is None
            or now is None
            or now is self.reading
            or now.alternative_limits_enabled == self.mode
        )


class InstancesWindow(_Listing):
    """Which instance to show, what each one says of itself, and how it is
    reached."""

    width = 96

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        self._said: _Said | None = None
        self._queue = QueueReads(self)

    def advance(self) -> None:
        chosen = self._row()
        if chosen is not None:
            self._queue.ask(chosen[1])

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        palette = frame.palette
        self.title(frame, x, y, width, "Instances")
        rows, under = self.stage.instances(), self._cursor()
        shown = max(1, min(len(rows), frame.height - _AROUND_THE_ROWS))
        at = next((n for n, each in enumerate(rows) if each.name == under), 0)
        top = max(0, min(at - shown + 1, len(rows) - shown))
        inner, end = width - 4, x + width - 5
        draw_box(frame, x + 2, y + 1, inner, shown, palette.line)
        if not rows:
            frame.write(x + 5, y + 2, "Reading…", palette.faint)
        for line, each in enumerate(rows[top : top + shown], start=y + 2):
            here = each.name == under
            if here:
                highlight(frame, x + 3, line, inner - 2)
            self._draw_row(frame, x + 5, line, end, each, here)
            press = partial(self._show, each.name)
            self.zones.append(Zone(x + 2, line, x + width - 2, line + 1, press))
        line = y + shown + 3
        draw_box(frame, x + 2, line, inner, 1, palette.line)
        here = under == _ENTRY
        if here:
            highlight(frame, x + 3, line + 1, inner - 2)
        frame.write(x + 5, line + 1, "Add an Instance…", bold=here)
        ink = palette.text if here else palette.faint
        frame.write_right(end, line + 1, "+", ink)
        add = partial(self._connect, None)
        self.zones.append(Zone(x + 2, line, x + width - 2, line + 3, add))
        chosen = next((each for each in rows if each.name == under), None)
        if chosen is not None:
            self._draw_details(frame, x, line + 3, width, chosen)
        # As tall on the entry as on an instance, so that nothing jumps.
        return line + _DETAILS + 7

    def _draw_row(
        self,
        frame: Frame,
        x: int,
        y: int,
        end: int,
        each: Instance,
        here: bool,
    ) -> None:
        palette = frame.palette
        if each.current:
            frame.write(x, y, "✓", bold=True)
        lit = here or each.current
        ink = palette.text if lit else palette.soft
        frame.write(x + 3, y, clipped(visible(each.name), 14), ink, bold=here)
        quiet = palette.soft if here else palette.faint
        frame.write(x + 18, y, clipped(visible(each.host), end - x - 58), quiet)
        state = each.state
        if state is None or state.connection is ConnectionState.CONNECTING:
            return
        if state.connection in LOST:
            said = _SILENT[state.connection]
            last = state.last_successful_refresh
            if last is not None:
                elapsed = (datetime.now(UTC) - last).total_seconds()
                said = f"{said} for {time_left(max(0.0, elapsed))}"
            start = frame.write_right(end, y, said, palette.soft)
            frame.write(start - 2, y, "×", palette.error, bold=True)
            return
        total = state.total_torrents
        if total is not None:
            word = "torrent" if total == 1 else "torrents"
            frame.write(end - 35, y, word, palette.faint)
            ink = palette.soft if here else palette.faint
            frame.write_right(end - 36, y, counted(total), ink)
        now = rates(state)
        if now is not None:
            _write_rates(frame, end, y, now, 13, 9)

    def _draw_details(
        self, frame: Frame, x: int, y: int, width: int, each: Instance
    ) -> None:
        """What the instance under the cursor says of itself."""
        state = each.state or TuiState()
        lost = state.connection in LOST
        half = (width - 6) // 2
        settings = "Its Settings" + (", as Last Read" if lost else "")
        draw_group(
            frame,
            x + 2,
            y,
            half,
            "Since It Started",
            _since_it_started(frame, state),
        )
        bottom = draw_group(
            frame,
            x + 4 + half,
            y,
            width - 6 - half,
            settings,
            _settings(state),
        )
        told = self._said
        if told is not None and told.name == each.name:
            if not told.holds(state, self.stage.now):
                told = self._said = None
        else:
            told = None
        if told is not None:
            said = told.text
            ink = frame.palette.error
            if told.mode is not None:
                ink = frame.palette.ok
        elif state.connection is ConnectionState.RECONNECTING:
            said = "Check that qBittorrent is running there, or edit its "
            ink, said = frame.palette.soft, f"{said}address."
        elif (
            not lost
            and state.instance_stats is not None
            and state.instance_stats.connection_status == "firewalled"
        ):
            ink = frame.palette.warning
            said = "Peers can’t call in. Open its port on the router."
        else:
            return
        frame.write(x + 5, bottom, clipped(said, width - 10), ink)

    # -- keys ------------------------------------------------------------------

    def hints(self) -> Sequence[Hint | None]:
        close = Hint("esc", "Close")
        move = Hint("↑↓", "Move")
        if self._cursor() == _ENTRY:
            add = Hint("+", "Add")
            return (move, Hint("enter", "Add"), None, add, close)
        return (
            move,
            Hint("enter", "Show"),
            None,
            LIMITS_HINT,
            Hint("e", "Edit"),
            Hint("b", "Back Up"),
            Hint("r", "Restore"),
            None,
            Hint("+", "Add"),
            close,
        )

    def press_key(self, key: str) -> bool:
        if key == "+":
            self._connect(None)
        elif key == "e":
            under = self._cursor()
            if under != _ENTRY:
                self._connect(under)
        elif key == "space":
            self._switch_limits()
        elif key == "b":
            self._open(BackUpWindow)
        elif key == "r":
            self._open(RestoreWindow)
        else:
            return super().press_key(key)
        return True

    def _row(self) -> tuple[Instance, TuiController] | None:
        """The instance under the cursor and its own connection."""
        under = self._cursor()
        row = next(
            (each for each in self.stage.instances() if each.name == under),
            None,
        )
        if row is None:
            return None
        if row.current:
            return row, self.stage.controller
        member = self.stage.member
        return None if member is None else (row, member(row.name))

    def _switch_limits(self) -> None:
        chosen = self._row()
        if chosen is None:
            return
        row, controller = chosen
        stage = self.stage
        self._said = None

        def say(text: str, mode: bool | None, unsure: bool) -> None:
            if stage.window is self:
                self._say(row.name, controller.state, text, mode, unsure)
            else:
                (stage.warn if mode is None else stage.tell)(text)

        switch_limits(
            stage,
            controller,
            row.name,
            wanted=lambda: stage.window is self and not stage.leaving(),
            say=say,
        )

    def _open(self, window: type[BackUpWindow | RestoreWindow]) -> None:
        chosen = self._row()
        if chosen is None:
            return
        row, controller = chosen
        why = unreachable(controller.state, row.name)
        if why is not None:
            self._say(row.name, controller.state, why, None)
            return
        self.stage.show(window(self.stage, controller, row.name))

    def _say(
        self,
        name: str,
        state: TuiState,
        text: str,
        mode: bool | None,
        unsure: bool = False,
    ) -> None:
        self._said = _Said(
            name,
            text,
            mode,
            unsure,
            state.connection,
            state.instance_stats,
            self.stage.now,
        )

    def _confirm(self, under: str) -> None:
        if under == _ENTRY:
            self._connect(None)
        else:
            self._show(under)

    def _connect(self, editing: str | None) -> None:
        stage = self.stage
        stage.show(
            ConnectWindow(
                stage,
                connected=stage.connected,
                editing=editing,
                saved=current_connection(editing) if editing else None,
                names=[each.name for each in stage.instances()],
            )
        )


def _since_it_started(frame: Frame, state: TuiState) -> list[Value]:
    palette = frame.palette
    stats, status = state.instance_stats, state.status
    word, ink = _NOTHING, None
    if state.connection in LOST:
        word, ink = _SILENT[state.connection].title(), palette.error
        stats, status = None, None
    elif stats is not None and stats.connection_status is not None:
        word, ink = {
            "connected": ("Connected", palette.ok),
            "firewalled": ("Behind a Firewall", palette.warning),
        }.get(stats.connection_status, ("Offline", palette.error))
    rows = [Value("Connection", word, ink)]
    if stats is None:
        rows += [
            Value(label, _NOTHING)
            for label in ("Peers", "DHT Nodes", "Sent", "Received")
        ]
    else:
        rows += [
            Value("Peers", counted(stats.connected_peers)),
            Value("DHT Nodes", counted(stats.dht_nodes)),
            Value(
                "Sent",
                format_bytes(stats.session_uploaded_bytes),
                palette.upload[1],
            ),
            Value(
                "Received",
                format_bytes(stats.session_downloaded_bytes),
                palette.download[1],
            ),
        ]
    wasted = None if status is None else status.total_wasted_session
    said = _NOTHING if wasted is None else format_bytes(wasted)
    return [*rows, Value("Wasted", said)]


def _settings(state: TuiState) -> list[Value | Switch]:
    stats, status = state.instance_stats, state.status
    version = None if status is None else status.qbittorrent_version
    said = f"qBittorrent {visible(version)}" if version else _NOTHING
    if stats is None:
        labels = (
            "Alternative Limits",
            "Upload Limit",
            "Download Limit",
            "Queueing",
            "Free Space",
        )
        return [
            *(Value(label, _NOTHING) for label in labels),
            Value("Version", said),
        ]
    free = stats.free_space_bytes
    return [
        Switch("Alternative Limits", stats.alternative_limits_enabled),
        Value("Upload Limit", _limit(stats.upload_rate_limit)),
        Value("Download Limit", _limit(stats.download_rate_limit)),
        Value("Queueing", queue_said(state, _NOTHING)),
        Value("Free Space", "unknown" if free is None else format_bytes(free)),
        Value("Version", said),
    ]


def _limit(rate: int) -> str:
    return format_byte_rate(rate) if rate else "No Limit"

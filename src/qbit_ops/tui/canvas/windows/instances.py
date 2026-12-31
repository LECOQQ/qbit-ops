"""The configured instances: the menu under their corner, and the window
that manages them."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from functools import partial
from typing import NamedTuple

from qbit_core.features.history import RecordedHistory
from qbit_core.features.status import InstanceStats
from qbit_core.shared.parsers import format_byte_rate, format_bytes
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.connecting import current_connection
from qbit_ops.tui.canvas import narrow
from qbit_ops.tui.canvas.chrome import LOST, Hint, Zone, health
from qbit_ops.tui.canvas.colours import Colour
from qbit_ops.tui.canvas.figures import counted, time_left
from qbit_ops.tui.canvas.frame import Frame, clipped, spelled
from qbit_ops.tui.canvas.limits import (
    LIMITS_HINT,
    switch_limits,
    unreachable,
)
from qbit_ops.tui.canvas.pages.history_data import (
    local_today,
    today_together,
)
from qbit_ops.tui.canvas.queue import QueueReads, queue_said
from qbit_ops.tui.canvas.stage import STILL, Instance, Stage
from qbit_ops.tui.canvas.strokes import figure
from qbit_ops.tui.canvas.together import ALL_TOGETHER, TOGETHER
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
from qbit_ops.tui.state import ConnectionState, TuiController, TuiState

#: Why an instance gives nothing, in the few words of a row.
_SILENT = dict(
    zip(
        LOST,
        (
            "no answer",
            "session ended",
            "login refused",
            "not configured",
            "stopped",
        ),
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


def _configured(rows: Sequence[Instance]) -> list[Instance]:
    """The instances themselves, without the row for all of them."""
    return [each for each in rows if each.name != TOGETHER]


def _answering(rows: Sequence[Instance]) -> list[Instance]:
    """Those which answer: one not read yet counts as silent."""
    return [
        each
        for each in _configured(rows)
        if each.state is not None
        and each.state.connection is ConnectionState.CONNECTED
    ]


def _write_figures(
    frame: Frame,
    end: int,
    y: int,
    total: int | None,
    now: tuple[int, int] | None,
    here: bool,
    row: narrow.InstanceRow,
) -> None:
    """How many torrents and both rates, at the end of a row."""
    palette = frame.palette
    if total is not None:
        if row.word:
            word = "torrent" if total == 1 else "torrents"
            frame.write(end - row.count + 1, y, word, palette.faint)
        ink = palette.soft if here else palette.faint
        frame.write_right(end - row.count, y, counted(total), ink)
    if now is not None:
        _write_rates(frame, end, y, now, 13, 9)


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
            end = x + width - 3
            if each.name == TOGETHER:
                self._draw_everyone(frame, x + 3, line, end, each, here)
            else:
                self._draw_row(frame, x + 3, line, end, each, here)
            press = partial(self._show, each.name)
            self.zones.append(Zone(x, line, x + width, line + 1, press))
            line += 1
            if each.name == TOGETHER:
                frame.write(x + 3, line, "─" * (width - 6), palette.line)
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
        name = clipped(spelled(each.name), end - x - 24)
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

    def _draw_everyone(
        self,
        frame: Frame,
        x: int,
        y: int,
        end: int,
        each: Instance,
        here: bool,
    ) -> None:
        """All of them at once, and how many answer when not all do."""
        palette = frame.palette
        if each.current:
            frame.write(x, y, "✓", bold=True)
        lit = here or each.current
        ink = palette.text if lit else palette.soft
        frame.write(x + 3, y, ALL_TOGETHER, ink, bold=lit)
        rows = self.stage.instances()
        answering, total = len(_answering(rows)), len(_configured(rows))
        if answering < total:
            ink = palette.soft if here else palette.faint
            frame.write_right(end, y, f"{answering} of {total}", ink)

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
        # A short window puts the entry in the box of the instances.
        merged = narrow.short(frame.height)
        around = _AROUND_THE_ROWS - 2 * merged
        shown = max(1, min(len(rows), frame.height - around))
        at = next((n for n, each in enumerate(rows) if each.name == under), 0)
        top = max(0, min(at - shown + 1, len(rows) - shown))
        inner, end = width - 4, x + width - 5
        draw_box(frame, x + 2, y + 1, inner, shown + merged, palette.line)
        if not rows:
            frame.write(x + 5, y + 2, "Reading…", palette.faint)
        for line, each in enumerate(rows[top : top + shown], start=y + 2):
            here = each.name == under
            if here:
                highlight(frame, x + 3, line, inner - 2)
            if each.name == TOGETHER:
                self._draw_everyone(frame, x + 5, line, end, each, here)
            else:
                self._draw_row(frame, x + 5, line, end, each, here)
            press = partial(self._show, each.name)
            self.zones.append(Zone(x + 2, line, x + width - 2, line + 1, press))
        if merged:
            entry, above, below = y + shown + 2, 0, 1
        else:
            draw_box(frame, x + 2, y + shown + 3, inner, 1, palette.line)
            entry, above, below = y + shown + 4, 1, 2
        here = under == _ENTRY
        if here:
            highlight(frame, x + 3, entry, inner - 2)
        frame.write(x + 5, entry, "Add an Instance…", bold=here)
        ink = palette.text if here else palette.faint
        frame.write_right(end, entry, "+", ink)
        add = partial(self._connect, None)
        zone = Zone(x + 2, entry - above, x + width - 2, entry + below, add)
        self.zones.append(zone)
        chosen = next((each for each in rows if each.name == under), None)
        if chosen is not None and chosen.name == TOGETHER:
            self._draw_sums(frame, x, entry + 2, width)
        elif chosen is not None:
            self._draw_details(frame, x, entry + 2, width, chosen)
        # As tall on the entry as on an instance, so that nothing jumps.
        return entry + _DETAILS + 6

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
        row = narrow.instance_row(end - x)
        name = clipped(spelled(each.name), row.name)
        frame.write(x + 3, y, name, ink, bold=here)
        quiet = palette.soft if here else palette.faint
        host = clipped(spelled(each.host), end - x - row.host - row.after)
        frame.write(x + row.host, y, host, quiet)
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
        total, now = state.total_torrents, rates(state)
        _write_figures(frame, end, y, total, now, here, row)

    def _draw_everyone(
        self,
        frame: Frame,
        x: int,
        y: int,
        end: int,
        each: Instance,
        here: bool,
    ) -> None:
        """All of them at once: the sum of those which answer."""
        palette = frame.palette
        if each.current:
            frame.write(x, y, "✓", bold=True)
        lit = here or each.current
        ink = palette.text if lit else palette.soft
        frame.write(x + 3, y, ALL_TOGETHER, ink, bold=here)
        rows = self.stage.instances()
        heard = _answering(rows)
        said = f"{len(heard)} of {len(_configured(rows))} answering"
        row = narrow.instance_row(end - x)
        frame.write(x + row.host, y, said, palette.faint)
        states = [other.state for other in heard if other.state is not None]
        totals = [s.total_torrents for s in states]
        known = [total for total in totals if total is not None]
        measured = [now for now in map(rates, states) if now is not None]
        _write_figures(
            frame,
            end,
            y,
            sum(known) if known else None,
            (
                (sum(u for u, _ in measured), sum(d for _, d in measured))
                if measured
                else None
            ),
            here,
            row,
        )

    def _draw_sums(self, frame: Frame, x: int, y: int, width: int) -> None:
        """What the instances which answer hold and moved, together."""
        member = self.stage.member
        heard = _answering(self.stage.instances())
        states = [each.state for each in heard if each.state is not None]
        library = [
            torrent
            for each in heard
            if member is not None
            for torrent in member(each.name).library
        ]
        half = (width - 6) // 2
        held = _held(library, states)
        draw_group(frame, x + 2, y, half, "Library", held)
        moved = _moved(frame, library, states, len(heard))
        second = x + 4 + half
        draw_group(frame, second, y, width - 6 - half, "Traffic", moved)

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
            _settings(state, narrow.version_named(width)),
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
        if self._cursor() == TOGETHER:
            add = Hint("+", "Add")
            return (move, Hint("enter", "Show"), None, add, close)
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
            if under not in (_ENTRY, TOGETHER):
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
        rows = _configured(self.stage.instances())
        row = next((each for each in rows if each.name == under), None)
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
                names=[each.name for each in _configured(stage.instances())],
            )
        )


def _held(
    library: Sequence[TorrentSnapshot], states: Sequence[TuiState]
) -> list[Value]:
    #: Of those which run, whether each one is complete.
    done = [
        torrent.progress >= 1
        for torrent in library
        if not (torrent.is_paused or torrent.has_error)
    ]
    stats = [s.instance_stats for s in states]
    free = [None if each is None else each.free_space_bytes for each in stats]
    sizes = [t.size if t.size >= 0 else None for t in library]
    peers = [None if each is None else each.connected_peers for each in stats]
    return [
        Value("Torrents", counted(len(library))),
        Value("Downloading", counted(done.count(False))),
        Value("Seeding", counted(done.count(True))),
        Value("Size", _total(sizes) if sizes else format_bytes(0)),
        Value("Free Space", _total(free)),
        Value("Peers", _total(peers, counted)),
    ]


def _total(
    values: Iterable[int | None], written: Callable[[int], str] = format_bytes
) -> str:
    """The sum of the known values, `≥` when one is not known: an unknown one
    is not one of nothing."""
    each = list(values)
    known = [value for value in each if value is not None]
    if not known:
        return _NOTHING
    said = written(sum(known))
    return said if len(known) == len(each) else f"≥ {said}"


def _moved(
    frame: Frame,
    library: Sequence[TorrentSnapshot],
    states: Sequence[TuiState],
    heard: int,
) -> list[Value]:
    stats = [s.instance_stats for s in states]
    # From the history each recorded: a file which cannot be read is a day
    # without a record, one not read yet is missing.
    histories = [
        state.history.value or RecordedHistory()
        for state in states
        if state.history.value is not None or state.history.failure is not None
    ]
    today = today_together(histories, heard - len(histories), local_today())
    # An instance left out of the day is one value which is not known.
    left_out = [None] if today.partial else []
    sent = [
        None if each is None else each.all_time_uploaded_bytes for each in stats
    ]
    received = [
        None if each is None else each.all_time_downloaded_bytes
        for each in stats
    ]
    all_sent = sum(value or 0 for value in sent)
    all_received = sum(value or 0 for value in received)
    up, down = frame.palette.upload[1], frame.palette.download[1]
    rows = [
        Value(label, amount, ink)
        for label, amount, ink in (
            ("Sent Today", _total([today.sent, *left_out]), up),
            ("Received Today", _total([today.received, *left_out]), down),
            ("Sent in All", _total(sent), up),
            ("Received in All", _total(received), down),
        )
    ]
    ratio = f"{all_sent / all_received:.2f}" if all_received else "none"
    return [
        *rows,
        Value("Ratio", ratio if any(stats) else _NOTHING),
        Value("Wasted", _total(t.wasted for t in library)),
    ]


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


def _settings(state: TuiState, named: bool) -> list[Value | Switch]:
    """`named` labels the version with the name of the program, which the
    value then leaves out."""
    stats, status = state.instance_stats, state.status
    version = None if status is None else status.qbittorrent_version
    label, said = ("qBittorrent" if named else "Version"), _NOTHING
    if version:
        said = spelled(version)
        said = said if named else f"qBittorrent {said}"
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
            Value(label, said),
        ]
    free = stats.free_space_bytes
    return [
        Switch("Alternative Limits", stats.alternative_limits_enabled),
        Value("Upload Limit", _limit(stats.upload_rate_limit)),
        Value("Download Limit", _limit(stats.download_rate_limit)),
        Value("Queueing", queue_said(state, _NOTHING)),
        Value("Free Space", "unknown" if free is None else format_bytes(free)),
        Value(label, said),
    ]


def _limit(rate: int) -> str:
    return format_byte_rate(rate) if rate else "No Limit"

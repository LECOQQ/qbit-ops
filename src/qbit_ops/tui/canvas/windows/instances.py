"""The configured instances: the menu under their corner."""

from __future__ import annotations

from collections.abc import Sequence
from functools import partial

from qbit_core.shared.parsers import format_byte_rate
from qbit_ops.tui.canvas.chrome import LOST, Hint, Zone, health
from qbit_ops.tui.canvas.colours import Colour
from qbit_ops.tui.canvas.frame import Frame, clipped
from qbit_ops.tui.canvas.stage import STILL, Instance, Stage
from qbit_ops.tui.canvas.strokes import figure
from qbit_ops.tui.canvas.window import Window, highlight
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import ConnectionState, TuiState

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


class InstanceMenu(Window):
    """Changing instance in one gesture. All are read while it is open."""

    veil = 0.4
    watches_instances = True

    def __init__(self, stage: Stage) -> None:
        super().__init__(stage)
        names = [len(each.name) for each in stage.instances()]
        self.width = max(38, 32 + max(names, default=0))
        #: The name under the cursor, the one on screen until it moves.
        self._under: str | None = None

    def pace(self) -> float:
        return min(super().pace(), STILL)

    def place(self, frame: Frame, width: int, height: int) -> tuple[int, int]:
        """Under the corner that opened it."""
        return frame.width - 2 - width, 3

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        palette = frame.palette
        frame.write(x + 3, y, "Instances", palette.faint)
        frame.write(x + 3, y + 1, "─" * (width - 6), palette.line)
        rows, under = self.stage.instances(), self._cursor()
        if not rows:
            frame.write(x + 3, y + 2, "Reading…", palette.faint)
            return y + 3
        for line, each in enumerate(rows, start=y + 2):
            if line - y - 2 == under:
                highlight(frame, x + 1, line, width - 2)
            self._draw_row(
                frame, x + 3, line, x + width - 3, each, line - y - 2 == under
            )
            press = partial(self._show, each.name)
            self.zones.append(Zone(x, line, x + width, line + 1, press))
        return y + 2 + len(rows)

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
        if now is None:
            return
        ramps: tuple[tuple[str, Colour], ...] = (
            ("↑", palette.upload[1]),
            ("↓", palette.download[1]),
        )
        for (sign, ink), rate, stop in zip(
            ramps, now, (end - 10, end), strict=True
        ):
            moves = ink if rate >= 1 else palette.faint
            frame.write(stop - 8, y, sign, moves)
            said = format_byte_rate(rate).replace("iB/s", "")
            figure(frame, stop, y, said, moves)

    # -- keys ----------------------------------------------------------------

    def _cursor(self) -> int:
        rows = self.stage.instances()
        for number, each in enumerate(rows):
            if each.name == self._under or (
                self._under is None and each.current
            ):
                return number
        return 0

    def hints(self) -> Sequence[Hint | None]:
        return (
            Hint("↑↓", "Move"),
            Hint("enter", "Show"),
            None,
            Hint("esc", "Close"),
        )

    def press_key(self, key: str) -> bool:
        rows = self.stage.instances()
        if key in ("up", "down", "tab", "shift+tab"):
            step = 1 if key in ("down", "tab") else -1
            if rows:
                self._under = rows[(self._cursor() + step) % len(rows)].name
        elif key == "enter":
            if rows:
                self._show(rows[self._cursor()].name)
        elif key == "escape":
            self.stage.close()
        else:
            return False
        return True

    def _show(self, name: str) -> None:
        self.stage.close()
        self.stage.show_instance(name)

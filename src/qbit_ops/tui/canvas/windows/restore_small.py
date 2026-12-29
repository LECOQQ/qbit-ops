"""The restore window of a small window, when its warnings are many: one box
holds the file and the figures, two of them to a row, so that every warning
and the way to confirm stay on screen."""

from collections.abc import Sequence

from qbit_ops.tui.canvas import narrow
from qbit_ops.tui.canvas.frame import Frame, clipped
from qbit_ops.tui.canvas.sheet import Field
from qbit_ops.tui.canvas.window import Value

#: The lines of the sheet with its two boxes, without rows nor warnings.
_AROUND_THE_ROWS = 6
_GAP = 2


class Pair(Field):
    """Two figures on one line: the cursor never lands on it."""

    def __init__(self, left: Value, right: Value | None) -> None:
        super().__init__(left.label)
        self._said = (left, right)

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        half = (width - _GAP) // 2
        for at, said in zip((x, x + width - half), self._said, strict=True):
            if said is not None:
                # The name gives way, never the figure.
                name = clipped(said.label, half - len(said.text) - 1)
                frame.write(at, y, name, frame.palette.soft)
                frame.write_right(at + half, y, said.text, frame.palette.text)


def paired(
    frame: Frame, rows: Sequence[Value], warnings: int
) -> tuple[Pair, ...]:
    """`rows` two to a line, when one to a line leaves no room for the
    `warnings` lines said under them; none when it does."""
    needed = _AROUND_THE_ROWS + len(rows) + warnings
    # The top edge and the footer keep four lines of the window.
    if not narrow.short(frame.height) or needed <= frame.height - 4:
        return ()
    half = (len(rows) + 1) // 2
    right = [*rows[half:], None][:half]
    return tuple(map(Pair, rows[:half], right))

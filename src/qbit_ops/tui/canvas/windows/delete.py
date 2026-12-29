"""The question before a delete: what goes, what stays on disk, and what
it frees. Nothing is chosen until the user chooses."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from functools import partial
from typing import Literal

from qbit_core.features.shared_files import DeleteFilesReport, SharedReason
from qbit_core.features.torrents import PartialDeleteError
from qbit_core.shared.parsers import format_bytes
from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.colours import Colour
from qbit_ops.tui.canvas.figures import counted
from qbit_ops.tui.canvas.frame import Frame, clipped
from qbit_ops.tui.canvas.stage import MOVING, Stage, reason
from qbit_ops.tui.canvas.strokes import figure
from qbit_ops.tui.canvas.window import (
    Window,
    draw_box,
    fitting,
    highlight,
)
from qbit_ops.tui.canvas.windows.change import (
    UNCONFIRMED,
    Sending,
    Target,
    left_out,
    named,
)
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import (
    DeleteChoice,
    DeleteOutcome,
    FreshDeletePlans,
)

#: Names listed before the others are only counted.
_NAMES = 4


class Deletion(Sending[str, FreshDeletePlans, DeleteOutcome]):
    """The delete a window asks of some torrents."""

    #: What goes does not come back.
    armed_after = 1.0

    def __init__(self, window: DeleteWindow) -> None:
        super().__init__(window, self._hashes)
        self._asking = window
        self._forget = window.target.forget
        #: What was last chosen and confirmed.
        self._choice: DeleteChoice = "torrents"

    def _hashes(self) -> tuple[str, ...]:
        return self._asking.target.hashes

    def _displayed(self) -> object:
        """Another choice under the cursor is read again too."""
        shown = super()._displayed()
        return None if shown is None else (shown, self._asking.cursor)

    def send(self, choice: DeleteChoice) -> None:
        if not self.sending:
            self._choice = choice
            self.confirm()

    def _collect(self, asked: tuple[str, ...]) -> FreshDeletePlans | None:
        controller = self._stage.controller
        return controller.collect_delete_plans(asked, self._wanted)

    def _sender(
        self, shown: FreshDeletePlans, asked: tuple[str, ...]
    ) -> Callable[[], DeleteOutcome | None]:
        controller, choice = self._stage.controller, self._choice
        return lambda: controller.apply_delete_plan(shown, choice, self._wanted)

    def _sent(self, outcome: DeleteOutcome, instance: str) -> None:
        sent_to = f" on {instance}" if self.lost and instance else ""
        error = outcome.error
        if error is not None:
            said = UNCONFIRMED
            if isinstance(error, PartialDeleteError):
                removed = [one.hash for one in error.removed]
                self._forget(removed)
                self._asking.target = self._asking.target.without(removed)
                why = "qBittorrent did not answer"
                if not outcome.unanswered:
                    why = reason(error)
                    cause = error.__cause__
                    if isinstance(cause, Exception):
                        why = reason(cause)
                said = (
                    f"Removed {named(error.removed)}, files kept. Not "
                    f"confirmed for {named(error.unconfirmed)}: "
                    f"{why.rstrip('.')}. Nothing was sent again."
                )
            elif not outcome.unanswered:
                said = f"Failed: {reason(error)}"
            if sent_to:
                said = f"{said} Sent to {instance}."
            self._fail(said)
            # Read again: what is left can be chosen again.
            self._asked = None
            return
        plan = outcome.applied
        assert plan is not None
        self._forget([one.hash for one in plan.changes])
        said = f"Deleted {named(plan.changes)}"
        report = plan.files
        if report is None:
            said = f"{said}, files kept"
        else:
            freed = report.freed_bytes
            if freed is None:
                said = f"{said}, freed space unknown"
            else:
                least = "at least " if report.freed_is_minimum else ""
                said = f"{said}, {least}{format_bytes(freed)} freed"
            if report.shared and not plan.delete_shared_files:
                said = f"{said}, shared files kept"
        self._tell(f"{said}{sent_to}")


def _frees(report: DeleteFilesReport) -> str:
    freed = report.freed_bytes
    if freed is None:
        return "Frees an unknown amount"
    least = "at least " if report.freed_is_minimum else ""
    return f"Frees {least}{format_bytes(freed)}"


def _proven(report: DeleteFilesReport) -> bool:
    """Whether every file kept is one another torrent is seen to use."""
    return all(
        entry.reason is SharedReason.SHARED and entry.used_by
        for entry in report.shared
    )


def _frees_keeping(report: DeleteFilesReport) -> str:
    if not report.shared:
        return _frees(report)
    if report.freed_bytes == 0 and not report.freed_is_minimum:
        word = "shared" if _proven(report) else "kept"
        return f"Frees nothing: the files are {word}"
    return f"{_frees(report)}, keeps shared files"


def _frees_breaking(report: DeleteFilesReport, width: int) -> str:
    """In `width` cells: the name gives way before the count of the others."""
    users = {
        ref.hash: ref.name for entry in report.shared for ref in entry.used_by
    }
    breaks = "breaks" if _proven(report) else "may break"
    if not users:
        return f"{_frees(report)}, {breaks} other torrents"
    more = len(users) - 1
    more += max(entry.used_by_unnamed for entry in report.shared)
    others = f" and {counted(more)} more" if more else ""
    said = f"{_frees(report)}, {breaks} "
    room = max(8, width - len(said) - len(others))
    first = clipped(visible(next(iter(users.values()))), room)
    return f"{said}{first}{others}"


def _kept_lines(report: DeleteFilesReport) -> list[str]:
    """What the choices do not say: the files kept without being seen
    shared, and what could not be read."""
    unproven = sum(
        entry.reason is not SharedReason.SHARED for entry in report.shared
    )
    lines = []
    if unproven:
        lines.append(f"Files kept for {counted(unproven)}: not proven unused.")
    if report.pathless:
        count = counted(len(report.pathless))
        lines.append(f"No reliable path for {count} elsewhere.")
    if report.read_limit_reached:
        lines.append("Not every file list could be read.")
    return lines


class DeleteWindow(Window):
    width = 58

    def __init__(self, stage: Stage, target: Target) -> None:
        super().__init__(stage)
        self.target = target
        self.change = Deletion(self)
        #: Under the cursor: a delete, `cancel`, or nothing yet.
        self.cursor: DeleteChoice | Literal["cancel"] | None = None

    def lit(self) -> Collection[int]:
        return self.target.on_screen()

    def advance(self) -> None:
        self.change.advance()

    def pace(self) -> float:
        if self.change.reading or self.change.sending:
            return MOVING
        return super().pace()

    # -- what the window says ------------------------------------------------

    def choices(self) -> list[tuple[DeleteChoice, str, str]]:
        """Each delete on offer: its name and what it does."""
        shown = self.change.shown
        if shown is None or not shown.torrents_only.changes:
            return []
        kind = "Torrent" if len(self.target.torrents) == 1 else "Torrents"
        offered: list[tuple[DeleteChoice, str, str]] = [
            ("torrents", f"Delete {kind} Only", "The files stay on disk")
        ]
        report = shown.with_files.files
        assert report is not None
        offered.append(
            ("files", f"Delete {kind} and Files", _frees_keeping(report))
        )
        everything = shown.shared_too and shown.shared_too.files
        if everything:
            offered.append(
                (
                    "shared",
                    "Delete Shared Files Too",
                    # What a line of the box of choices holds.
                    _frees_breaking(everything, self.width - 8),
                )
            )
        return offered

    def lines(self) -> Sequence[tuple[str, Colour]]:
        """What stands in the way, then what is not part of it and what
        stays: the first to keep first."""
        palette, change = self.stage.palette, self.change
        said: list[tuple[str, Colour]] = [
            (trouble, palette.error)
            for trouble in (change.unread, change.failure)
            if trouble
        ]
        if self.target.hidden:
            hidden = f"{counted(self.target.hidden)} of them not shown here."
            said.append((hidden, palette.warning))
        if change.sending:
            said.append(("Sending…", palette.soft))
        shown = change.shown
        if shown is not None:
            plan = shown.torrents_only
            if not plan.changes:
                said.append(("Nothing to delete.", palette.text))
            said.extend((line, palette.soft) for line in left_out(plan))
            report = shown.with_files.files
            assert report is not None
            said.extend((line, palette.warning) for line in _kept_lines(report))
        elif change.reading:
            said.append(("Reading the library…", palette.soft))
        return said

    # -- the image -----------------------------------------------------------

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        self.change.drawn()
        top, palette, inner = y, frame.palette, width - 4
        torrents = self.target.torrents
        names = self._first_names()
        question = f"Delete {counted(len(torrents))} torrents?"
        if len(torrents) == 1:
            question = f"Delete {clipped(names[0], 40)}?"
        y = self.title(frame, x, y, width, clipped(question, width - 6))
        said = "You can't undo this. Hardlinks are not detected."
        frame.write_centred(x, y, width, said, palette.faint)
        y += 1
        if len(torrents) > 1:
            y = self._draw_names(frame, x + 2, y, inner, names)
        offered = self.choices()
        if offered:
            y = self._draw_choices(frame, x + 2, y, inner, offered)
        # The blank line, the way out and the footer follow.
        room = top + frame.height - 8 - y
        lines = fitting(self.lines(), width - 10, 4, room, palette.soft)
        for line, ink in lines:
            frame.write(x + 5, y, line, ink)
            y += 1
        y += 1 if lines else 0
        return self._draw_cancel(frame, x + 2, y, inner)

    def _first_names(self) -> list[str]:
        """The names of the torrents listed, as the preview read them."""
        shown = self.change.shown
        changes = () if shown is None else shown.torrents_only.changes
        read = {one.hash: one.name for one in changes}
        listed = self.target.torrents[:_NAMES]
        return [visible(read.get(one.hash, one.name)) for one in listed]

    def _draw_names(
        self, frame: Frame, x: int, y: int, width: int, names: Sequence[str]
    ) -> int:
        torrents = self.target.torrents
        shown, more = torrents[:_NAMES], len(torrents) - _NAMES
        rows = len(shown) + (more > 0)
        draw_box(frame, x, y, width, rows, frame.palette.line)
        for row, torrent in enumerate(shown, start=y + 1):
            size = format_bytes(torrent.size)
            name = clipped(names[row - y - 1], width - len(size) - 8)
            frame.write(x + 3, row, name, frame.palette.soft)
            figure(frame, x + width - 3, row, size, frame.palette.text)
        if more > 0:
            said = f"and {counted(more)} more"
            frame.write(x + 3, y + rows, said, frame.palette.soft)
        return y + rows + 2

    def _draw_choices(
        self,
        frame: Frame,
        x: int,
        y: int,
        width: int,
        offered: Sequence[tuple[DeleteChoice, str, str]],
    ) -> int:
        palette = frame.palette
        rows = 3 * len(offered) - 1
        draw_box(frame, x, y, width, rows, palette.line)
        row = y + 1
        for number, (choice, label, note) in enumerate(offered):
            if number:
                rule = "─" * (width - 6)
                frame.write(x + 3, row, rule, palette.line)
                row += 1
            if self.cursor == choice:
                for line in (row, row + 1):
                    highlight(frame, x + 1, line, width - 2)
            ready = self.change.ready
            ink = palette.text if choice == "torrents" else palette.error
            ink = ink if ready else palette.faint
            frame.write_centred(x, row, width, label, ink, bold=ready)
            said = clipped(note, width - 4)
            under = ready and self.cursor == choice
            soft = palette.soft if under else palette.faint
            frame.write_centred(x, row + 1, width, said, soft)
            press = partial(self._press, choice)
            self.zones.append(Zone(x, row, x + width, row + 2, press))
            row += 2
        return y + rows + 2

    def _draw_cancel(self, frame: Frame, x: int, y: int, width: int) -> int:
        palette = frame.palette
        draw_box(frame, x, y, width, 1, palette.line)
        if self.cursor == "cancel":
            highlight(frame, x + 1, y + 1, width - 2)
        label = "Close" if self.change.sending else "Cancel"
        frame.write_centred(x, y + 1, width, label, bold=True)
        self.zones.append(Zone(x, y, x + width, y + 3, self.stage.close))
        return y + 3

    # -- keys and pointer ----------------------------------------------------

    def _press(self, choice: DeleteChoice) -> None:
        """Send it, once read. What is shown next is chosen anew."""
        if self.change.ready:
            self.change.send(choice)
            self.cursor = None

    def hints(self) -> Sequence[Hint | None]:
        if self.change.sending:
            return (Hint("esc", "Close"),)
        enter = []
        if self.cursor == "cancel":
            enter = [Hint("enter", "Cancel")]
        elif self.cursor is not None:
            ready = self.change.ready
            if ready or self.change.waiting:
                enter = [Hint("enter", "Confirm", off=not ready)]
        return (Hint("↑↓", "Choose"), *enter, Hint("esc", "Cancel"))

    def press_key(self, key: str) -> bool:
        """Every key stays here: nothing typed may quit."""
        if key == "escape" or (key == "enter" and self.cursor == "cancel"):
            self.stage.close()
        elif self.change.sending:
            pass
        elif key == "enter":
            if self.cursor is not None and self.cursor != "cancel":
                self._press(self.cursor)
        elif key in ("up", "down", "tab", "shift+tab"):
            self._move(1 if key in ("down", "tab") else -1)
        return True

    def _move(self, step: int) -> None:
        order: list[DeleteChoice | Literal["cancel"]] = [
            choice for choice, _, _ in self.choices()
        ]
        order.append("cancel")
        if self.cursor in order:
            here = order.index(self.cursor) + step
        else:
            here = 0 if step > 0 else -1
        self.cursor = order[here % len(order)]

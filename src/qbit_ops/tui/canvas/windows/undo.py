"""The preview of an undo: what would be put back, read from the instance,
before anything is sent."""

from __future__ import annotations

from collections.abc import Sequence

from qbit_ops.changes_store import JournalEntry
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.frame import Frame, clipped, spelled
from qbit_ops.tui.canvas.pages.history_data import (
    Said,
    cannot_undo,
    fitted,
    left_behind,
    preview_of,
    title_of,
)
from qbit_ops.tui.canvas.stage import MOVING, STILL, Stage, reason
from qbit_ops.tui.canvas.window import Arming, Window
from qbit_ops.tui.canvas.windows.change import Change
from qbit_ops.tui.state import ChangesRead, FreshUndoPlan, UndoOutcome

#: Wait after a request another one held back.
_PAUSE = 0.3


def undo_latest(stage: Stage) -> None:
    """Preview the undo of the latest change that can be undone."""
    controller = stage.controller

    def take(read: ChangesRead | None, error: Exception | None) -> None:
        if stage.window is not None or stage.leaving():
            return
        if error is not None:
            stage.warn(f"The changes can't be read: {reason(error)}")
            return
        entries = read.entries if read else ()
        entry = next((one for one in entries if not cannot_undo(one)), None)
        if entry is None:
            # With several, the journal read is the one of this instance only.
            name, where = controller.instance_name, ""
            if name is not None and len(stage.instances()) > 1:
                where = f" on {spelled(name)}"
            stage.warn(f"No change to undo{where}.")
            return
        controller.apply_changes(read)
        title = title_of(entry, controller.library)
        stage.show(UndoWindow(stage, entry, title))

    if not stage.run(controller.collect_changes, take):
        stage.warn("Another request is not over.")


class UndoWindow(Window):
    """Only what was read and is on screen can be put back. A failure is
    said, and a second try reads again first."""

    width = 76

    def __init__(self, stage: Stage, entry: JournalEntry, title: str) -> None:
        super().__init__(stage)
        self._entry, self._title = entry, title
        self._fresh: FreshUndoPlan | None = None
        self._refusal = ""
        self._again = False
        self._reading = self._sending = False
        self._listing = 0
        self._ask_at = stage.now
        # As long as any change which can be taken back.
        self.arming = Arming(stage, Change.armed_after)

    # -- what would be put back ----------------------------------------------

    def advance(self) -> None:
        if self._reading or self._sending or self._refusal:
            return
        if self._is_left_behind():
            self._fresh = None
        if self._fresh is None and self.stage.now >= self._ask_at:
            self._read()

    def _is_left_behind(self) -> bool:
        """Whether the page was read by another client since: the one of
        the plan will not come back."""
        controller, fresh = self.stage.controller, self._fresh
        if fresh is None or controller.lists_client_of(fresh):
            return False
        return controller.listed_client_identity != self._listing

    def _read(self) -> None:
        controller, entry = self.stage.controller, self._entry

        def take(
            read: FreshUndoPlan | str | None, error: Exception | None
        ) -> None:
            self._reading = False
            if error is not None:
                self._refuse(reason(error))
            elif isinstance(read, str):
                self._refusal = read
            elif read is not None:
                self._fresh = read
                if not controller.lists_client_of(read):
                    self.stage.refresh()

        self._listing = controller.listed_client_identity
        self._reading = True
        if not self.stage.run(
            lambda: controller.collect_undo_plan(entry), take
        ):
            self._reading = False
            self._ask_at = self.stage.now + _PAUSE

    def _ready(self) -> bool:
        if self._again:
            return True
        assert self.arming is not None
        return self._sendable() and self.arming.armed(self._fresh)

    def _sendable(self) -> bool:
        fresh = self._fresh
        if fresh is None or self._sending or not fresh.plan.changes:
            return False
        return self.stage.controller.lists_client_of(fresh)

    def pace(self) -> float:
        waits = self._fresh is None and not self._refusal
        return MOVING if waits else min(STILL, super().pace())

    # -- sending -------------------------------------------------------------

    def _confirm(self) -> None:
        if self._sending or not self._ready():
            return
        if self._again:
            self._fresh, self._refusal, self._again = None, "", False
            return
        fresh, stage = self._fresh, self.stage
        assert fresh is not None
        controller = stage.controller
        self._sending = True
        assert self.arming is not None
        self.arming.reset()
        if not stage.run(
            lambda: controller.apply_undo_plan(
                fresh,
                still_wanted=lambda: (
                    stage.window is self and not stage.leaving()
                ),
            ),
            lambda outcome, error: self._take_outcome(fresh, outcome, error),
        ):
            self._sending = False
            self._refuse("not undone, another request is not over")

    def _take_outcome(
        self,
        fresh: FreshUndoPlan,
        outcome: UndoOutcome | None,
        error: Exception | None,
    ) -> None:
        self._sending = False
        self.stage.refresh()
        shows = self.stage.window is self
        if outcome is not None and not outcome.changed:
            self.stage.controller.apply_changes(outcome.changes)
            record = fresh.entry.record
            assert record is not None
            said = left_behind(record, fresh.plan)
            if outcome.warnings:
                # What stayed comes first: a long warning is cut at the end.
                warning = spelled(outcome.warnings[0])
                self.stage.warn(f"{said}. {warning}" if said else warning)
            else:
                title = self._title[:1].lower() + self._title[1:]
                restored = [change.hash for change in fresh.plan.changes]
                self.stage.tell(said or f"Undone: {title}", changed=restored)
            if shows:
                self.stage.close()
            return
        said = "not undone"
        if error is not None:
            said = reason(error)
        elif outcome is not None:
            said = "it changed since it was read, nothing was sent"
        elif shows:
            said = "not undone, the connection changed"
        if shows:
            self._refuse(said)
        else:
            self.stage.warn(f"Undo: {said}")

    def _refuse(self, said: str) -> None:
        self._refusal = said[:1].upper() + said[1:]
        self._fresh, self._again = None, True

    # -- the image and the keys ----------------------------------------------

    def _lines(self) -> Sequence[Said]:
        if self._refusal:
            return (Said(self._refusal, True),)
        if self._fresh is None:
            return (Said("Reading what would be put back…"),)
        return preview_of(self._fresh.entry, self._fresh.plan)

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        assert self.arming is not None
        self.arming.drawn(None if self._sending else self._fresh)
        palette = frame.palette
        y = self.title(frame, x, y, width, "Undo") + 1
        frame.write(x + 2, y, clipped(self._title, width - 4), palette.text)
        y += 2
        # Not from `y`: the window is measured before it is placed.
        room = max(1, frame.height - 12)
        for line in fitted(self._lines(), width - 4, room):
            ink = palette.warning if line.warns else palette.soft
            frame.write(x + 2, y, clipped(line.text, width - 4), ink)
            y += 1
        action = "Try Again" if self._again else "Undo"
        return self.buttons(
            frame,
            x + 2,
            y + 1,
            width - 4,
            (action, self._confirm),
            ("Cancel", self.stage.close),
            ready=self._ready(),
        )

    def hints(self) -> Sequence[Hint | None]:
        if self._sending:
            return (Hint("esc", "Close"),)
        action = "Try Again" if self._again else "Undo"
        assert self.arming is not None
        ready, confirm = self._ready(), []
        if ready or (self._sendable() and self.arming.waiting):
            confirm = [Hint("enter", action, off=not ready)]
        return (*confirm, Hint("esc", "Cancel"))

    def press_key(self, key: str) -> bool:
        """Every key stays here: nothing may quit, or act behind."""
        if key == "escape":
            self.stage.close()
        elif key == "enter":
            self._confirm()
        return True

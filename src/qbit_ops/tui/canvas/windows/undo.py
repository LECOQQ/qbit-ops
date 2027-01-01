"""The preview of an undo: what would be put back, read from the instance,
before anything is sent."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from qbit_core.qbit.client import failure_motif
from qbit_ops.changes_store import JournalEntry
from qbit_ops.tui.canvas import together
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.figures import plural
from qbit_ops.tui.canvas.frame import Frame, clipped, spelled
from qbit_ops.tui.canvas.pages.history_data import (
    Said,
    cannot_undo,
    fitted,
    left_behind,
    named_within,
    preview_of,
    title_of,
)
from qbit_ops.tui.canvas.stage import MOVING, STILL, Stage, reason
from qbit_ops.tui.canvas.window import Arming, Window
from qbit_ops.tui.canvas.windows.change import Change, not_read
from qbit_ops.tui.data import ChangesRead
from qbit_ops.tui.mutations import ALREADY_UNDONE, FreshUndoPlan, UndoOutcome

#: Wait after a request another one held back.
_PAUSE = 0.3
#: Said of an instance with nothing to put back: with `ALREADY_UNDONE`, it
#: counts as done.
_NOTHING = "Nothing to put back."


class _Unread(str):
    """Why an instance was not read."""


def undo_latest(stage: Stage) -> None:
    """Preview the undo of the latest change that can be undone."""
    if together.shown(stage):
        undo_together(stage)
        return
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


def undo_together(stage: Stage, chosen: str = "") -> None:
    """Preview an undo with every instance on screen: of the entry file
    `chosen`, else of the latest which can be undone on an instance which
    answers. What one confirmation wrote goes back with it."""
    every = together.every(stage)

    def collect() -> list[tuple[together.Member, ChangesRead | None]]:
        return [
            (member, member.controller.collect_changes()) for member in every
        ]

    def take(
        reads: list[tuple[together.Member, ChangesRead | None]] | None,
        error: Exception | None,
    ) -> None:
        if stage.window is not None or stage.leaving():
            return
        if error is not None:
            stage.warn(f"The changes can't be read: {reason(error)}")
            return
        # By file: two instances of one address read the same entries.
        found: dict[str, tuple[together.Member, JournalEntry]] = {}
        for member, read in reads or ():
            member.controller.apply_changes(read)
            for one in read.entries if read else ():
                if not cannot_undo(one):
                    found.setdefault(one.path.name, (member, one))
        answered = (
            name for name, (member, _) in found.items() if member.answering
        )
        newest = chosen or max(answered, default="")
        lot = stage.lots.get(newest, frozenset((newest,)))
        # A file is named after its time: the last sent is put back first.
        parts = [found[name] for name in sorted(lot & set(found), reverse=True)]
        if not parts:
            stage.warn("No change to undo.")
            return
        stage.show(GroupedUndoWindow(stage, parts))

    if not stage.run(collect, take):
        stage.warn("Another request is not over.")


class UndoWindow(Window):
    """Only what was read and is on screen can be put back. A failure is
    said, and a second try reads again first."""

    width = 76

    def __init__(self, stage: Stage, entry: JournalEntry, title: str) -> None:
        super().__init__(stage)
        self._entry, self._title = entry, title
        self._fresh: FreshUndoPlan | None = None
        self._refusal: tuple[Said, ...] = ()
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
        if fresh is None or controller.mutations.lists_client_of(fresh):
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
                self._refusal = (Said(read, True),)
            elif read is not None:
                self._fresh = read
                if not controller.mutations.lists_client_of(read):
                    self.stage.refresh()

        self._listing = controller.listed_client_identity
        self._reading = True
        if not self.stage.run(
            lambda: controller.mutations.collect_undo_plan(entry), take
        ):
            self._reading = False
            self._ask_at = self.stage.now + _PAUSE

    def _displayed(self) -> object:
        """What the window shows as about to be put back, once read."""
        return self._fresh

    def _ready(self) -> bool:
        if self._again:
            return True
        assert self.arming is not None
        return self._sendable() and self.arming.armed(self._displayed())

    def _sendable(self) -> bool:
        fresh = self._fresh
        if fresh is None or self._sending or not fresh.plan.changes:
            return False
        return self.stage.controller.mutations.lists_client_of(fresh)

    def pace(self) -> float:
        waits = self._displayed() is None and not self._refusal
        return MOVING if waits else min(STILL, super().pace())

    # -- sending -------------------------------------------------------------

    def _confirm(self) -> None:
        if self._sending or not self._ready():
            return
        if self._again:
            self._fresh, self._refusal, self._again = None, (), False
            return
        fresh, stage = self._fresh, self.stage
        assert fresh is not None
        controller = stage.controller
        self._sending = True
        assert self.arming is not None
        self.arming.reset()
        if not stage.run(
            lambda: controller.mutations.apply_undo_plan(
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

    def _refuse(self, said: str | Sequence[Said]) -> None:
        """`said` is one failed line, or several, each failed or not."""
        if isinstance(said, str):
            said = (Said(said[:1].upper() + said[1:], True),)
        self._refusal = tuple(said)
        self._fresh, self._again = None, True

    # -- the image and the keys ----------------------------------------------

    def _lines(self) -> Sequence[Said]:
        if self._refusal:
            return self._refusal
        if self._fresh is None:
            return (Said("Reading what would be put back…"),)
        return preview_of(self._fresh.entry, self._fresh.plan)

    def _counted(self, shown: Sequence[Said]) -> Sequence[Said]:
        """A cut preview of one instance has nobody else to count."""
        return shown

    def _heading(self, width: int) -> str:
        """What is undone, or where."""
        return clipped(self._title, width)

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        assert self.arming is not None
        self.arming.drawn(None if self._sending else self._displayed())
        palette = frame.palette
        y = self.title(frame, x, y, width, "Undo") + 1
        # Three cells from the sides, as the other windows.
        left, inner = x + 3, width - 6
        frame.write(left, y, self._heading(inner), palette.text)
        y += 1
        # Not from `y`: the window is measured before it is placed.
        room = max(1, frame.height - 12)
        shown = self._counted(fitted(self._lines(), inner, room))
        for line in shown:
            ink = palette.warning if line.warns else palette.soft
            frame.write(left, y, clipped(line.text, inner), ink)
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


class GroupedUndoWindow(UndoWindow):
    """The undo of what was sent to several instances, or to one of them
    while all are on screen: each is read and sent its own, under one
    confirmation."""

    def __init__(
        self,
        stage: Stage,
        parts: Sequence[tuple[together.Member, JournalEntry]],
    ) -> None:
        # Each instance once, in the order it was first sent to.
        sent_to = dict.fromkeys(member.name for member, _ in reversed(parts))
        names = tuple(clipped(spelled(name), 30) for name in sent_to)
        super().__init__(stage, parts[0][1], f"On {' and '.join(names)}")
        self._sent_to = names
        self._parts = tuple(parts)
        #: What each part would put back, or why none, once read.
        self._previews: tuple[FreshUndoPlan | str, ...] | None = None
        self._listed: tuple[int, ...] = ()
        self._tried = False

    # -- what would be put back ----------------------------------------------

    def advance(self) -> None:
        if self._reading or self._sending or self._refusal:
            return
        if self._is_left_behind():
            self._previews = None
        if self._previews is None and self.stage.now >= self._ask_at:
            self._read()

    def _is_left_behind(self) -> bool:
        return any(
            isinstance(fresh, FreshUndoPlan)
            and not member.controller.mutations.lists_client_of(fresh)
            and member.controller.listed_client_identity != listed
            for (member, _), fresh, listed in zip(
                self._parts, self._previews or (), self._listed, strict=False
            )
        )

    def _read(self) -> None:
        parts = self._parts

        def take(
            read: tuple[FreshUndoPlan | str, ...] | None,
            error: Exception | None,
        ) -> None:
            self._reading = False
            if error is not None:
                self._refuse(reason(error))
            elif read is not None:
                self._previews = read
                plans = [
                    (member, fresh)
                    for (member, _), fresh in zip(parts, read, strict=True)
                    if isinstance(fresh, FreshUndoPlan)
                ]
                self._again = not plans
                if self._tried and not any(
                    fresh.plan.changes for _, fresh in plans
                ):
                    # Nothing is left to send: it ends here, unless a part
                    # says why it was not read.
                    if all(
                        isinstance(one, FreshUndoPlan) or one == ALREADY_UNDONE
                        for one in read
                    ):
                        outcomes = tuple(
                            one if isinstance(one, str) else _NOTHING
                            for one in read
                        )
                        self._take_all(read, outcomes, None)
                        return
                if any(
                    not member.controller.mutations.lists_client_of(fresh)
                    for member, fresh in plans
                ):
                    self.stage.refresh()

        self._listed = tuple(
            member.controller.listed_client_identity for member, _ in parts
        )
        self._reading = True
        if not self.stage.run(
            lambda: tuple(_collected(*part) for part in parts), take
        ):
            self._reading = False
            self._ask_at = self.stage.now + _PAUSE

    def _displayed(self) -> object:
        return self._previews

    def _sendable(self) -> bool:
        if self._previews is None or self._sending:
            return False
        due = [
            (member, fresh)
            for (member, _), fresh in zip(
                self._parts, self._previews, strict=True
            )
            if isinstance(fresh, FreshUndoPlan) and fresh.plan.changes
        ]
        return bool(due) and all(
            member.controller.mutations.lists_client_of(fresh)
            for member, fresh in due
        )

    # -- sending -------------------------------------------------------------

    def _confirm(self) -> None:
        if self._sending or not self._ready():
            return
        if self._again:
            self._previews, self._refusal, self._again = None, (), False
            return
        previews, stage = self._previews, self.stage
        assert previews is not None and self.arming is not None

        def still_wanted() -> bool:
            return stage.window is self and not stage.leaving()

        def send() -> tuple[UndoOutcome | str, ...]:
            return tuple(
                _put_back(member, fresh, still_wanted)
                for (member, _), fresh in zip(
                    self._parts, previews, strict=True
                )
            )

        self._sending = self._tried = True
        self.arming.reset()
        if not stage.run(
            send,
            lambda outcomes, error: self._take_all(previews, outcomes, error),
        ):
            self._sending = False
            self._refuse("not undone, another request is not over")

    def _take_all(
        self,
        previews: tuple[FreshUndoPlan | str, ...],
        outcomes: tuple[UndoOutcome | str, ...] | None,
        error: Exception | None,
    ) -> None:
        self._sending = False
        self.stage.refresh()
        if outcomes is None:
            self._refuse("not undone" if error is None else reason(error))
            return
        lines: list[Said] = []
        restored: list[str] = []
        unsent = warns = False
        for (member, entry), fresh, outcome in zip(
            self._parts, previews, outcomes, strict=True
        ):
            name = spelled(member.name)
            settled = (ALREADY_UNDONE, _NOTHING)
            if isinstance(outcome, str) and outcome not in settled:
                unsent = True
                why = f"On {name}: {outcome}"
                if isinstance(outcome, _Unread):
                    why = not_read(name, outcome, self.width - 6)
                lines.append(Said(why, True, on=name))
                continue
            assert entry.record is not None
            if isinstance(outcome, str):
                # Nothing is left to send there: done, save for what stayed.
                left = ""
                if isinstance(fresh, FreshUndoPlan):
                    left = left_behind(entry.record, fresh.plan)
                warns = warns or bool(left)
                lines.append(Said(f"On {name}: {left or outcome}", bool(left)))
                continue
            assert isinstance(fresh, FreshUndoPlan)
            member.controller.apply_changes(outcome.changes)
            left = left_behind(entry.record, fresh.plan)
            warned = [spelled(one) for one in outcome.warnings[:1]]
            said = [one for one in (left, *warned) if one]
            warns = warns or bool(said)
            title = title_of(entry, member.controller.library)
            done = f"Undone: {title[:1].lower()}{title[1:]}"
            put_back = f"On {name}: {'. '.join(said) or done}"
            lines.append(Said(put_back, bool(said)))
            restored.extend(
                together.key(member.name, change.hash)
                for change in fresh.plan.changes
            )
        shows = self.stage.window is self
        if unsent and shows:
            self._refuse(lines)
            return
        if unsent or warns:
            self.stage.warn(" ".join(line.text for line in lines))
        else:
            where = self._title[:1].lower() + self._title[1:]
            self.stage.tell(f"Undone {where}", changed=restored)
        if shows:
            self.stage.close()

    # -- the image -----------------------------------------------------------

    def _heading(self, width: int) -> str:
        return named_within(
            self._sent_to,
            len(self._sent_to),
            width,
            lead="On ",
            joint=" and ",
        )

    def _counted(self, shown: Sequence[Said]) -> Sequence[Said]:
        """The last line of a cut preview counts the instances left out."""
        names = (spelled(member.name) for member, _ in self._parts)
        # A line of an instance not read may cut its name: it says which.
        told = {line.on for line in shown}
        missing = sum(
            name not in told
            and not any(line.text.startswith(f"On {name}:") for line in shown)
            for name in names
        )
        if not missing or shown[-1].text != "…":
            return shown
        left = Said(f"… and {plural(missing, 'more instance')}", True)
        return (*shown[:-1], left)

    def _lines(self) -> Sequence[Said]:
        if self._refusal:
            return self._refusal
        if self._previews is None:
            return (Said("Reading what would be put back…"),)
        said: list[Said] = []
        # A low window cuts from the end: what was not read comes first.
        for (member, entry), fresh in sorted(
            zip(self._parts, self._previews, strict=True),
            key=lambda each: (
                not isinstance(each[1], str) or each[1] == ALREADY_UNDONE
            ),
        ):
            name = spelled(member.name)
            if isinstance(fresh, _Unread):
                lost = not_read(name, fresh, self.width - 6)
                said.append(Said(lost, True, on=name))
                continue
            if isinstance(fresh, str):
                warns = fresh != ALREADY_UNDONE
                said.append(Said(f"On {name}: {fresh}", warns))
                continue
            title = title_of(entry, member.controller.library)
            said.append(Said(f"On {name}: {title}"))
            said.extend(preview_of(fresh.entry, fresh.plan))
        return said


def _collected(
    member: together.Member, entry: JournalEntry
) -> FreshUndoPlan | str:
    try:
        return member.controller.mutations.collect_undo_plan(entry)
    except Exception as error:
        return _Unread(failure_motif(error))


def _put_back(
    member: together.Member,
    fresh: FreshUndoPlan | str,
    still_wanted: Callable[[], bool],
) -> UndoOutcome | str:
    """What one instance answered, or why nothing was put back on it."""
    if isinstance(fresh, str):
        return fresh
    if not fresh.plan.changes:
        return _NOTHING
    try:
        outcome = member.controller.mutations.apply_undo_plan(
            fresh, still_wanted=still_wanted
        )
    except Exception as error:
        return reason(error)
    if outcome is None:
        return "Not undone, the connection changed."
    if outcome.changed:
        return "It changed since it was read, nothing was sent."
    return outcome

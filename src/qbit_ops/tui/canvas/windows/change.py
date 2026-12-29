"""A change to torrents, from a window: what it is asked of, its preview,
and its sending."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from typing import ClassVar, Protocol

from qbit_core.features.category_moves import describe_category_moves
from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
    BulkTorrentChange,
)
from qbit_core.shared.parsers import format_bytes
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.colours import Colour
from qbit_ops.tui.canvas.figures import counted
from qbit_ops.tui.canvas.frame import Frame, clipped, spelled
from qbit_ops.tui.canvas.pages.history_data import cannot_undo
from qbit_ops.tui.canvas.sheet import Field, Note, SheetWindow
from qbit_ops.tui.canvas.stage import MOVING, Stage, reason
from qbit_ops.tui.canvas.window import Arming, Window, fitting
from qbit_ops.tui.state import (
    ActionOutcome,
    FreshActionPlans,
    TorrentRequest,
)

#: What a plan did, once sent.
_DONE = {
    "pause": "Paused",
    "resume": "Resumed",
    "reannounce": "Asked the trackers about",
    "category_set": "Moved",
    "category_clear": "Moved",
    "tag_add": "Tags added to",
    "tag_remove": "Tags removed from",
    "throttle": "Limits set on",
}
#: What `u` is said to undo after a plan. None for what no undo puts back.
_UNDOES = {
    "pause": "Pause",
    "resume": "Resume",
    "category_set": "Category",
    "category_clear": "Category",
    "tag_add": "Tags Added",
    "tag_remove": "Tags Removed",
    "throttle": "Speed Limits",
}
UNCONFIRMED = (
    "Not confirmed: qBittorrent did not answer. It was not sent again."
)
#: Why a torrent is left out of a plan, after its number.
_LEFT_OUT = {
    "already_stopped": "already stopped",
    "already_running": "already running",
    "not_found": "gone from the library",
    "already_set": "already in it",
    "already_cleared": "already without one",
    "already_tagged": "already tagged",
    "not_tagged": "without these tags",
    "already_at_limit": "already at these limits",
}


@dataclass(frozen=True)
class Target:
    """The torrents an action is asked of, as they were when asked."""

    torrents: tuple[TorrentSnapshot, ...]
    #: The hashes of those the filters of the page hide.
    unshown: frozenset[str] = frozenset()
    #: Drops those removed from the selection of the page.
    forget: Callable[[Sequence[str]], None] = lambda hashes: None
    #: The lines of the screen the torrents of some hashes are on.
    rows: Callable[[Collection[str]], Collection[int]] = lambda hashes: ()

    @property
    def hashes(self) -> tuple[str, ...]:
        return tuple(torrent.hash for torrent in self.torrents)

    def on_screen(self) -> Collection[int]:
        """The lines of the screen these torrents are on."""
        return self.rows(frozenset(self.hashes))

    @property
    def hidden(self) -> int:
        return len(self.unshown)

    def without(self, hashes: Sequence[str]) -> Target:
        """The same, those of `hashes` gone from it."""
        gone = set(hashes)
        torrents = tuple(t for t in self.torrents if t.hash not in gone)
        return replace(self, torrents=torrents, unshown=self.unshown - gone)

    @property
    def named(self) -> str:
        if len(self.torrents) == 1:
            return clipped(spelled(self.torrents[0].name), 40)
        return f"{counted(len(self.torrents))} torrents"


def left_out(plan: BulkTorrentActionPlan) -> list[str]:
    """One line per reason some torrents are not part of `plan`."""
    reasons: dict[str, int] = {}
    for skip in plan.skipped:
        reasons[skip.reason] = reasons.get(skip.reason, 0) + 1
    return [
        f"{counted(count)} {_LEFT_OUT.get(why, why.replace('_', ' '))}."
        for why, count in reasons.items()
    ]


def named(changes: Sequence[BulkTorrentChange]) -> str:
    """One torrent by its name, more by their number."""
    if len(changes) == 1:
        return clipped(spelled(changes[0].name), 40)
    return f"{counted(len(changes))} torrents"


def done(plan: BulkTorrentActionPlan) -> str:
    return f"{_DONE[plan.action]} {named(plan.changes)}"


def stepped[Choice](
    order: Sequence[Choice], cursor: Choice | None, step: int
) -> Choice:
    """The choice `step` away from `cursor`: from nothing chosen, the first
    going down and the last going up."""
    if cursor in order:
        here = order.index(cursor) + step
    else:
        here = 0 if step > 0 else -1
    return order[here % len(order)]


def choosing_hints(
    cursor: str | None, *, ready: bool, waiting: bool
) -> Sequence[Hint]:
    """The footer of a window where nothing is chosen until the user
    chooses: `enter` shows once there is a choice."""
    enter = []
    if cursor == "cancel":
        enter = [Hint("enter", "Cancel")]
    elif cursor is not None and (ready or waiting):
        enter = [Hint("enter", "Confirm", off=not ready)]
    return (Hint("↑↓", "Choose"), *enter, Hint("esc", "Cancel"))


class Preview(Protocol):
    @property
    def plans(self) -> tuple[BulkTorrentActionPlan, ...]: ...


class Outcome[Shown](Protocol):
    @property
    def fresh(self) -> Shown: ...
    @property
    def differs(self) -> bool: ...


class Sending[Asked, Shown: Preview, Sent: Outcome]:
    """The preview of what a window asks, read again for each new request,
    and its sending. `confirm` sends only what a second read still says,
    and only once the preview has been on screen long enough to be read.

    Nothing is sent once the window is left or the connection replaced.
    The window says what it draws with `drawn`.
    """

    #: Seconds: longer than a held key takes to repeat.
    armed_after: ClassVar[float] = 0.7

    def __init__(
        self, window: Window, requests: Callable[[], Sequence[Asked]]
    ) -> None:
        self._window = window
        self._stage = window.stage
        self._arming = window.arming = Arming(window.stage, self.armed_after)
        self._requests = requests
        self._generation = self._stage.controller.connection_generation
        #: The preview of `_asked`, once read.
        self._shown: Shown | None = None
        self._asked: tuple[Asked, ...] | None = None
        self._reading = False
        self.sending = False
        #: Why there is no preview.
        self.unread = ""
        #: What came of the last send, or why nothing was.
        self.failure = ""

    @property
    def lost(self) -> bool:
        """The connection is not the one the torrents were aimed on."""
        controller = self._stage.controller
        return controller.connection_generation != self._generation

    # -- what each kind of change does of its own ----------------------------

    def _collect(self, asked: tuple[Asked, ...]) -> Shown | None:
        """Read the preview of `asked`. Worker threads only."""
        raise NotImplementedError

    def _sender(
        self, shown: Shown, asked: tuple[Asked, ...]
    ) -> Callable[[], Sent | None]:
        """What sends `shown`, to run on a worker thread."""
        raise NotImplementedError

    def _sent(self, outcome: Sent, instance: str) -> None:
        """Tell what came of a send which went past its second read."""
        raise NotImplementedError

    # -- the preview and the send ---------------------------------------------

    @property
    def shown(self) -> Shown | None:
        """The preview of what the window asks now."""
        if self.lost or self._asked != tuple(self._requests()):
            return None
        return self._shown

    @property
    def reading(self) -> bool:
        return self._reading

    def _displayed(self) -> object:
        """What the window shows as about to be sent: a new one is read
        again before it can be. None while a send is under way, so that
        the wait starts over if it gives up."""
        return None if self.sending else self.shown

    def drawn(self) -> None:
        self._arming.drawn(self._displayed())

    @property
    def ready(self) -> bool:
        return self._sendable() and self._arming.armed(self._displayed())

    @property
    def waiting(self) -> bool:
        """Whether only the time to read holds the confirmation back."""
        return self._sendable() and self._arming.waiting

    def _sendable(self) -> bool:
        shown = self.shown
        if self.sending or shown is None:
            return False
        return any(plan.changes for plan in shown.plans)

    def advance(self) -> None:
        """Read the preview of a request not read yet."""
        if self.lost:
            if not (self.failure or self.sending):
                self.failure = "The connection changed: nothing will be sent."
            return
        requests = tuple(self._requests())
        if self.sending or self._reading or requests == self._asked:
            return
        self._asked, self._shown = requests, None
        if not requests:
            return
        self._reading = True
        if not self._stage.run(
            lambda: self._collect(requests), self._take_preview
        ):
            self._asked, self._reading = None, False

    def confirm(self) -> None:
        shown = self.shown
        if shown is None or not self.ready:
            return
        status = self._stage.state.status
        host = (status.host or "") if status else ""
        name = spelled(self._stage.controller.name or "")
        instance = name or spelled(host).partition("://")[2] or spelled(host)
        send = self._sender(shown, tuple(self._requests()))
        self.sending, self.failure = True, ""
        # Whatever comes back is read before anything else is sent.
        self._arming.reset()
        if not self._stage.run(
            send,
            lambda outcome, error: self._take_outcome(outcome, error, instance),
        ):
            self.sending = False
            self.failure = "Nothing sent: another request is not over."

    def _wanted(self) -> bool:
        stage = self._stage
        here = stage.window is self._window and not stage.leaving()
        return here and not self.lost

    def _take_preview(
        self, shown: Shown | None, error: Exception | None
    ) -> None:
        self._reading = False
        self._shown = shown
        self.unread = "" if error is None else f"Not read: {reason(error)}"

    def _take_outcome(
        self, outcome: Sent | None, error: Exception | None, instance: str
    ) -> None:
        self.sending = False
        self._stage.refresh()
        if error is not None:
            self._fail(f"Nothing sent: {reason(error)}")
        elif outcome is None:
            left = self._stage.window is not self._window
            why = "" if left else ": the connection changed"
            self._fail(f"Nothing was sent{why}.")
        elif outcome.differs:
            self._shown = outcome.fresh
            self._fail("The library changed: nothing was sent. Check again.")
        else:
            self._sent(outcome, instance)

    def _fail(self, said: str) -> None:
        self.failure = said
        if self._stage.window is not self._window:
            self._stage.warn(said)

    def _tell(
        self, said: str, undo: str = "", changed: Iterable[str] = ()
    ) -> None:
        stage = self._stage
        unrecorded = stage.controller.journal_failure
        if unrecorded:
            stage.warn(f"{said}. {spelled(unrecorded)}")
        else:
            stage.tell(said, undo, changed)
        if stage.window is self._window:
            stage.close()


class Change(Sending[TorrentRequest, FreshActionPlans, ActionOutcome]):
    """The requests a window makes of some torrents."""

    def __init__(
        self,
        window: Window,
        requests: Callable[[], Sequence[TorrentRequest]],
        said: Callable[[ActionOutcome], str],
    ) -> None:
        super().__init__(window, requests)
        self._said = said

    def _collect(
        self, asked: tuple[TorrentRequest, ...]
    ) -> FreshActionPlans | None:
        controller = self._stage.controller
        return controller.collect_action_plans(asked, self._wanted)

    def _sender(
        self, shown: FreshActionPlans, asked: tuple[TorrentRequest, ...]
    ) -> Callable[[], ActionOutcome | None]:
        controller = self._stage.controller
        return lambda: controller.apply_action_plans(shown, asked, self._wanted)

    def _sent(self, outcome: ActionOutcome, instance: str) -> None:
        if outcome.left:
            said = UNCONFIRMED
            if not outcome.unanswered:
                why = outcome.error
                said = "Nothing more was sent."
                if why is not None:
                    said = f"Failed: {reason(why)}"
            for plan in reversed(outcome.sent):
                said = f"{done(plan)}. {said}"
            if self.lost and instance:
                said = f"{said} Sent to {instance}."
            self._fail(said)
            # Read again: what was done counts as such, the rest can be sent.
            self._asked = None
        else:
            said = self._said(outcome)
            # Each plan is one change: the latest is the last one sent. `u`
            # reaches it only if the journal kept something to put back.
            entry = outcome.recorded
            undo = ""
            if entry is not None and not cannot_undo(entry):
                undo = _UNDOES.get(outcome.sent[-1].action, "")
            if self.lost:
                # `u` would mean the instance now on screen.
                undo = ""
                if instance:
                    said = f"{said} on {instance}"
            changed = [c.hash for plan in outcome.sent for c in plan.changes]
            self._tell(said, undo, changed)


class ChangeSheet(SheetWindow):
    """A sheet of values for some torrents, shown before it is sent."""

    note_lines = 4
    #: The lines counted in the place of the window of a single torrent,
    #: whether or not a note is on them.
    lines_for_one: ClassVar[int] = 0

    def __init__(
        self,
        stage: Stage,
        target: Target,
        groups: Sequence[Sequence[Field]],
    ) -> None:
        super().__init__(stage, groups)
        self.target = target
        self.change = Change(self, self.requests, self.said)

    def requests(self) -> Sequence[TorrentRequest]:
        """What these values ask for. Nothing while they change nothing."""
        raise NotImplementedError

    def said(self, outcome: ActionOutcome) -> str:
        """What was done, once all of it was sent."""
        raise NotImplementedError

    @property
    def action(self) -> str:
        return "Set"

    def lit(self) -> Collection[int]:
        return self.target.on_screen()

    def ready(self) -> bool:
        return self.change.ready

    def confirm(self) -> None:
        self.change.confirm()

    def hints(self) -> Sequence[Hint | None]:
        hints = super().hints()
        if not self.change.waiting:
            return hints
        *before, cancel = hints
        return (*before, Hint("enter", self.action, off=True), cancel)

    @property
    def frozen(self) -> bool:
        return self.change.sending

    def advance(self) -> None:
        self.change.advance()

    def pace(self) -> float:
        if self.change.reading or self.change.sending:
            return MOVING
        return super().pace()

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        self.change.drawn()
        #: The last line the notes may use: the buttons and the footer follow.
        self._end = y + frame.height - 7
        return super().body(frame, x, y, width)

    def _draw_notes(self, frame: Frame, x: int, y: int) -> int:
        self._room = self._end - y
        end = super()._draw_notes(frame, x, y)
        if len(self.target.torrents) == 1:
            self._silent = max(0, self.lines_for_one - (end - y))
        return end

    def title(self, frame: Frame, x: int, y: int, width: int, text: str) -> int:
        y = super().title(frame, x, y, width, text)
        torrents = self.target.torrents
        about = self.target.named
        size = sum(torrent.size for torrent in torrents)
        if size:
            about = f"{about}, {format_bytes(size)}"
        faint = frame.palette.faint
        frame.write_centred(x, y, width, clipped(about, width - 6), faint)
        return y + 1

    def notes(self) -> Sequence[Note]:
        """What the window says, within the lines left to it."""
        soft = self.stage.palette.soft
        said = self.remarks()
        return fitting(said, self.note_width, 6, self._room, soft)

    def remarks(self) -> Sequence[Note]:
        """What would change and what stands in the way, the first to keep
        first. Of a single torrent, neither the count nor the reading is
        said: the window and its buttons stay where they are."""
        palette, change = self.stage.palette, self.change
        several = len(self.target.torrents) > 1
        said: list[tuple[str, Colour]] = []
        shown = change.shown
        # Something to send, or a reading which may find something.
        pending = shown is None and change.reading
        for plan in shown.plans if shown else ():
            if plan.changes:
                pending = True
            if plan.changes and several:
                count = counted(len(plan.changes))
                of = counted(len(self.target.torrents))
                said.append((f"{count} of {of} will change.", palette.text))
            said.extend((line, palette.soft) for line in left_out(plan))
            if plan.moves is not None:
                moves = describe_category_moves(plan.moves)
                said.extend((spelled(line), palette.warning) for line in moves)
        if shown is None and change.reading and several:
            said.append(("Reading the library…", palette.soft))
        first: list[tuple[str, Colour]] = [
            (trouble, palette.error)
            for trouble in (change.unread, change.failure)
            if trouble
        ]
        if (said or pending) and self.target.hidden:
            hidden = f"{counted(self.target.hidden)} of them not shown here."
            first.append((hidden, palette.warning))
        if change.sending:
            first.append(("Sending…", palette.soft))
        return [*first, *said]

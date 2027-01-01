"""A change to torrents, from a window: what it is asked of, its preview,
and its sending."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from enum import IntEnum
from functools import cached_property
from typing import ClassVar, Protocol

from qbit_core.config import HOST_VARIABLE
from qbit_core.features.category_moves import (
    CategoryMoves,
    describe_category_moves,
    describe_category_moves_in_one,
)
from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
    BulkTorrentChange,
)
from qbit_core.qbit.client import failure_motif
from qbit_core.shared.parsers import format_bytes
from qbit_core.shared.torrent_states import TorrentSnapshot
from qbit_ops.tui.canvas import together
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.colours import Colour
from qbit_ops.tui.canvas.figures import counted, plural
from qbit_ops.tui.canvas.frame import (
    Frame,
    bounded,
    clipped,
    spelled,
    torrent_name,
    width_of,
)
from qbit_ops.tui.canvas.pages.history_data import Said, cannot_undo
from qbit_ops.tui.canvas.palettes import Palette
from qbit_ops.tui.canvas.sheet import Field, Note, SheetWindow
from qbit_ops.tui.canvas.stage import MOVING, Stage, reason
from qbit_ops.tui.canvas.window import Arming, Window, capped
from qbit_ops.tui.mutations import (
    ActionOutcome,
    FreshActionPlans,
    TorrentRequest,
)
from qbit_ops.tui.state import TuiController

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
_DIFFERS = "The library changed: nothing was sent. Check again."
#: Why a torrent is left out of a plan, after its number.
_LEFT_OUT = {
    "already_stopped": "already stopped",
    "already_running": "already running",
    "not_found": "gone from the library",
    "already_set": "already in it",
    "already_cleared": "already without one",
    "already_at_limit": "already at these limits",
}
#: Left out of a plan of Tags: the count of what will change says enough.
_UNSAID = frozenset({"already_tagged", "not_tagged"})


@dataclass(frozen=True)
class Target:
    """The torrents an action is asked of, as they were when asked.

    A torrent is named by its `together.key`: its hash, and its instance
    while every instance is on screen. What is worked out of them is kept:
    each image asks for it many times.
    """

    torrents: tuple[TorrentSnapshot, ...]
    #: The keys of those the filters of the page hide.
    unshown: frozenset[str] = frozenset()
    #: Drops those removed from the selection of the page.
    forget: Callable[[Sequence[str]], None] = lambda keys: None
    #: The lines of the screen the torrents of some keys are on.
    rows: Callable[[Collection[str]], Collection[int]] = lambda keys: ()
    #: With every instance on screen, the one each torrent is on.
    owners: tuple[together.Member, ...] = ()

    @cached_property
    def hashes(self) -> tuple[str, ...]:
        return tuple(torrent.hash for torrent in self.torrents)

    @cached_property
    def keys(self) -> tuple[str, ...]:
        if not self.owners:
            return self.hashes
        return tuple(
            together.key(owner.name, torrent.hash)
            for owner, torrent in zip(self.owners, self.torrents, strict=True)
        )

    @cached_property
    def shares(
        self,
    ) -> tuple[tuple[together.Member, tuple[TorrentSnapshot, ...]], ...]:
        """The torrents of each instance, the first aimed at first."""
        found: dict[str, list[TorrentSnapshot]] = {}
        members: dict[str, together.Member] = {}
        for owner, torrent in zip(self.owners, self.torrents, strict=False):
            members[owner.name] = owner
            found.setdefault(owner.name, []).append(torrent)
        return tuple((members[name], tuple(found[name])) for name in found)

    def on_screen(self) -> Collection[int]:
        """The lines of the screen these torrents are on."""
        return self.rows(frozenset(self.keys))

    @property
    def hidden(self) -> int:
        return len(self.unshown)

    def without(self, keys: Sequence[str]) -> Target:
        """The same, those of `keys` gone from it."""
        gone = set(keys)
        kept = [
            number for number, key in enumerate(self.keys) if key not in gone
        ]
        return replace(
            self,
            torrents=tuple(self.torrents[number] for number in kept),
            owners=tuple(self.owners[number] for number in kept if self.owners),
            unshown=self.unshown - gone,
        )

    @property
    def where(self) -> str:
        """Which instances the torrents are on, said before anything is
        sent. Nothing while one instance is on screen."""
        names = [spelled(member.name) for member, _ in self.shares]
        return f", on {' and '.join(names)}" if names else ""

    @property
    def named(self) -> str:
        if len(self.torrents) == 1:
            return clipped(torrent_name(self.torrents[0].name), 40)
        return f"{counted(len(self.torrents))} torrents"


def left_out(plan: BulkTorrentActionPlan) -> list[str]:
    """One line per reason some torrents are not part of `plan`."""
    reasons: dict[str, int] = {}
    for skip in plan.skipped:
        if skip.reason not in _UNSAID:
            reasons[skip.reason] = reasons.get(skip.reason, 0) + 1
    return [
        f"{counted(count)} {_LEFT_OUT.get(why, why.replace('_', ' '))}."
        for why, count in reasons.items()
    ]


def named(changes: Sequence[BulkTorrentChange]) -> str:
    """One torrent by its name, more by their number."""
    if len(changes) == 1:
        return clipped(torrent_name(changes[0].name), 40)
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


def failure_line(error: Exception) -> str:
    """What to say of an action which failed, "Failed" said once."""
    why = reason(error)
    return why if why.startswith("Failed") else f"Failed: {why}"


def not_read(name: str, why: str, width: int = 0, past: int = 0) -> str:
    """What is said of an instance which was not read. On `width` cells it
    keeps to one line: the name gives way, never why. A name which fits with
    `past` cells more stays whole; a cut one keeps to `width`."""
    rest = f": {why}, nothing changes."
    if width:
        room = width - len("On ") - len(rest)
        whole = clipped(name, max(1, room + past))
        name = whole if whole == bounded(name) else clipped(name, max(1, room))
    return f"On {name}{rest}"


def missed(name: str, why: str) -> Said:
    """The line of an instance not read, in a preview or a report."""
    return Said(not_read(name, why), True, unread=name, why=why)


def not_recorded(name: str, why: str) -> Said:
    """The line of an instance whose journal did not keep a change."""
    return Said(f"On {name}: {why}", True, on=name, unrecorded=True)


def inked(
    lines: Iterable[Said], palette: Palette, width: int, past: int = 0
) -> list[tuple[str, Colour]]:
    """The lines of a preview or of what came of a send, on `width` cells:
    only what failed is inked as an error, an instance not read warns."""
    return [
        (
            (not_read(line.unread, line.why, width, past), palette.warning)
            if line.unread
            else (line.text, palette.error if line.warns else palette.soft)
        )
        for line in lines
    ]


class Rank(IntEnum):
    """What a confirmation says, by what it keeps first."""

    #: What failed, and what stands in the way.
    STANDS = 0
    #: What was changed and no journal kept.
    UNRECORDED = 1
    #: The instances about to receive.
    RECEIVES = 2
    UNREAD = 3
    #: What a change of category does to files, and to who manages them.
    MOVES = 4
    SWITCHES = 5
    #: What a delete leaves out.
    BESIDES = 6
    #: The files it keeps.
    KEPT = 7
    DONE = 8
    #: What has nothing to send.
    NOTHING = 9


@dataclass(frozen=True)
class Ranked:
    """A note of a confirmation, after its rank."""

    rank: Rank
    text: str
    ink: Colour
    #: The instance it is said of, of several.
    on: str = ""
    #: The torrents it says go there.
    count: int = 0
    #: Of a move: not sure to happen.
    may: bool = False
    #: The cells it may take past the other notes.
    past: int = 0
    #: Of a line ranked by its switch: it says files may move too.
    files: bool = False


#: What the line of an instance not read takes past the notes of a window of
#: 54 cells, for a usual name to stay whole on that one line.
UNREAD_PAST = 4


def _rank(line: Said) -> Rank:
    """What a line told of a send keeps before it."""
    if line.unread:
        return Rank.UNREAD
    if line.unrecorded:
        return Rank.UNRECORDED
    return Rank.STANDS if line.warns else Rank.DONE


def ranked(
    lines: Iterable[Said], palette: Palette, width: int, past: int = 0
) -> list[Ranked]:
    """`inked`, each line after its rank. An instance not read may take
    `past` cells more than the other notes."""
    lines = tuple(lines)
    return [
        Ranked(
            _rank(line),
            text,
            ink,
            on=line.unread or line.on,
            past=past if line.unread else 0,
        )
        for line, (text, ink) in zip(
            lines, inked(lines, palette, width, past), strict=True
        )
    ]


#: What stands for the lines of a rank which do not all fit.
_STANDS_FOR = {
    Rank.STANDS: "Failed on {}.",
    Rank.UNRECORDED: "Not recorded on {}.",
    Rank.UNREAD: "{} could not be read, nothing changes there.",
    Rank.SWITCHES: "Torrents switch to manual on {}.",
    Rank.KEPT: "Files kept on {}.",
}


def _summary(lines: Sequence[Ranked]) -> str | None:
    """What `lines`, all of one rank, say of their instances in one. None
    where they are not of several instances."""
    names = {line.on for line in lines}
    if "" in names:
        return None
    rank, instances = lines[0].rank, plural(len(names), "instance")
    if rank is Rank.RECEIVES:
        torrents = plural(sum(line.count for line in lines), "torrent")
        return f"{torrents} on {instances} in all."
    if rank is Rank.MOVES:
        sure = {line.on for line in lines if not line.may}
        move = "move" if sure == names else "may move"
        return f"Files {move} on {instances}."
    if rank is Rank.SWITCHES and any(line.files for line in lines):
        return f"To manual on {instances}, files may move."
    said = _STANDS_FOR.get(rank)
    return said.format(instances) if said else None


@dataclass
class _Group:
    """The lines of a rank which counts: none leaves the screen unsaid."""

    #: Where they are among the notes.
    at: list[int]
    #: The rows of all of them.
    full: int
    #: The line said in their place, when they do not all fit.
    summary: str | None
    #: The rows kept for the rank before any line of it is placed.
    held: int


def _groups(
    notes: Sequence[Ranked], sizes: Sequence[int], width: int, most: int
) -> dict[Rank, _Group]:
    """The ranks which count, what failed among what stands. Of one
    instance, the first line of a rank holds its place."""
    found: dict[Rank, list[int]] = {}
    for at, note in enumerate(notes):
        # What a delete leaves out may leave the screen with what is done.
        counts = note.rank < Rank.DONE and note.rank is not Rank.BESIDES
        if counts and (note.on or note.rank is not Rank.STANDS):
            found.setdefault(note.rank, []).append(at)
    groups = {}
    for rank, members in found.items():
        full = sum(sizes[at] for at in members)
        counted_in = [notes[at] for at in members]
        if rank is Rank.MOVES:
            # An instance which switches may move its files too.
            counted_in += [note for note in notes if note.files]
        summary = _summary(counted_in)
        held = sizes[members[0]]
        if summary is not None:
            # No more than the lines themselves take.
            held = min(full, len(capped(summary, width, most)))
        groups[rank] = _Group(members, full, summary, held)
    return groups


def _standing(notes: Sequence[Ranked]) -> set[int]:
    """Where the lines are which stand, of no one instance."""
    return {
        at
        for at, note in enumerate(notes)
        if note.rank is Rank.STANDS and not note.on
    }


def note_rows(notes: Sequence[Ranked], usual: int) -> int:
    """The rows each of `notes` may take: more where one names what to check
    of a refusal, the address last."""
    return 8 if any(HOST_VARIABLE in note.text for note in notes) else usual


def by_rank(
    notes: Sequence[Ranked],
    width: int,
    most: int,
    room: int,
    rest: Colour,
    *,
    told: bool,
) -> list[Note]:
    """The rows of `notes` in `room`. Once a send is told of, what failed
    and who receives go first. Where they do not all fit, they go by their
    rank, and no rank before `BESIDES` leaves unsaid: where its lines do
    not all fit, one line says on how many instances, ahead of those
    shown."""
    sizes = [len(capped(note.text, width + note.past, most)) for note in notes]
    if sum(sizes) > room:
        ordered = sorted(notes, key=lambda note: note.rank)
        return _cut(ordered, width, most, room, rest)
    if told:
        # All on screen, lines of these ranks stay in the order they came.
        alike = {
            Rank.UNRECORDED: Rank.STANDS,
            Rank.SWITCHES: Rank.MOVES,
            Rank.BESIDES: Rank.MOVES,
            Rank.KEPT: Rank.MOVES,
        }
        notes = sorted(notes, key=lambda note: alike.get(note.rank, note.rank))
    return [
        (row, note.ink)
        for note in notes
        for row in capped(note.text, width + note.past, most)
    ]


def _cut(
    notes: Sequence[Ranked], width: int, most: int, room: int, rest: Colour
) -> list[Note]:
    """`by_rank` of notes in their order which do not all fit."""

    def rows(
        text: str, ink: Colour, lines: int = most, past: int = 0
    ) -> list[Note]:
        return [(row, ink) for row in capped(text, width + past, lines)]

    sizes = [len(capped(note.text, width + note.past, most)) for note in notes]
    groups = _groups(notes, sizes, width, most)
    standing = _standing(notes)
    # A window with no row left for them still says one.
    room = max(room, 1)
    # One row counts what is left out.
    free = room - 1 - sum(sizes[at] for at in standing)
    free -= sum(group.held for group in groups.values())
    if free < 0:
        # A line which stands for a rank is cut to one row.
        for group in groups.values():
            if group.summary and group.held > 1:
                free += group.held - 1
                group.held = 1
    if free < 0:
        # Then the count of what is left out gives way.
        free += 1
    said: list[Note] = []
    whole: dict[Rank, bool] = {}
    left, stopped = 0, False
    for at, note in enumerate(notes):
        group = groups.get(note.rank)
        if group and (note.rank is not Rank.STANDS or note.on):
            if note.rank not in whole:
                whole[note.rank] = group.full <= free + group.held
                if whole[note.rank]:
                    free -= group.full - group.held
                elif group.summary:
                    said += rows(group.summary, note.ink, group.held)
            placed = whole[note.rank] or (
                group.summary is None and at == group.at[0]
            )
        else:
            placed = at in standing
        if not placed and not stopped:
            if sizes[at] <= free:
                free -= sizes[at]
                placed = True
            else:
                stopped = True
        if placed:
            said += rows(note.text, note.ink, past=note.past)
        else:
            left += 1
    if left and len(said) < room:
        said.append((f"… and {left} more", rest))
    return said[:room]


def troubles(
    change: Sending, palette: Palette, width: int, past: int = 0
) -> list[Ranked]:
    """Why there is no preview, then what came of the last send."""
    unread = [
        Ranked(Rank.STANDS, line, palette.error)
        for line in change.unread.splitlines()
    ]
    report = change.report
    if change.shown is not None:
        # The preview says anew which instances are not read.
        report = tuple(line for line in report if not line.unread)
    return [*unread, *ranked(report, palette, width, past)]


def choosing_hints(
    cursor: str | None, *, ready: bool, waiting: bool, again: bool
) -> Sequence[Hint]:
    """The footer of a window where nothing is chosen until the user
    chooses: `enter` shows once there is a choice."""
    enter = []
    if cursor == "cancel":
        enter = [Hint("enter", "Cancel")]
    elif cursor is not None and (ready or waiting):
        action = "Try Again" if again else "Confirm"
        enter = [Hint("enter", action, off=not ready)]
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
    """The preview of what a window asks, read again for each new request
    and once another client lists the library, and its sending. `confirm`
    sends only what a second read still says, and only once the preview has
    been on screen long enough to be read. One not read is read again.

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
        #: The client the page was listed by as it was asked.
        self._listing: object = None
        self._reading = False
        self.sending = False
        #: Why there is no preview.
        self.unread = ""
        #: What came of the last send, or why nothing was, line by line.
        self.report: tuple[Said, ...] = ()

    @property
    def failure(self) -> str:
        return "\n".join(line.text for line in self.report)

    @property
    def lost(self) -> bool:
        """The connection is not the one the torrents were aimed on."""
        controller = self._stage.controller
        return controller.connection_generation != self._generation

    def listed(self) -> object:
        """The client which listed the torrents on screen."""
        return self._stage.controller.listed_client_identity

    # -- what each kind of change does of its own ----------------------------

    def _collect(self, asked: tuple[Asked, ...]) -> Shown | None:
        """Read the preview of `asked`. Worker threads only."""
        raise NotImplementedError

    def _sender(
        self, shown: Shown, asked: tuple[Asked, ...]
    ) -> Callable[[], Sent | None]:
        """What sends `shown`, to run on a worker thread."""
        raise NotImplementedError

    def _leaving(self) -> None:
        """Just before a confirmed change is sent."""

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
    def again(self) -> bool:
        """Whether all there is to do is to read again."""
        return bool(self.unread) and not (self._reading or self.sending)

    @property
    def ready(self) -> bool:
        if self.again:
            return not self.lost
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
            if not (self.report or self.sending):
                gone = "The connection changed: nothing will be sent."
                self.report = (Said(gone, True),)
            return
        if self.sending or self._reading:
            return
        requests, listing = tuple(self._requests()), self.listed()
        if requests == self._asked and listing == self._listing:
            return
        self._asked, self._listing = requests, listing
        self._shown, self.unread = None, ""
        if not requests:
            return
        self._reading = True
        if not self._stage.run(
            lambda: self._collect(requests), self._take_preview
        ):
            self._asked, self._reading = None, False

    def confirm(self) -> None:
        if not self.ready:
            return
        if self.again:
            self._asked = None
            return
        shown = self.shown
        assert shown is not None
        status = self._stage.state.status
        host = (status.host or "") if status else ""
        name = spelled(self._stage.controller.name or "")
        instance = name or spelled(host).partition("://")[2] or spelled(host)
        send = self._sender(shown, tuple(self._requests()))
        self._leaving()
        self.sending, self.report = True, ()
        # Whatever comes back is read before anything else is sent.
        self._arming.reset()
        if not self._stage.run(
            send,
            lambda outcome, error: self._take_outcome(outcome, error, instance),
        ):
            self.sending = False
            busy = "Nothing sent: another request is not over."
            self.report = (Said(busy, True),)

    def _wanted(self) -> bool:
        stage = self._stage
        here = stage.window is self._window and not stage.leaving()
        return here and not self.lost

    def _take_preview(
        self, shown: Shown | None, error: Exception | None
    ) -> None:
        self._reading = False
        self._shown = shown
        if error is not None:
            self.unread = f"Not read: {reason(error)}"
        elif shown is None:
            # Given up on the way: asked again, it says why.
            self._asked = None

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
            self._fail(_DIFFERS)
        else:
            self._sent(outcome, instance)

    def _fail(self, said: str | Sequence[Said]) -> None:
        """`said` is one failed line, or several, each failed or not."""
        if isinstance(said, str):
            said = (Said(said, True),)
        self.report = tuple(said)
        if self._stage.window is not self._window:
            self._stage.warn(" ".join(line.text for line in self.report))

    def _tell(
        self,
        said: str,
        undo: str = "",
        changed: Iterable[str] = (),
        unrecorded: str | None = None,
    ) -> None:
        stage = self._stage
        if unrecorded is None:
            unrecorded = spelled(stage.controller.journal_failure or "")
        if unrecorded:
            stage.warn(f"{said}. {unrecorded}")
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
        return controller.mutations.collect_action_plans(asked, self._wanted)

    def _sender(
        self, shown: FreshActionPlans, asked: tuple[TorrentRequest, ...]
    ) -> Callable[[], ActionOutcome | None]:
        controller = self._stage.controller
        return lambda: controller.mutations.apply_action_plans(
            shown, asked, self._wanted
        )

    def _sent(self, outcome: ActionOutcome, instance: str) -> None:
        if outcome.left:
            said = _part_sent(outcome)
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


def _part_sent(outcome: ActionOutcome) -> str:
    """What to say of a change which stopped halfway."""
    said = UNCONFIRMED
    if not outcome.unanswered:
        said = "Nothing more was sent."
        if outcome.error is not None:
            said = failure_line(outcome.error)
    for plan in reversed(outcome.sent):
        said = f"{done(plan)}. {said}"
    return said


@dataclass(frozen=True)
class Part[Asked, Fresh]:
    """What one instance answered of its share of a change."""

    member: together.Member
    asked: tuple[Asked, ...]
    #: `None` when it was not read.
    fresh: Fresh | None
    #: Why it was not.
    unread: str = ""


@dataclass(frozen=True)
class Parts[Asked, Fresh: Preview]:
    """The preview of a change over several instances."""

    parts: tuple[Part[Asked, Fresh], ...]

    @property
    def plans(self) -> tuple[BulkTorrentActionPlan, ...]:
        return tuple(
            plan
            for part in self.parts
            if part.fresh is not None
            for plan in part.fresh.plans
        )


@dataclass(frozen=True)
class Reply[Asked, Fresh: Preview, Sent]:
    """What came of sending its share to one instance."""

    part: Part[Asked, Fresh]
    #: `None` when nothing was sent to it.
    outcome: Sent | None = None
    #: Why, when the second read failed.
    error: str = ""
    #: It was to be sent something.
    due: bool = True


@dataclass(frozen=True)
class Replies[Asked, Fresh: Preview, Sent: Outcome]:
    replies: tuple[Reply[Asked, Fresh, Sent], ...]

    @property
    def differs(self) -> bool:
        """Whether every instance to be sent something says otherwise now:
        nothing was sent anywhere."""
        due = [reply for reply in self.replies if reply.due]
        return bool(due) and all(
            reply.outcome is not None and reply.outcome.differs for reply in due
        )

    @property
    def fresh(self) -> Parts[Asked, Fresh]:
        return Parts(
            tuple(
                (
                    replace(reply.part, fresh=reply.outcome.fresh)
                    if reply.outcome is not None
                    else reply.part
                )
                for reply in self.replies
            )
        )


def unsent[Asked, Fresh: Preview, Sent: Outcome](
    reply: Reply[Asked, Fresh, Sent],
) -> str:
    """Why nothing was sent to an instance which was read and was to get
    something. Empty for any other."""
    if reply.error:
        return f"Nothing sent: {reply.error}"
    if not reply.due:
        return ""
    if reply.outcome is None:
        return "Nothing was sent: the connection changed."
    return _DIFFERS if reply.outcome.differs else ""


class Grouped[Asked, Fresh: Preview, Sent: Outcome](
    Sending[Asked, Parts[Asked, Fresh], Replies[Asked, Fresh, Sent]]
):
    """A change over the torrents of several instances: each instance is
    read and sent its own share, by the path of one instance, under one
    confirmation."""

    def __init__(
        self,
        window: Window,
        requests: Callable[[], Sequence[Asked]],
        target: Callable[[], Target],
    ) -> None:
        super().__init__(window, requests)
        self._target = target
        self._generations = {
            member.name: member.controller.connection_generation
            for member, _ in target().shares
        }

    @property
    def lost(self) -> bool:
        return any(
            member.controller.connection_generation
            != self._generations.get(member.name)
            for member, _ in self._target().shares
        )

    def listed(self) -> object:
        return tuple(
            member.controller.listed_client_identity
            for member, _ in self._target().shares
        )

    @property
    def again(self) -> bool:
        """Also once no instance is left to send to, and some not read."""
        if super().again:
            return True
        shown = self.shown
        if shown is None or self.sending or self._sendable():
            return False
        return any(part.unread for part in shown.parts)

    # -- what each kind of change does of its own ----------------------------

    def _share(
        self, asked: tuple[Asked, ...], torrents: tuple[TorrentSnapshot, ...]
    ) -> tuple[Asked, ...]:
        """`asked`, of these torrents alone."""
        raise NotImplementedError

    def _read_one(
        self, controller: TuiController, asked: tuple[Asked, ...]
    ) -> Fresh | None:
        raise NotImplementedError

    def _send_share(
        self, controller: TuiController, part: Part[Asked, Fresh]
    ) -> Sent | None:
        raise NotImplementedError

    # -- the preview and the send ---------------------------------------------

    def _collect(self, asked: tuple[Asked, ...]) -> Parts[Asked, Fresh] | None:
        parts: list[Part[Asked, Fresh]] = []
        for member, torrents in self._target().shares:
            share = self._share(asked, torrents)
            try:
                fresh = self._read_one(member.controller, share)
            except Exception as error:
                parts.append(Part(member, share, None, failure_motif(error)))
                continue
            if fresh is None:
                return None
            parts.append(Part(member, share, fresh))
        # The unread are said first, while all the lines fit.
        return Parts(tuple(sorted(parts, key=lambda part: not part.unread)))

    def _sender(
        self, shown: Parts[Asked, Fresh], asked: tuple[Asked, ...]
    ) -> Callable[[], Replies[Asked, Fresh, Sent] | None]:
        def send() -> Replies[Asked, Fresh, Sent]:
            replies: list[Reply[Asked, Fresh, Sent]] = []
            for part in shown.parts:
                fresh = part.fresh
                if fresh is None or not any(p.changes for p in fresh.plans):
                    replies.append(Reply(part, due=False))
                    continue
                try:
                    outcome = self._send_share(part.member.controller, part)
                except Exception as error:
                    replies.append(Reply(part, error=reason(error)))
                    continue
                replies.append(Reply(part, outcome))
            return Replies(tuple(replies))

        return send


class GroupedChange(Grouped[TorrentRequest, FreshActionPlans, ActionOutcome]):
    """`Change`, over several instances."""

    def __init__(
        self,
        window: Window,
        requests: Callable[[], Sequence[TorrentRequest]],
        said: Callable[[ActionOutcome], str],
        target: Callable[[], Target],
    ) -> None:
        super().__init__(window, requests, target)
        self._said = said

    def _share(
        self,
        asked: tuple[TorrentRequest, ...],
        torrents: tuple[TorrentSnapshot, ...],
    ) -> tuple[TorrentRequest, ...]:
        hashes = tuple(torrent.hash for torrent in torrents)
        return tuple(replace(request, hashes=hashes) for request in asked)

    def _read_one(
        self, controller: TuiController, asked: tuple[TorrentRequest, ...]
    ) -> FreshActionPlans | None:
        return controller.mutations.collect_action_plans(asked, self._wanted)

    def _send_share(
        self,
        controller: TuiController,
        part: Part[TorrentRequest, FreshActionPlans],
    ) -> ActionOutcome | None:
        assert part.fresh is not None
        return controller.mutations.apply_action_plans(
            part.fresh, part.asked, self._wanted
        )

    def _sent(
        self,
        outcome: Replies[TorrentRequest, FreshActionPlans, ActionOutcome],
        instance: str,
    ) -> None:
        lines: list[Said] = []
        unrecorded: list[Said] = []
        sent: dict[str, BulkTorrentActionPlan] = {}
        short = False
        # Every entry `u` puts back together, and what the last one did.
        entries: set[str] = set()
        action = ""
        for reply in outcome.replies:
            name = spelled(reply.part.member.name)
            said, whole, plans = _replied(reply)
            short = short or not whole
            if reply.part.unread:
                lines.append(missed(name, reply.part.unread))
            failed = "" if whole else name
            lines.extend(
                Said(f"On {name}: {line}", not whole, on=failed)
                for line in said
            )
            kept = reply.outcome.entries if reply.outcome else ()
            undoable = [one.path.name for one in kept if not cannot_undo(one)]
            entries.update(undoable)
            if undoable and plans:
                action = plans[-1].action
            journal = reply.part.member.controller.journal_failure
            # One sent nothing keeps what an earlier change left there.
            if journal and reply.outcome and not reply.outcome.differs:
                unrecorded.append(not_recorded(name, spelled(journal)))
            for plan in plans:
                changes = tuple(
                    replace(
                        one,
                        hash=together.key(reply.part.member.name, one.hash),
                    )
                    for one in plan.changes
                )
                if plan.action in sent:
                    changes = (*sent[plan.action].changes, *changes)
                sent[plan.action] = replace(plan, changes=changes)
        lot = frozenset(entries)
        self._stage.lots.update(dict.fromkeys(lot, lot))
        if short:
            self._fail([*lines, *unrecorded])
            # Read again: what was done counts as such, the rest can be sent.
            self._asked = None
            return
        merged = ActionOutcome(
            FreshActionPlans((), 0), sent=tuple(sent.values())
        )
        changed = [c.hash for plan in merged.sent for c in plan.changes]
        # Once one instance alone is on screen, `u` would mean it alone.
        offered = not self.lost and together.shown(self._stage)
        undo = _UNDOES.get(action, "") if offered else ""
        journals = " ".join(line.text for line in unrecorded)
        self._tell(self._said(merged), undo, changed, journals)


def _replied(
    reply: Reply[TorrentRequest, FreshActionPlans, ActionOutcome],
) -> tuple[list[str], bool, tuple[BulkTorrentActionPlan, ...]]:
    """What to say of one instance, whether all it was to get reached it,
    and the plans which did."""
    if reply.part.unread:
        # Its line is said apart, as the preview says it.
        return [], False, ()
    why = unsent(reply)
    if why:
        return [why], False, ()
    outcome = reply.outcome
    if outcome is None:
        return [], True, ()
    if outcome.left:
        return [_part_sent(outcome)], False, outcome.sent
    return [f"{done(plan)}." for plan in outcome.sent], True, outcome.sent


def change_of(
    window: Window,
    target: Target,
    requests: Callable[[], Sequence[TorrentRequest]],
    said: Callable[[ActionOutcome], str],
) -> Change | GroupedChange:
    """The change a window asks of `target`, on one instance or several."""
    if target.owners:
        return GroupedChange(window, requests, said, lambda: target)
    return Change(window, requests, said)


def shares(target: Target, shown: Preview | None) -> Iterable[
    tuple[
        str,
        tuple[TorrentSnapshot, ...],
        Sequence[BulkTorrentActionPlan],
        Said | None,
    ]
]:
    """What a preview says of each instance it is of: what its lines start
    with, the torrents aimed at there, their plans, and the line of one
    not read."""
    if shown is None:
        return
    if not isinstance(shown, Parts):
        yield "", target.torrents, shown.plans, None
        return
    torrents = {member.name: found for member, found in target.shares}
    for part in shown.parts:
        plans = () if part.fresh is None else part.fresh.plans
        name = part.member.name
        lost = missed(spelled(name), part.unread) if part.unread else None
        yield f"On {spelled(name)}: ", torrents[name], plans, lost


#: The plans of Tags: counted together, with no line for what they leave out.
_TAGGING = frozenset({"tag_add", "tag_remove"})


class ChangeSheet(SheetWindow):
    """A sheet of values for some torrents, shown before it is sent."""

    note_lines = 4
    note_past = UNREAD_PAST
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
        self.change = change_of(self, target, self.requests, self.said)

    def requests(self) -> Sequence[TorrentRequest]:
        """What these values ask for. Nothing while they change nothing."""
        raise NotImplementedError

    def said(self, outcome: ActionOutcome) -> str:
        """What was done, once all of it was sent."""
        raise NotImplementedError

    @property
    def action(self) -> str:
        return "Try Again" if self.change.again else "Set"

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
        # The instances are said whole: what names the torrents gives way.
        where = clipped(self.target.where, (width - 6) // 2)
        about = clipped(about, width - 6 - width_of(where)) + where
        frame.write_centred(x, y, width, about, frame.palette.faint)
        return y + 1

    def notes(self) -> Sequence[Note]:
        """What the window says, within the lines left to it."""
        palette, change = self.stage.palette, self.change
        return by_rank(
            self.remarks(),
            self.note_width,
            6,
            self._room,
            palette.soft,
            told=bool(change.report),
        )

    def remarks(self) -> Sequence[Ranked]:
        """What would change and what stands in the way, each after its
        rank. Of a single torrent, neither the count nor the reading is
        said: the window and its buttons stay where they are."""
        palette, change = self.stage.palette, self.change
        several = len(self.target.torrents) > 1
        said: list[Ranked] = []
        shown = change.shown
        # Something to send, or a reading which may find something.
        pending = shown is None and change.reading
        for start, torrents, plans, lost in shares(self.target, shown):
            if lost:
                width = self.note_width
                said.extend(ranked([lost], palette, width, self.note_past))
            # A torrent either plan of Tags changes counts once.
            changed = {item.hash for plan in plans for item in plan.changes}
            tagging = any(plan.action in _TAGGING for plan in plans)
            if changed:
                pending = True
            # Of several instances, one which Tags leaves alone says so.
            if several and (changed or (start and tagging)):
                count = f"{counted(len(changed))} of {counted(len(torrents))}"
                rank = Rank.RECEIVES if changed else Rank.NOTHING
                will = f"{start}{count} will change."
                said.append(
                    Ranked(rank, will, palette.text, start, len(changed))
                )
            # What both plans of Tags say of a torrent is said once.
            unchanged = dict.fromkeys(
                line for plan in plans for line in left_out(plan)
            )
            said.extend(
                Ranked(Rank.NOTHING, f"{start}{line}", palette.soft, start)
                for line in unchanged
            )
            for plan in plans:
                if plan.moves is not None:
                    said.extend(_moving(plan.moves, start, palette.warning))
        if shown is None and change.reading and several:
            reading = "Reading the library…"
            said.append(Ranked(Rank.STANDS, reading, palette.soft))
        first = troubles(change, palette, self.note_width, self.note_past)
        if (said or pending) and self.target.hidden:
            hidden = f"{counted(self.target.hidden)} of them not shown here."
            first.append(Ranked(Rank.STANDS, hidden, palette.warning))
        if change.sending:
            first.append(Ranked(Rank.STANDS, "Sending…", palette.soft))
        return [*first, *said]


def _moving(moves: CategoryMoves, start: str, ink: Colour) -> list[Ranked]:
    """What a change of category says of the files of one instance: the
    torrents which switch to manual, then what moves and what may. One line
    in all of an instance among several."""
    switches = bool(moves.switched_to_manual)
    if start:
        line = describe_category_moves_in_one(moves)
        if line is None:
            return []
        rank = Rank.SWITCHES if switches else Rank.MOVES
        return [
            Ranked(
                rank,
                f"{start}{spelled(line)}",
                ink,
                start,
                may=not moves.moving,
                files=switches and bool(moves.may_move),
            )
        ]
    sure = switches + bool(moves.moving)
    return [
        Ranked(
            Rank.SWITCHES if number < switches else Rank.MOVES,
            f"{start}{spelled(line)}",
            ink,
            start,
            may=number >= sure,
        )
        for number, line in enumerate(describe_category_moves(moves))
    ]

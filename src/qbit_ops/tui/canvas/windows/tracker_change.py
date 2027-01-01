"""Change a tracker: another address, a second one, a new passkey, or its
removal.

Each change is read as the command would plan it, shown, then read again
before it is written. No key and no whole address is ever drawn.
"""

from __future__ import annotations

import re
import shlex
from collections import Counter
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal
from urllib.parse import urlsplit

from qbit_core.errors import InvalidInputError
from qbit_core.features.trackers import (
    PASSKEY_MIN_LENGTH,
    PASSKEY_PLACEHOLDER,
    AmbiguousSourceError,
    PasskeyReplacementPlan,
    PasskeyUrlForm,
    TrackerAdditionPlan,
    TrackerRemovalPlan,
    TrackerReplacementPlan,
    check_passkey_pair,
    has_tracker_host,
    tracker_host_or_none,
    without_keys,
)
from qbit_core.features.undo import is_recordable_tracker
from qbit_core.qbit.client import failure_motif
from qbit_ops.changes_store import JournalEntry
from qbit_ops.command_lines import instance_words
from qbit_ops.tui.canvas import narrow, together
from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.colours import Colour, mix
from qbit_ops.tui.canvas.figures import counted, plural
from qbit_ops.tui.canvas.frame import (
    Frame,
    clipped,
    spelled,
    tracker_host,
    width_of,
)
from qbit_ops.tui.canvas.pages.history_data import Said, cannot_undo
from qbit_ops.tui.canvas.pages.trackers_data import Tracker
from qbit_ops.tui.canvas.palettes import Palette
from qbit_ops.tui.canvas.sheet import Field, Note, SheetWindow, TextField
from qbit_ops.tui.canvas.stage import MOVING, STILL, Stage, reason
from qbit_ops.tui.canvas.typed import typed_address
from qbit_ops.tui.canvas.window import (
    Arming,
    Window,
    draw_box,
    fitting,
    highlight,
)
from qbit_ops.tui.canvas.windows.change import (
    Change,
    Rank,
    Ranked,
    by_rank,
    choosing_hints,
    missed,
    not_recorded,
    ranked,
    stepped,
)
from qbit_ops.tui.mutations import FreshTrackerPlan, TrackerChange

#: Seconds without a key before the instance is asked about a change.
_PAUSE = 0.5
_SCHEMES = ("http", "https", "udp", "ws", "wss")
#: Ten lines hold a failure that names a torrent of any usual length.
_MOST_ROWS = 10
#: The command that can choose among several matching addresses.
_CHOOSING = {"replace": "trackers replace", "add": "trackers add-if-present"}


class _Change:
    """One change being asked: what was read of it, and sending it."""

    def __init__(
        self,
        window: Window,
        told: Callable[[FreshTrackerPlan], str],
        *,
        pause: float = _PAUSE,
        forget: Callable[[], None] = lambda: None,
    ) -> None:
        self.stage = window.stage
        self._window = window
        self._told = told
        self._pause = pause
        #: Called when a choice made so far was not made on what shows now:
        #: the preview changed, or it has only just arrived.
        self._forget = forget
        self.asked: TrackerChange | None = None
        self.shown: FreshTrackerPlan | None = None
        #: Why nothing was changed, line by line.
        self.refusal: tuple[Said, ...] = ()
        #: The preview is not the one asked to be sent: it changed under it.
        self.moved = False
        #: Whether what is left to do is to read again.
        self.again = False
        self.sending = False
        #: The words a command shown here takes to aim the instance asked.
        self.aimed = ""
        self._listing: object = None
        self._ask_at = float("inf")

    def advance(self, change: TrackerChange | None) -> None:
        """A change forgets what was read, then a pause reads it again."""
        self.aimed = self._aim()
        now = self.stage.now
        if change != self.asked or self._is_left_behind():
            if self.shown is not None:
                self._forget()
            self.asked, self.shown, self.refusal = change, None, ()
            self.moved = self.again = False
            self._listing = self._listed()
            self._ask_at = now + self._pause if change else float("inf")
        if change is None or now < self._ask_at:
            return

        def take(
            shown: FreshTrackerPlan | None, error: Exception | None
        ) -> None:
            if change == self.asked:
                self._take_plan(change, shown, error)

        asked = self.stage.run(self._collector(change), take)
        self._ask_at = float("inf") if asked else now + _PAUSE

    # -- the instance asked, one here -----------------------------------------

    def _aim(self) -> str:
        """Aim the instance on screen: no words for the default one."""
        shown = (
            each.name
            for each in self.stage.instances()
            if each.current and not each.default
        )
        return _aimed(next(shown, None))

    def _listed(self) -> object:
        """What the page was read by."""
        return self.stage.controller.listed_client_identity

    def _collector(
        self, change: TrackerChange
    ) -> Callable[[], FreshTrackerPlan | None]:
        controller = self.stage.controller
        return lambda: controller.mutations.collect_tracker_plan(
            change, self._is_wanted
        )

    def _tracker_sender(
        self, shown: FreshTrackerPlan, change: TrackerChange
    ) -> Callable[[], Any]:
        return lambda: self.stage.controller.mutations.apply_tracker_plan(
            shown, change, self._is_wanted
        )

    def current(self) -> bool:
        """Whether what was read is of the instance the page shows."""
        mutations = self.stage.controller.mutations
        return self.shown is not None and mutations.lists_client_of(self.shown)

    def pace(self) -> float:
        return MOVING if self._ask_at < float("inf") else STILL

    def offered(
        self, writes: Callable[[FreshTrackerPlan], object]
    ) -> FreshTrackerPlan | None:
        """What confirming would write: None while there is nothing to."""
        shown = self.shown
        if shown is None or self.sending or self.again or not self.current():
            return None
        return shown if writes(shown) else None

    def confirm(self) -> None:
        if self.again:
            # Read again first: part of it may have been done after all.
            self.asked = None
            self._forget()
            return
        stage, change, shown = self.stage, self.asked, self.shown
        assert change is not None and shown is not None
        self.sending = True
        if not stage.run(
            self._tracker_sender(shown, change),
            lambda outcome, error: self._take_outcome(change, outcome, error),
        ):
            self.sending = False
            self._refuse("not changed, another request is not over")

    def _is_wanted(self) -> bool:
        return self.stage.window is self._window and not self.stage.leaving()

    def _is_left_behind(self) -> bool:
        """Whether the page was read by another client since."""
        listing = self._listed()
        waits = self.shown is None or self.sending or self.current()
        return not waits and listing != self._listing

    def _take_plan(
        self,
        change: TrackerChange,
        shown: FreshTrackerPlan | None,
        error: Exception | None,
    ) -> None:
        self.shown, self._ask_at = shown, float("inf")
        if shown is not None:
            self._forget()
        if error is not None:
            said = _said(error, change, self.aimed)
            self.refusal = (Said(_sentence(said), True),)
            # What was badly asked stays so until it is changed.
            refused = (InvalidInputError, AmbiguousSourceError)
            self.again = not isinstance(error, refused)
        elif shown is not None and not self.current():
            self.stage.refresh()

    def _take_outcome(
        self,
        change: TrackerChange,
        outcome: tuple[bool, FreshTrackerPlan] | None,
        error: Exception | None,
    ) -> None:
        self.sending = False
        stage, shows = self.stage, self.stage.window is self._window
        stage.refresh()
        unsent = "not changed"
        if outcome is not None:
            sent, fresh = outcome
            if sent:
                self._tell(self._told(fresh))
                if shows:
                    stage.close()
                return
            self.shown, self.moved = fresh, True
            self._forget()
            unsent = "not changed, the preview no longer holds"
            if shows:
                return
        elif shows:
            unsent = "not changed, the connection changed"
        said = unsent if error is None else _said(error, change, self.aimed)
        if shows:
            self._refuse(said)
        else:
            stage.warn(_sentence(said))

    def _tell(self, told: str) -> None:
        failure = self.stage.controller.journal_failure
        if failure is None:
            self.stage.tell(told)
        else:
            self.stage.warn(f"{told}. {spelled(failure)}")

    def _refuse(self, said: str | Sequence[Said]) -> None:
        """`said` is one failed line, or several, each failed or not."""
        if isinstance(said, str):
            said = (Said(_sentence(said), True),)
        self.refusal = tuple(said)
        self.shown, self.again = None, True


@dataclass(frozen=True)
class _Part:
    """What one instance would be written."""

    member: together.Member
    #: `None` when it was not read.
    shown: FreshTrackerPlan | None
    unread: str = ""


@dataclass(frozen=True)
class _Across(FreshTrackerPlan):
    """What a change would write over several instances: `plan` adds up what
    it would write on each, `parts` says what each receives."""

    parts: tuple[_Part, ...] = ()
    #: A line per instance not read, said before the rest.
    unread: tuple[Said, ...] = ()


@dataclass(frozen=True)
class _Reply:
    """What came of sending its part to one instance."""

    part: _Part
    #: Whether it was sent, and what was read before sending.
    outcome: tuple[bool, FreshTrackerPlan] | None = None
    error: str = ""


class _ChangeTogether(_Change):
    """`_Change` over several instances: each is read and sent its own part,
    by the path of one instance, under one confirmation."""

    def __init__(
        self,
        window: Window,
        told: Callable[[FreshTrackerPlan], str],
        members: Sequence[together.Member],
        *,
        pause: float = _PAUSE,
        forget: Callable[[], None] = lambda: None,
    ) -> None:
        super().__init__(window, told, pause=pause, forget=forget)
        self._members = tuple(members)
        #: The journal entries of the last send, filled as it goes.
        self._entries: list[JournalEntry] = []

    def current(self) -> bool:
        shown = self.shown
        return isinstance(shown, _Across) and all(
            part.member.controller.mutations.lists_client_of(part.shown)
            for part in shown.parts
            if part.shown is not None
        )

    def _aim(self) -> str:
        # A refusal of them all is the first one's.
        return _aimed(self._members[0].name)

    def _listed(self) -> object:
        return tuple(
            member.controller.listed_client_identity for member in self._members
        )

    def _collector(
        self, change: TrackerChange
    ) -> Callable[[], FreshTrackerPlan | None]:
        def collect() -> FreshTrackerPlan | None:
            parts: list[_Part] = []
            refused: list[Exception] = []
            for member in self._members:
                try:
                    shown = member.controller.mutations.collect_tracker_plan(
                        change, self._is_wanted
                    )
                except Exception as error:
                    parts.append(_Part(member, None, failure_motif(error)))
                    refused.append(error)
                    continue
                if shown is None:
                    return None
                parts.append(_Part(member, shown))
            if len(refused) == len(parts):
                raise refused[0]
            return _added(parts)

        return collect

    def _tracker_sender(
        self, shown: FreshTrackerPlan, change: TrackerChange
    ) -> Callable[[], Any]:
        assert isinstance(shown, _Across)
        entries: list[JournalEntry] = []
        self._entries = entries

        def send() -> list[_Reply]:
            replies: list[_Reply] = []
            for part in shown.parts:
                fresh = part.shown
                if fresh is None:
                    # It may hold the tracker: it was not reached.
                    replies.append(_Reply(part))
                    continue
                if not fresh.plan.changes:
                    continue
                mutations = part.member.controller.mutations
                try:
                    outcome = mutations.apply_tracker_plan(
                        fresh, change, self._is_wanted, entries.append
                    )
                except Exception as error:
                    said = _said(error, change, _aimed(part.member.name))
                    replies.append(_Reply(part, error=said))
                    continue
                replies.append(_Reply(part, outcome))
            return replies

        return send

    def _take_outcome(
        self, change: TrackerChange, outcome: Any, error: Exception | None
    ) -> None:
        if error is not None:
            super()._take_outcome(change, None, error)
            return
        self.sending = False
        stage, shows = self.stage, self.stage.window is self._window
        stage.refresh()
        replies: list[_Reply] = outcome
        report: list[Said] = []
        sent: list[_Part] = []
        unrecorded: list[Said] = []
        differs: dict[str, FreshTrackerPlan] = {}
        for reply in replies:
            member = reply.part.member
            name = spelled(member.name)
            if reply.part.shown is None:
                report.append(missed(name, reply.part.unread))
            elif reply.error:
                said = f"On {name}: {reply.error}"
                report.append(Said(said, True, on=name))
            elif reply.outcome is None:
                why = "not changed, the connection changed"
                report.append(Said(f"On {name}: {why}", True, on=name))
            elif not reply.outcome[0]:
                differs[member.name] = reply.outcome[1]
                why = "not changed, the preview no longer holds"
                report.append(Said(f"On {name}: {why}", True, on=name))
            else:
                sent.append(replace(reply.part, shown=reply.outcome[1]))
                journal = member.controller.journal_failure
                if journal:
                    unrecorded.append(not_recorded(name, spelled(journal)))
        lot = frozenset(
            entry.path.name for entry in self._entries if not cannot_undo(entry)
        )
        stage.lots.update(dict.fromkeys(lot, lot))
        if len(sent) == len(replies):
            said = self._told(_added(sent))
            if unrecorded:
                lines = (line.text for line in unrecorded)
                stage.warn(". ".join((said, *lines)))
            else:
                stage.tell(said)
            if shows:
                stage.close()
            return
        shown = self.shown
        asked = sum(reply.part.shown is not None for reply in replies)
        if len(differs) == asked and isinstance(shown, _Across):
            # Nothing was sent anywhere: what would be is shown instead.
            self.shown, self.moved = (
                _added(
                    [
                        replace(
                            part,
                            shown=differs.get(part.member.name, part.shown),
                        )
                        for part in shown.parts
                    ]
                ),
                True,
            )
            self._forget()
            if not shows:
                stage.warn("Not changed, the preview no longer holds")
            return
        for part in sent:
            said = self._told(_added([part]))
            report.append(Said(f"On {spelled(part.member.name)}: {said}"))
        report.extend(unrecorded)
        if shows:
            # Read again: what was done counts as such, the rest can be sent.
            self._refuse(report)
        else:
            stage.warn(" ".join(line.text for line in report))


def _added(parts: Sequence[_Part]) -> _Across:
    """The parts read, added up as one preview. One at least was read."""
    read = [part.shown for part in parts if part.shown is not None]
    plans = [each.plan for each in read]
    changes: Any = tuple(change for plan in plans for change in plan.changes)
    first = plans[0]
    if isinstance(first, TrackerAdditionPlan):
        first = replace(
            first,
            already_had_target=tuple(
                one
                for plan in plans
                if isinstance(plan, TrackerAdditionPlan)
                for one in plan.already_had_target
            ),
        )
    if isinstance(first, PasskeyReplacementPlan):
        rotations = [
            plan for plan in plans if isinstance(plan, PasskeyReplacementPlan)
        ]
        forms: Counter[str] = Counter()
        for plan in rotations:
            for form in plan.forms:
                forms[form.form] += form.torrent_count
        first = replace(
            first,
            already_up_to_date=sum(p.already_up_to_date for p in rotations),
            written_otherwise=sum(p.written_otherwise for p in rotations),
            forms=tuple(PasskeyUrlForm(*each) for each in forms.items()),
        )
    return _Across(
        replace(first, changes=changes),
        0,
        bare=sum(each.bare for each in read),
        # The same other trackers may be on each: not added.
        elsewhere=max(each.elsewhere for each in read),
        notes=tuple(
            dict.fromkeys(note for each in read for note in each.notes)
        ),
        parts=tuple(parts),
        unread=tuple(
            missed(spelled(part.member.name), part.unread)
            for part in parts
            if part.unread
        ),
    )


def _stated(notes: Sequence[Note]) -> list[Ranked]:
    """Lines of the sheet itself, of no one instance: none is cut."""
    return [Ranked(Rank.STANDS, text, ink) for text, ink in notes]


def _unread(
    shown: FreshTrackerPlan, palette: Palette, width: int
) -> list[Ranked]:
    """What could not be read: ahead of the other lines."""
    if not isinstance(shown, _Across):
        return []
    return ranked(shown.unread, palette, width)


def _per_instance(shown: FreshTrackerPlan, ink: Colour) -> Sequence[Ranked]:
    """What each instance receives."""
    if not isinstance(shown, _Across):
        return ()
    received = [
        (spelled(part.member.name), len(part.shown.plan.changes))
        for part in shown.parts
        if part.shown is not None and part.shown.plan.changes
    ]
    return [
        Ranked(
            Rank.RECEIVES,
            f"On {name}: {plural(count, 'torrent')}",
            ink,
            name,
            count,
        )
        for name, count in received
    ]


def _change(
    window: Window,
    told: Callable[[FreshTrackerPlan], str],
    holders: Sequence[together.Member],
    *,
    pause: float = _PAUSE,
    forget: Callable[[], None] = lambda: None,
) -> _Change:
    """A change asked of one instance, or of every one of `holders`."""
    if holders:
        return _ChangeTogether(
            window, told, holders, pause=pause, forget=forget
        )
    return _Change(window, told, pause=pause, forget=forget)


def _sentence(said: str) -> str:
    return said[:1].upper() + said[1:]


def _agreed(count: int, one: str, many: str) -> str:
    return one if count == 1 else many


def _form_line(form: str, count: int, width: int) -> str:
    """One way an address holds the old key, in `width` cells over two rows."""
    tail = f", {plural(count, 'torrent')}"
    # The two cells left over keep a second row from spilling into a third.
    shown = without_keys(spelled(form))
    return f"{clipped(shown, width - width_of(tail) - 2)}{tail}"


def _announced(tracker: Tracker) -> str:
    """The torrents on `tracker`, as a floor when some were not read."""
    count = tracker.figures.torrent_count
    if tracker.announces.unread:
        return f"{counted(count)}+ torrents"
    return plural(count, "torrent")


def _aimed(name: str | None) -> str:
    """The words which make a command aim the instance `name`, if named."""
    return "".join(f" {shlex.quote(word)}" for word in instance_words(name))


def _said(error: Exception, change: TrackerChange, aimed: str) -> str:
    """Why it failed, without any key of what was typed."""
    if isinstance(error, AmbiguousSourceError):
        # Its own message lists the addresses it could not choose from.
        command = f"{_CHOOSING[change.kind]}{aimed}"
        said = "Several addresses match. Choose one with"
        return f"{said} {command} --source-index."
    said = reason(error)
    words = re.split(r"[/?&=#]", change.target.partition("://")[2])[1:]
    long_words = (word for word in words if len(word) >= PASSKEY_MIN_LENGTH)
    for secret in (change.old_passkey, change.passkey, *long_words):
        if secret:
            said = re.sub(re.escape(secret), "<key>", said, flags=re.I)
    return without_keys(said)


class _AddressField(TextField):
    def shown(self) -> str:
        return without_keys(typed_address(self.value))


class _KeyField(TextField):
    """A passkey: one dot per character."""

    def __init__(
        self, label: str, *, needed: Callable[[], bool] = lambda: True
    ) -> None:
        super().__init__(label)
        self._needed = needed

    def shown(self) -> str:
        return "•" * len(self.value) if self._needed() else ""

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        if self._needed():
            super().draw(frame, x, y, width, here=here)
            return
        # Nothing to type: the whole line is written as an entry turned off.
        palette, end = frame.palette, x + width - 1
        label = palette.text if here else palette.soft
        ground = palette.background
        frame.write(x, y, self.label, mix(label, ground, 0.45), bold=here)
        frame.write_right(
            end, y, "not needed", mix(palette.faint, ground, 0.45)
        )
        if here:
            frame.write(end, y, "▏", mix(palette.text, ground, 0.45))

    def press_key(self, key: str) -> None:
        if self._needed():
            super().press_key(key)

    def paste(self, text: str) -> None:
        if self._needed():
            super().paste(text)


class _TrackerSheet(SheetWindow):
    """A sheet about one tracker, named under its title."""

    width = 66
    note_width = 56
    note_lines = 6
    heading = ""
    #: What the right button says.
    verb: str

    def __init__(
        self,
        stage: Stage,
        fields: Sequence[Field],
        heading: str,
        subtitle: str,
        lit: Callable[[], Collection[int]],
        holders: Sequence[together.Member] = (),
    ) -> None:
        super().__init__(stage, (fields,))
        self._heading, self._subtitle = heading, subtitle
        self._lit = lit
        self._change = _change(self, self._told, holders)
        self._arming = self.arming = Arming(stage, Change.armed_after)

    def lit(self) -> Collection[int]:
        return self._lit()

    def _request(self) -> TrackerChange | None:
        """The change as the fields write it, once they are whole."""
        raise NotImplementedError

    def _mistake(self) -> str:
        """What is wrong with the fields, before the instance is asked."""
        raise NotImplementedError

    def _preview(self, shown: FreshTrackerPlan) -> Sequence[Note]:
        raise NotImplementedError

    def _would_write(self, shown: FreshTrackerPlan) -> bool:
        return bool(shown.plan.changes)

    def _told(self, sent: FreshTrackerPlan) -> str:
        raise NotImplementedError

    def title(self, frame: Frame, x: int, y: int, width: int, text: str) -> int:
        frame.write_centred(
            x, y, width, clipped(self._heading, width - 4), bold=True
        )
        said = clipped(self._subtitle, width - 4)
        frame.write_centred(x, y + 1, width, said, frame.palette.soft)
        return y + 2

    def advance(self) -> None:
        self._change.advance(self._request())

    def pace(self) -> float:
        return min(self._change.pace(), super().pace())

    def notes(self) -> Sequence[Note]:
        """Wrapped, and cut by rank where the window does not hold them."""
        return by_rank(
            self._said_notes(),
            self.note_width,
            _MOST_ROWS,
            self._room,
            self.stage.palette.soft,
            told=False,
        )

    def _said_notes(self) -> Sequence[Ranked]:
        palette, change = self.stage.palette, self._change
        if change.sending:
            return _stated([("Changing…", palette.soft)])
        if self._mistake():
            return _stated([(self._mistake(), palette.warning)])
        if change.refusal:
            return ranked(change.refusal, palette, self.note_width)
        if change.shown is None:
            reading = [("Reading the library…", palette.soft)]
            return _stated(reading) if change.asked else []
        told = _stated(self._preview(change.shown))
        told.extend(_per_instance(change.shown, palette.soft))
        told[:0] = _unread(change.shown, palette, self.note_width)
        if change.moved:
            told[:0] = _stated([("Changed since the preview", palette.warning)])
        return told

    def _draw_notes(self, frame: Frame, x: int, y: int) -> int:
        self._room = self._end - y
        return super()._draw_notes(frame, x, y)

    @property
    def action(self) -> str:
        return "Try Again" if self._change.again else self.verb

    @property
    def frozen(self) -> bool:
        return self._change.sending

    def ready(self) -> bool:
        change = self._change
        if change.asked is None or self._request() != change.asked:
            return False
        if change.again:
            return True
        offered = change.offered(self._would_write)
        return offered is not None and self._arming.armed(offered)

    def confirm(self) -> None:
        self._arming.reset()
        self._change.confirm()

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        self._arming.drawn(self._change.offered(self._would_write))
        # A short window draws no button, and keeps the top bar.
        kept = narrow.KEPT_LINES if narrow.short(frame.height) else 7
        self._end = y + frame.height - kept
        return super().body(frame, x, y, width)

    def hints(self) -> Sequence[Hint | None]:
        hints = super().hints()
        if self.frozen or not self._arming.waiting:
            return hints
        *before, leave = hints
        return (*before, Hint("enter", self.action, off=True), leave)


class AddressSheet(_TrackerSheet):
    """Replace the address of a tracker, or add a second one next to it."""

    def __init__(
        self,
        stage: Stage,
        tracker: Tracker,
        kind: Literal["replace", "add"],
        lit: Callable[[], Collection[int]],
        holders: Sequence[together.Member] = (),
    ) -> None:
        self._kind: Literal["replace", "add"] = kind
        self._tracker = tracker
        self.verb = "Replace" if kind == "replace" else "Add"
        self._address = _AddressField(
            "Address", placeholder="https://new.example/announce/{passkey}"
        )
        self._key = _KeyField("Passkey", needed=self._takes_key)
        heading = f"Replace {tracker.name}"
        said = _announced(tracker)
        one = (
            tracker.figures.torrent_count == 1 and not tracker.announces.unread
        )
        subtitle = f"{said} {'announces' if one else 'announce'} to it"
        if off := tracker.announces.off:
            addresses = "1 address" if off == 1 else f"{counted(off)} addresses"
            subtitle = (
                f"{said} {'lists' if one else 'list'} it, {addresses} off"
            )
        if kind == "add":
            heading = "Add a Second Tracker"
            subtitle = f"Next to {tracker.name}, on {said}"
        fields = (self._address, self._key)
        super().__init__(stage, fields, heading, subtitle, lit, holders)

    def _takes_key(self) -> bool:
        return PASSKEY_PLACEHOLDER in self._address.value

    def _mistake(self) -> str:
        value = self._address.value.strip()
        if not value:
            return ""
        probe = value.replace(PASSKEY_PLACEHOLDER, "key")
        if not _is_address(probe):
            return "Use a full address, like https://host/announce."
        if not _names_a_host(value):
            command = f"{_CHOOSING[self._kind]}{self._change.aimed}"
            return f"This host cannot be shown: use {command}."
        if has_tracker_host([probe], self._tracker.identity):
            return "Choose another tracker: they already announce to this one."
        return ""

    def _request(self) -> TrackerChange | None:
        value, key = self._address.value.strip(), self._key.value.strip()
        templated = PASSKEY_PLACEHOLDER in value
        if not value or self._mistake() or (templated and not key):
            return None
        return TrackerChange(
            self._kind,
            self._tracker.identity,
            target=value,
            passkey=key if templated else "",
        )

    def _host(self, shown: FreshTrackerPlan) -> str:
        plan = shown.plan
        assert isinstance(plan, TrackerReplacementPlan | TrackerAdditionPlan)
        host = tracker_host_or_none(plan.target_tracker) or "the new address"
        return tracker_host(host)

    def _counts(self, shown: FreshTrackerPlan) -> tuple[int, int]:
        """Torrents that gain the address, and those that have it already."""
        plan = shown.plan
        if isinstance(plan, TrackerAdditionPlan):
            return len(plan.changes), len(plan.already_had_target)
        assert isinstance(plan, TrackerReplacementPlan)
        had = sum(one.already_had_target for one in plan.changes)
        return len(plan.changes) - had, had

    def _preview(self, shown: FreshTrackerPlan) -> Sequence[Note]:
        palette, adds = self.stage.palette, self._kind == "add"
        gain, had = self._counts(shown)
        verb = _agreed(gain, "moves", "move")
        if adds:
            verb = _agreed(gain, "also announces", "also announce")
        host = self._host(shown)
        told = [(f"{plural(gain, 'torrent')} {verb} to {host}", palette.text)]
        if had:
            then = _agreed(had, "its old address goes", "their old one goes")
            if adds:
                then = _agreed(had, "left as it is", "left as they are")
            verb = _agreed(had, "announces", "announce")
            said = f"{counted(had)} already {verb} there: {then}"
            told.append((said, palette.soft))
        plan = shown.plan
        if isinstance(plan, TrackerReplacementPlan) and plan.key_lost_count:
            lost = counted(plan.key_lost_count)
            whose = _agreed(plan.key_lost_count, "its", "their")
            said = f"{lost} would lose {whose} key: the new address has none"
            told.append((said, palette.warning))
        told.extend((note, palette.warning) for note in shown.notes)
        return told

    def _told(self, sent: FreshTrackerPlan) -> str:
        if self._kind == "replace":
            return f"Replaced {self._tracker.name} with {self._host(sent)}"
        count = len(sent.plan.changes)
        verb = _agreed(count, "also announces", "also announce")
        return f"{plural(count, 'torrent')} {verb} to {self._host(sent)}"


def _is_address(value: str) -> bool:
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError:
        return False
    whole = not any(character.isspace() for character in value)
    return whole and parts.scheme.lower() in _SCHEMES and bool(host)


def _names_a_host(value: str) -> bool:
    """Whether the host of an address has the form of one, as the change
    journal reads it.
    """
    parts = urlsplit(value)
    host = parts.netloc.rpartition("@")[2]
    if not host.startswith("["):
        # The journal also takes a long word for a key: shortened first.
        host = re.sub(
            r"[A-Za-z0-9_-]+",
            lambda word: "1" if word.group().isdigit() else "a",
            host,
        )
    return is_recordable_tracker(f"{parts.scheme}://{host}")


class PasskeySheet(_TrackerSheet):
    """Replace the passkey in the addresses of one tracker. Where it is
    shows, never what it is worth."""

    verb = "Change"

    def __init__(
        self,
        stage: Stage,
        tracker: Tracker,
        lit: Callable[[], Collection[int]],
        holders: Sequence[together.Member] = (),
    ) -> None:
        self._tracker = tracker
        self._old = _KeyField("Old Passkey")
        self._new = _KeyField("New Passkey")
        super().__init__(
            stage,
            (self._old, self._new),
            "Change Passkey",
            f"{tracker.name}, {_announced(tracker)}",
            lit,
            holders,
        )

    def _mistake(self) -> str:
        old, new = self._old.value.strip(), self._new.value.strip()
        if not old or not new:
            return ""
        try:
            check_passkey_pair(old, new)
        except InvalidInputError as error:
            return str(error)
        return ""

    def _request(self) -> TrackerChange | None:
        old, new = self._old.value.strip(), self._new.value.strip()
        if not old or not new or self._mistake():
            return None
        return TrackerChange(
            "passkey", self._tracker.identity, passkey=new, old_passkey=old
        )

    def _preview(self, shown: FreshTrackerPlan) -> Sequence[Note]:
        palette, plan = self.stage.palette, shown.plan
        assert isinstance(plan, PasskeyReplacementPlan)
        other = ""
        if plan.written_otherwise:
            count = plan.written_otherwise
            verb = _agreed(count, "holds", "hold")
            said = f"{plural(count, 'torrent')} {verb}"
            other = f"{said} the old key written another way: left so"
        if not self._would_write(shown):
            none = f"No address of {self._tracker.name} holds the old key"
            if not plan.changes and plan.already_up_to_date:
                none = "Already replaced, or the two keys swapped"
            return [(other or none, palette.warning)]
        # An address may be of any length, and the window stays whole.
        width = 2 * self.note_width
        told = [
            (_form_line(form.form, form.torrent_count, width), palette.text)
            for form in plan.forms
        ]
        room = self.note_lines - 3
        if len(told) > room:
            more = len(told) - room + 1
            told[room - 1 :] = [(f"and {counted(more)} more", palette.soft)]
        if shown.elsewhere:
            count = plural(shown.elsewhere, "other tracker")
            said = f"The old key is also on {count}: left there"
            told.append((said, palette.warning))
        if other:
            told.append((other, palette.warning))
        told.extend((note, palette.warning) for note in shown.notes)
        return told

    def _told(self, sent: FreshTrackerPlan) -> str:
        return "Passkey changed"


class RemoveWindow(Window):
    """Take a tracker off its torrents. Nothing is chosen until the user
    chooses."""

    width = 52

    def __init__(
        self,
        stage: Stage,
        tracker: Tracker,
        lit: Callable[[], Collection[int]],
        holders: Sequence[together.Member] = (),
    ) -> None:
        super().__init__(stage)
        self._tracker = tracker
        self._lit = lit
        self._request = TrackerChange("remove", tracker.identity)
        self._change = _change(
            self,
            self._told,
            holders,
            pause=0.0,
            forget=self._choose_again,
        )
        #: Under the cursor: the removal, `cancel`, or nothing yet.
        self.cursor: Literal["remove", "cancel"] | None = None
        self._arming = self.arming = Arming(stage, Change.armed_after)

    def advance(self) -> None:
        self._change.advance(self._request)

    def lit(self) -> Collection[int]:
        return self._lit()

    def _choose_again(self) -> None:
        self.cursor = None

    def pace(self) -> float:
        return min(self._change.pace(), super().pace())

    def _told(self, sent: FreshTrackerPlan) -> str:
        said = plural(len(sent.plan.changes), "torrent")
        return f"Removed {self._tracker.name} from {said}"

    # -- what it says ------------------------------------------------------

    def _count(self) -> int:
        shown = self._change.shown
        return 0 if shown is None else len(shown.plan.changes)

    def _label(self) -> str:
        if self._change.again:
            return "Try Again"
        count = self._count()
        if not count:
            return "Remove"
        word = "Torrent" if count == 1 else "Torrents"
        return f"Remove From {counted(count)} {word}"

    def _offered(self) -> FreshTrackerPlan | None:
        return self._change.offered(lambda shown: shown.plan.changes)

    def _ready(self) -> bool:
        change = self._change
        if change.sending:
            return False
        if change.again:
            return True
        offered = self._offered()
        return offered is not None and self._arming.armed(offered)

    def _note(self) -> str:
        change = self._change
        if change.sending:
            return "Removing…"
        shown = change.shown
        if shown is None:
            return "" if change.refusal else "Reading the library…"
        assert isinstance(shown.plan, TrackerRemovalPlan)
        count, bare = self._count(), shown.bare
        if not count:
            return "No torrent announces to it any more"
        if not bare:
            return "Each one keeps another tracker"
        if bare == count:
            return "None of them has another tracker"
        word = "has" if bare == 1 else "have"
        return f"{counted(bare)} of them {word} no other tracker"

    # -- the image ---------------------------------------------------------

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        self._arming.drawn(self._offered())
        palette = frame.palette
        title = clipped(f"Remove {self._tracker.name}?", width - 4)
        frame.write_centred(x, y, width, title, bold=True)
        said = "The torrents and their files stay."
        frame.write_centred(x, y + 1, width, said, palette.faint)
        ready, removing = self._ready(), self.cursor == "remove"
        line = self._button(
            frame,
            x,
            y + 2,
            width,
            self._label(),
            palette.error if ready else palette.faint,
            bold=ready,
            chosen=removing,
            press=self._press,
            note=self._note(),
            note_ink=palette.soft if ready and removing else palette.faint,
        )
        line = self._button(
            frame,
            x,
            line,
            width,
            "Close" if self._change.sending else "Cancel",
            palette.text,
            bold=True,
            chosen=self.cursor == "cancel",
            press=self.stage.close,
        )
        # What is left of the screen, its edges and the footer apart.
        room = frame.height - 4 - (line - y)
        return self._draw_warnings(frame, x, line, width, room)

    def _button(
        self,
        frame: Frame,
        x: int,
        y: int,
        width: int,
        label: str,
        ink: tuple[int, int, int],
        *,
        bold: bool,
        chosen: bool,
        press: Callable[[], None],
        note: str = "",
        note_ink: tuple[int, int, int] | None = None,
    ) -> int:
        lines = 2 if note else 1
        draw_box(frame, x + 2, y, width - 4, lines, frame.palette.line)
        if chosen:
            for line in range(y + 1, y + 1 + lines):
                highlight(frame, x + 3, line, width - 6)
        frame.write_centred(x + 2, y + 1, width - 4, label, ink, bold=bold)
        if note:
            under = note_ink or frame.palette.faint
            frame.write_centred(x + 2, y + 2, width - 4, note, under)
        end = y + lines + 2
        self.zones.append(Zone(x + 2, y, x + width - 2, end, press))
        return end

    def _draw_warnings(
        self, frame: Frame, x: int, y: int, width: int, room: int
    ) -> int:
        palette, change = frame.palette, self._change
        warnings: list[Ranked] = []
        if change.moved:
            moved = ("Changed since the preview", palette.warning)
            warnings += _stated([moved])
        if change.shown is not None:
            warnings += _unread(change.shown, palette, width - 4)
            warnings += _per_instance(change.shown, palette.soft)
            warnings += _stated(
                [(note, palette.warning) for note in change.shown.notes]
            )
        warnings += ranked(change.refusal, palette, width - 4)
        if isinstance(change, _ChangeTogether):
            rows = by_rank(
                warnings,
                width - 4,
                _MOST_ROWS,
                room,
                palette.soft,
                told=False,
            )
        else:
            said = [(line.text, line.ink) for line in warnings]
            rows = fitting(said, width - 4, _MOST_ROWS, room, palette.soft)
        for text, ink in rows:
            frame.write_centred(x, y, width, text, ink)
            y += 1
        return y

    # -- keys and pointer --------------------------------------------------

    def hints(self) -> Sequence[Hint | None]:
        if self._change.sending:
            return (Hint("esc", "Close"),)
        return choosing_hints(
            self.cursor,
            ready=self._ready(),
            waiting=self._arming.waiting,
            again=self._change.again,
        )

    def press_key(self, key: str) -> bool:
        """Every key stays here."""
        if key == "escape" or (key == "enter" and self.cursor == "cancel"):
            self.stage.close()
        elif self._change.sending:
            pass
        elif key == "enter":
            if self.cursor == "remove":
                self._press()
        elif key in ("up", "down", "tab", "shift+tab"):
            step = 1 if key in ("down", "tab") else -1
            self.cursor = stepped(("remove", "cancel"), self.cursor, step)
        return True

    def _press(self) -> None:
        """Send it, once read. What is shown next is chosen anew."""
        if self._ready():
            self._arming.reset()
            self._change.confirm()
            self.cursor = None

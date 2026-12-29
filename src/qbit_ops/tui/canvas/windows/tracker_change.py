"""Change a tracker: another address, a second one, a new passkey, or its
removal.

Each change is read as the command would plan it, shown, then read again
before it is written. No key and no whole address is ever drawn.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Sequence
from typing import Literal
from urllib.parse import urlsplit

from qbit_core.errors import InvalidInputError
from qbit_core.features.trackers import (
    PASSKEY_MIN_LENGTH,
    PASSKEY_PLACEHOLDER,
    AmbiguousSourceError,
    PasskeyReplacementPlan,
    TrackerAdditionPlan,
    TrackerRemovalPlan,
    TrackerReplacementPlan,
    check_passkey_pair,
    has_tracker_host,
    tracker_host_or_none,
)
from qbit_core.features.undo import is_recordable_tracker
from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.figures import counted, plural
from qbit_ops.tui.canvas.frame import Frame, clipped, spelled, width_of
from qbit_ops.tui.canvas.pages.trackers_data import Tracker, without_keys
from qbit_ops.tui.canvas.sheet import Field, Note, SheetWindow, TextField
from qbit_ops.tui.canvas.stage import MOVING, STILL, Stage, reason
from qbit_ops.tui.canvas.typed import typed_address
from qbit_ops.tui.canvas.window import (
    Arming,
    Window,
    capped,
    draw_box,
    fitting,
    highlight,
)
from qbit_ops.tui.canvas.windows.change import (
    Change,
    choosing_hints,
    stepped,
)
from qbit_ops.tui.state import FreshTrackerPlan, TrackerChange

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
        self.refusal = ""
        #: The preview is not the one asked to be sent: it changed under it.
        self.moved = False
        #: Whether what is left to do is to read again.
        self.again = False
        self.sending = False
        self._listing = 0
        self._ask_at = float("inf")

    def advance(self, change: TrackerChange | None) -> None:
        """A change forgets what was read, then a pause reads it again."""
        controller, now = self.stage.controller, self.stage.now
        if change != self.asked or self._is_left_behind():
            if self.shown is not None:
                self._forget()
            self.asked, self.shown, self.refusal = change, None, ""
            self.moved = self.again = False
            self._listing = controller.listed_client_identity
            self._ask_at = now + self._pause if change else float("inf")
        if change is None or now < self._ask_at:
            return

        def take(
            shown: FreshTrackerPlan | None, error: Exception | None
        ) -> None:
            if change == self.asked:
                self._take_plan(change, shown, error)

        asked = self.stage.run(
            lambda: controller.collect_tracker_plan(change, self._is_wanted),
            take,
        )
        self._ask_at = float("inf") if asked else now + _PAUSE

    def current(self) -> bool:
        """Whether what was read is of the instance the page shows."""
        controller = self.stage.controller
        return self.shown is not None and controller.lists_client_of(self.shown)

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
            lambda: stage.controller.apply_tracker_plan(
                shown, change, self._is_wanted
            ),
            lambda outcome, error: self._take_outcome(change, outcome, error),
        ):
            self.sending = False
            self._refuse("not changed, another request is not over")

    def _is_wanted(self) -> bool:
        return self.stage.window is self._window and not self.stage.leaving()

    def _is_left_behind(self) -> bool:
        """Whether the page was read by another client since."""
        listing = self.stage.controller.listed_client_identity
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
            self.refusal = _sentence(_said(error, change))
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
        said = unsent if error is None else _said(error, change)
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

    def _refuse(self, said: str) -> None:
        self.refusal = _sentence(said)
        self.shown, self.again = None, True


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


def _announced(stage: Stage, tracker: Tracker) -> str:
    """The torrents on `tracker`, as a floor when some were not read."""
    count = tracker.figures.torrent_count
    reading = stage.state.trackers.current
    if reading is not None and reading.partial:
        return f"{counted(count)}+ torrents"
    return plural(count, "torrent")


def _said(error: Exception, change: TrackerChange) -> str:
    """Why it failed, without any key of what was typed."""
    if isinstance(error, AmbiguousSourceError):
        # Its own message lists the addresses it could not choose from.
        command = _CHOOSING[change.kind]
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
        self.placeholder = "" if self._needed() else "not needed"
        super().draw(frame, x, y, width, here=here)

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
    ) -> None:
        super().__init__(stage, (fields,))
        self._heading, self._subtitle = heading, subtitle
        self._lit = lit
        self._change = _Change(self, self._told)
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
        """Wrapped: nothing said before a confirmation is cut."""
        return [
            (row, ink)
            for text, ink in self._said_notes()
            for row in capped(text, self.note_width, _MOST_ROWS)
        ]

    def _said_notes(self) -> Sequence[Note]:
        palette, change = self.stage.palette, self._change
        if change.sending:
            return [("Changing…", palette.soft)]
        if self._mistake():
            return [(self._mistake(), palette.warning)]
        if change.refusal:
            return [(change.refusal, palette.error)]
        if change.shown is None:
            reading = [("Reading the library…", palette.soft)]
            return reading if change.asked else []
        told = list(self._preview(change.shown))
        if change.moved:
            told.insert(0, ("Changed since the preview", palette.warning))
        return told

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
    ) -> None:
        self._kind: Literal["replace", "add"] = kind
        self._tracker = tracker
        self.verb = "Replace" if kind == "replace" else "Add"
        self._address = _AddressField(
            "Address", placeholder="https://new.example/announce/{passkey}"
        )
        self._key = _KeyField("Passkey", needed=self._takes_key)
        heading = f"Replace {tracker.name}"
        said = _announced(stage, tracker)
        subtitle = f"{said} announce to it"
        if off := tracker.announces.off:
            addresses = "1 address" if off == 1 else f"{counted(off)} addresses"
            subtitle = f"{said} list it, {addresses} off"
        if kind == "add":
            heading = "Add a Second Tracker"
            subtitle = f"Next to {tracker.name}, on {said}"
        fields = (self._address, self._key)
        super().__init__(stage, fields, heading, subtitle, lit)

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
            command = _CHOOSING[self._kind]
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
        return without_keys(spelled(host))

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
    ) -> None:
        self._tracker = tracker
        self._old = _KeyField("Old Passkey")
        self._new = _KeyField("New Passkey")
        super().__init__(
            stage,
            (self._old, self._new),
            "Change Passkey",
            f"{tracker.name}, {_announced(stage, tracker)}",
            lit,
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
    ) -> None:
        super().__init__(stage)
        self._tracker = tracker
        self._lit = lit
        self._request = TrackerChange("remove", tracker.identity)
        self._change = _Change(
            self, self._told, pause=0.0, forget=self._choose_again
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
        warnings: list[Note] = []
        if change.moved:
            warnings.append(("Changed since the preview", palette.warning))
        for note in change.shown.notes if change.shown else ():
            warnings.append((note, palette.warning))
        warnings.append((change.refusal, palette.error))
        rows = fitting(warnings, width - 4, _MOST_ROWS, room, palette.soft)
        for text, ink in rows:
            frame.write_centred(x, y, width, text, ink)
            y += 1
        return y

    # -- keys and pointer --------------------------------------------------

    def hints(self) -> Sequence[Hint | None]:
        if self._change.sending:
            return (Hint("esc", "Close"),)
        return choosing_hints(
            self.cursor, ready=self._ready(), waiting=self._arming.waiting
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

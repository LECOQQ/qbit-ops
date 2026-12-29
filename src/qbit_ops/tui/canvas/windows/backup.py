"""Back up an instance into a file, and restore one from it."""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping, Sequence
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any

from qbit_core.features.trackers import sanitize_tracker_text
from qbit_ops.tui.canvas.colours import Colour
from qbit_ops.tui.canvas.figures import counted
from qbit_ops.tui.canvas.frame import (
    Frame,
    clipped,
    tail_of,
    width_of,
    wrapped,
    wrapped_within,
)
from qbit_ops.tui.canvas.sheet import Field, Note, SheetWindow, TextField
from qbit_ops.tui.canvas.stage import MOVING, Stage, reason
from qbit_ops.tui.canvas.window import Value
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import (
    BackupRestoreResult,
    RestorePreview,
    TuiController,
)

_KEYS_WARNING = "It holds your tracker keys: keep it like a password."
#: Cells a notice keeps for a path.
_NOTICE_PATH = 44
#: Seconds a preview is on screen before "Restore" sends it: longer than a
#: terminal waits before it repeats a held key.
_ARMED_AFTER = 1.0
#: The most one step of the clock counts towards them: a stall is no time
#: spent reading.
_LONGEST_READ_STEP = 0.1


class _Fact(Field):
    """A line that only says something: the cursor never lands on it."""

    def __init__(self, label: str) -> None:
        super().__init__(label)
        self.text = ""
        self.ink: Colour | None = None

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        Value(self.label, self.text, self.ink).draw(frame, x, y, width)


class _WarnedSheet(SheetWindow):
    """A sheet whose warnings stand off its buttons: its fullest one still
    fits the smallest terminal."""

    def _draw_notes(self, frame: Frame, x: int, y: int) -> int:
        end = super()._draw_notes(frame, x, y)
        if end == y:
            return end
        self._silent = self.note_lines - (end + 1 - y)
        return end + 1

    def place(self, frame: Frame, width: int, height: int) -> tuple[int, int]:
        x, top = super().place(frame, width, height)
        # A sheet grown downward still ends on screen.
        return x, min(top, frame.height - 3 - height)


class BackUpWindow(_WarnedSheet):
    """What a backup of one instance holds, and where to write it."""

    width = 66
    note_width = 66 - 10
    note_lines = 2

    def __init__(
        self, stage: Stage, controller: TuiController, name: str
    ) -> None:
        self._listed = _Fact("Categories, Tags, Trackers")
        self._rules = _Fact("RSS Rules")
        self._to = TextField("To", placeholder="a file")
        self._to.value = f"~/qbit-ops-{name}-{date.today().isoformat()}.json"
        super().__init__(stage, ((self._listed, self._rules), (self._to,)))
        self.fields = [self._to]
        self.field = self._to
        self.heading = f"Back Up {visible(name)}"
        self._controller, self._name = controller, name
        total = controller.state.total_torrents
        #: The client of the listing these counts come from: the one read.
        self._shown_by = controller.listed_client_identity
        self._listed.text = "–" if total is None else _torrents(total)
        self._rules.text = "…"
        self._counting = False
        self._sending = False
        #: A refusal, and the path it was said of.
        self._refused: tuple[str, str] | None = None
        try:
            self._here = os.getcwd()
        except OSError:
            self._here = ""

    def advance(self) -> None:
        if not self._counting:
            self._counting = self.stage.read(
                partial(self._controller.read_rss_rule_count, self._wanted),
                self._take_count,
            )

    def _take_count(self, count: int | None, error: Exception | None) -> None:
        if error is not None or count is None:
            self._rules.text = "unknown"
        else:
            self._rules.text = counted(count) if count else "none"

    def _wanted(self) -> bool:
        return self.stage.window is self and not self.stage.leaving()

    def notes(self) -> Sequence[Note]:
        palette = self.stage.palette
        if self._sending:
            return [("Backing up…", palette.soft)]
        if self._refused is not None and self._refused[0] == self._to.value:
            return [(self._refused[1], palette.error)]
        told = [(_KEYS_WARNING, palette.warning)]
        typed = self._to.value.strip()
        if typed and self._full(typed) != typed:
            here = tail_of(visible(self._here), self.note_width - 3)
            told.append((f"In {here}", palette.soft))
        return told

    def _full(self, typed: str) -> str:
        """`typed`, with the folder it is relative to."""
        if typed.startswith("~") or os.path.isabs(typed):
            return typed
        return os.path.join(self._here, typed)

    def _press_field(self, field: Field) -> None:
        if not isinstance(field, _Fact):
            super()._press_field(field)

    @property
    def action(self) -> str:
        return "Back Up"

    @property
    def way_out(self) -> str:
        return "Cancel"

    @property
    def frozen(self) -> bool:
        return self._sending

    def ready(self) -> bool:
        return bool(self._to.value.strip())

    def confirm(self) -> None:
        typed = self._to.value.strip()
        path = Path(os.path.expanduser(typed))
        self._sending = True
        if not self.stage.run(
            partial(
                self._controller.write_backup,
                path,
                self._wanted,
                shown_by=self._shown_by,
            ),
            lambda summary, error: self._take_summary(typed, summary, error),
        ):
            self._sending = False
            said = "Not written, another request is not over."
            self._refused = (self._to.value, said)

    def _take_summary(
        self,
        typed: str,
        summary: Mapping[str, Any] | None,
        error: Exception | None,
    ) -> None:
        self._sending = False
        shows, name = self.stage.window is self, visible(self._name)
        if error is not None:
            if shows:
                self._refused = (self._to.value, reason(error))
            else:
                self.stage.warn(f"{name} not backed up: {reason(error)}")
            return
        if summary is None:
            return
        # A file name may hold a key. The notice is one line: the file's
        # name must stay on it.
        safe = sanitize_tracker_text(self._full(typed))
        where = tail_of(visible(safe), _NOTICE_PATH)
        if summary["rss_rules"] is None:
            self.stage.warn(
                f"Backed up {name} to {where} without its RSS rules: "
                "they could not be read"
            )
        else:
            held = _torrents(summary["torrents"])
            self.stage.tell(f"Backed up {name}, {held} to {where}")
        if shows:
            self.stage.close()


_ROWS = (
    "Categories Filled In",
    "Tags Added",
    "Trackers Added",
    "RSS Rules Added",
    "Already the Same",
    "Not Here, Left Out",
)


class RestoreWindow(_WarnedSheet):
    """What a backup would bring back to one instance, before it does."""

    width = 66
    note_width = 66 - 10
    note_lines = 2

    def __init__(
        self, stage: Stage, controller: TuiController, name: str
    ) -> None:
        self._from = TextField("From", placeholder="a backup file")
        self._facts = tuple(_Fact(label) for label in _ROWS)
        # Listed only when there is one.
        self._created = _Fact("Categories Created")
        self._kept = _Fact("Other Category, Kept")
        super().__init__(stage, ((self._from,), self._facts))
        self.fields = [self._from]
        self.field = self._from
        self.heading = f"Restore {visible(name)}"
        self._controller, self._name = controller, name
        #: The path the last read was asked for.
        self._asked: str | None = None
        #: A preview, and the path it was read from.
        self._shown: tuple[str, RestorePreview] | None = None
        #: A refusal, and the path it was said of.
        self._refused: tuple[str, str] | None = None
        self._changed = False
        self._sending = False
        #: The preview on screen, and the seconds it has been read there:
        #: `None` on the image that shows it first.
        self._drawn: tuple[RestorePreview, float | None] | None = None
        #: The clock at its last step.
        self._stepped_at = stage.now

    def _typed(self) -> str:
        return self._from.value.strip()

    def _preview(self) -> RestorePreview | None:
        """The preview of the file named now, if it is read."""
        if self._shown is None or self._shown[0] != self._typed():
            return None
        return self._shown[1]

    def _count_reading(self) -> None:
        step = self.stage.now - self._stepped_at
        self._stepped_at = self.stage.now
        if self._drawn is None:
            return
        preview, read = self._drawn
        if read is not None:
            self._drawn = (preview, read + min(step, _LONGEST_READ_STEP))

    def advance(self) -> None:
        self._count_reading()
        typed = self._typed()
        if self._sending or not typed or typed == self._asked:
            return
        path = Path(os.path.expanduser(typed))
        if not os.path.isfile(path):
            return
        self._asked = typed
        read = partial(
            self._controller.read_restore_preview,
            path,
            partial(self._wanted_of, typed),
        )
        # As work, not a page's read: that one is dropped, unanswered, when
        # the instance on screen reconnects.
        if not self.stage.run(read, partial(self._take_preview, typed)):
            self._asked = None

    def _take_preview(
        self,
        typed: str,
        preview: RestorePreview | None,
        error: Exception | None,
    ) -> None:
        if error is not None:
            self._shown, self._refused = None, (typed, reason(error))
        elif preview is None:
            self._asked = None
        else:
            self._shown, self._refused = (typed, preview), None
            self._changed = False

    def _wanted(self) -> bool:
        return self.stage.window is self and not self.stage.leaving()

    def _wanted_of(self, typed: str) -> bool:
        return self._wanted() and self._typed() == typed

    def hidden(self) -> None:
        self._drawn = None

    def place(self, frame: Frame, width: int, height: int) -> tuple[int, int]:
        """Asked once an image, before the sheet is drawn on it."""
        x, y = super().place(frame, width, height)
        preview = self._preview()
        # The top edge is line `y - 1`: above the screen, part is unseen.
        if preview is None or y < 1:
            self._drawn = None
        elif self._drawn is None or self._drawn[0] is not preview:
            self._drawn = (preview, None)
        elif self._drawn[1] is None:
            # Counted from the image after the first one.
            self._drawn = (preview, 0.0)
        return x, y

    def _armed(self, preview: RestorePreview) -> bool:
        if self._drawn is None or self._drawn[0] is not preview:
            return False
        read = self._drawn[1]
        return read is not None and read >= _ARMED_AFTER

    def pace(self) -> float:
        preview = self._preview()
        if preview is not None and not self._armed(preview):
            return MOVING  # until the button lights up
        return super().pace()

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        preview = self._preview()
        values: Sequence[str] = [""] * len(self._facts)
        created = kept = 0
        if preview is not None:
            plan = preview.plan
            changed = {
                change.hash
                for change in (
                    *plan.category_changes,
                    *plan.tag_changes,
                    *plan.tracker_changes,
                )
            }
            created = len(plan.categories_to_create)
            kept = len(plan.kept_categories)
            values = [
                counted(number)
                for number in (
                    len(plan.category_changes),
                    len(plan.tag_changes),
                    len(plan.tracker_changes),
                    len(plan.rule_changes),
                    plan.matched - len(changed.union(plan.kept_categories)),
                    len(plan.unmatched_hashes),
                )
            ]
        for fact, value in zip(self._facts, values, strict=True):
            fact.text = value
        self._created.text, self._kept.text = counted(created), counted(kept)
        rows = (
            *([self._created] if created else ()),
            *self._facts,
            *([self._kept] if kept else ()),
        )
        self.groups = ((self._from,), rows)
        return super().body(frame, x, y, width)

    def notes(self) -> Sequence[Note]:
        palette, typed = self.stage.palette, self._typed()
        if self._sending:
            return [("Restoring…", palette.soft)]
        refused = []
        if self._refused is not None and self._refused[0] == typed:
            refused.append((self._refused[1], palette.error))
        preview = self._preview()
        if preview is None:
            if refused:
                return refused
            if not typed:
                return []
            if self._asked == typed:
                return [("Reading…", palette.soft)]
            if not os.path.isfile(os.path.expanduser(typed)):
                return [("No file there.", palette.soft)]
            return []
        told = [(text, palette.warning) for text in self._warnings(preview)]
        if not preview.plan.has_changes:
            told.insert(0, ("Nothing to restore.", palette.soft))
        # Wrapped here: a sheet cuts a lone note at `note_lines`. The server
        # words a refusal, so that one stays bounded. By cells: the file and
        # the server can send characters of no width.
        return [
            *(
                (line, ink)
                for text, ink in refused
                for line in wrapped_within(
                    text, self.note_width, self.note_lines
                )
            ),
            *(
                (line, ink)
                for text, ink in told
                for line in wrapped(text, self.note_width)
            ),
        ]

    def _warnings(self, preview: RestorePreview) -> Iterator[str]:
        plan = preview.plan
        if self._changed:
            yield "The instance changed: check these again."
        on = sum(change.enabled for change in plan.rule_changes)
        if on == 1:
            yield "1 rule is on: it may start downloads right away."
        elif on:
            yield f"The {on} rules are on: they may start downloads right away."
        if preview.other_address == "":
            yield "This file does not say where it comes from."
        elif preview.other_address is not None:
            # One line at most: whoever made the file chose it.
            address = _both_ends(
                visible(preview.other_address), self.note_width
            )
            yield f"This file is from another address: {address}"
        differing = len(plan.differing_rules)
        if differing == 1:
            yield "1 rule differs here: it is left as it is."
        elif differing:
            yield f"{differing} rules differ here: they are left as they are."
        if plan.rules_status == "unknown":
            yield "The file holds no RSS rules: they could not be read."
        yield from preview.notes

    def _press_field(self, field: Field) -> None:
        if not isinstance(field, _Fact):
            super()._press_field(field)

    def _unread(self) -> bool:
        """Whether the file named now could not be previewed."""
        refused = self._refused
        return (
            refused is not None
            and refused[0] == self._typed()
            and self._preview() is None
        )

    @property
    def action(self) -> str:
        return "Try Again" if self._unread() else "Restore"

    @property
    def way_out(self) -> str:
        return "Stop" if self._sending else "Cancel"

    @property
    def frozen(self) -> bool:
        return self._sending

    def ready(self) -> bool:
        if self._unread():
            return True
        preview = self._preview()
        if preview is None or not preview.plan.has_changes:
            return False
        return self._armed(preview)

    def _press_action(self) -> None:
        if not self.ready():
            # A held key repeats: each press starts the delay over.
            self._drawn = None
        super()._press_action()

    def confirm(self) -> None:
        if self._unread():
            self._asked = self._refused = None
            self.advance()  # which reads it again
            return
        preview = self._preview()
        assert preview is not None
        self._sending, self._refused = True, None
        # Whatever comes back has to be read before it can be sent.
        self._drawn = None
        if not self.stage.run(
            partial(self._controller.apply_restore, preview, self._wanted),
            partial(self._take_answer, self._typed()),
        ):
            self._sending = False
            said = "Nothing restored, another request is not over."
            self._refused = (self._typed(), said)

    def _take_answer(
        self,
        typed: str,
        answer: RestorePreview | BackupRestoreResult | None,
        error: Exception | None,
    ) -> None:
        self._sending = False
        shows, name = self.stage.window is self, visible(self._name)
        if error is not None:
            if shows:
                self._refused = (typed, reason(error))
            else:
                self.stage.warn(f"{name} not restored: {reason(error)}")
        elif isinstance(answer, RestorePreview):
            self._shown, self._changed = (typed, answer), True
        elif answer is not None:  # `None`: left before anything was sent
            self._tell_result(name, answer)
            if shows:
                self.stage.close()

    def _tell_result(self, name: str, result: BackupRestoreResult) -> None:
        done = []
        if result.torrents_restored:
            done.append(_torrents(result.torrents_restored))
        if result.rules_restored:
            rules = result.rules_restored
            done.append(f"{counted(rules)} RSS rule{'' if rules == 1 else 's'}")
        changed = f"{' and '.join(done) or 'nothing'} changed"
        # What a restore cut short leaves behind, categories included.
        left = changed
        if result.categories_created:
            number = len(result.categories_created)
            noun = "category" if number == 1 else "categories"
            left = f"{counted(number)} {noun} created"
            if done:
                left = f"{left}, {changed}"
        if result.failures:
            first = visible(sanitize_tracker_text(result.failures[0].message))
            self.stage.warn(
                f"{name}: {counted(len(result.failures))} failed, {left}. "
                f"{first}"
            )
        elif result.stopped:
            self.stage.warn(f"Restore of {name} stopped: {left}")
        else:
            self.stage.tell(f"Restored {name}: {changed}")


def _both_ends(text: str, width: int) -> str:
    """`text` within `width` cells, cut in its middle: a padded name still
    shows where it leads."""
    if width_of(text) <= width:
        return text
    head = clipped(text, width // 2)
    return head + tail_of(text, width - width_of(head) + 1)[1:]


def _torrents(number: int) -> str:
    return f"{counted(number)} torrent{'' if number == 1 else 's'}"

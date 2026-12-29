"""Back up an instance into a file."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any

from qbit_ops.tui.canvas.colours import Colour
from qbit_ops.tui.canvas.figures import counted
from qbit_ops.tui.canvas.frame import Frame, tail_of
from qbit_ops.tui.canvas.sheet import Field, Note, SheetWindow, TextField
from qbit_ops.tui.canvas.stage import Stage, reason
from qbit_ops.tui.canvas.window import Value
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import TuiController

_KEYS_WARNING = "It holds your tracker keys: keep it like a password."
#: Cells a notice keeps for a path.
_NOTICE_PATH = 44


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


class BackUpWindow(SheetWindow):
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
            partial(self._controller.write_backup, path, self._wanted),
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
        # The notice is one line: the file's name must stay on it.
        where = tail_of(visible(self._full(typed)), _NOTICE_PATH)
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


def _torrents(number: int) -> str:
    return f"{counted(number)} torrent{'' if number == 1 else 's'}"

"""The few settings of the TUI, saved then applied on "Done"."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import NamedTuple

from qbit_ops.history_store import KEEP_HISTORY_DAYS, chosen_keep_history
from qbit_ops.tui.canvas.sheet import (
    ChoiceField,
    Note,
    SheetWindow,
    SwitchField,
)
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui_preferences import (
    TuiPreferences,
    misread_history_choices,
    save_tui_preferences,
)

_INTERVALS = (1.0, 2.0, 5.0, 10.0)
_KEEP = {
    "off": "Off",
    "3months": "3 Months",
    "1year": "1 Year",
    "3years": "3 Years",
}
#: A setting written but not understood: shown until another is chosen,
#: and never written.
_UNREAD = "unread"


class _Values(NamedTuple):
    refresh: int
    keep: int
    peers: bool


class SettingsWindow(SheetWindow):
    heading = "Settings"
    note_lines = 1
    width = 58
    note_width = 48

    def __init__(self, stage: Stage) -> None:
        # A refresh asked on the command line is offered among the others.
        self._seconds = sorted({*_INTERVALS, stage.interval})
        self._refresh = ChoiceField(
            "Refresh Every", [f"{each:g} s" for each in self._seconds]
        )
        self._refresh.chosen = self._seconds.index(stage.interval)
        self._keeps, keep = dict(_KEEP), chosen_keep_history()
        if "keep_history" in misread_history_choices():
            # Nothing is dropped by age until a choice is made.
            keep, self._keeps[_UNREAD] = _UNREAD, "No Age Limit"
        self._keep = ChoiceField("Keep History", tuple(self._keeps.values()))
        self._keep.chosen = list(self._keeps).index(keep)
        self._peers = SwitchField("Peers by Country", on=stage.peers_by_country)
        super().__init__(stage, [(self._refresh, self._keep, self._peers)])
        self._before = self._values()
        self._failed = False

    @property
    def action(self) -> str:
        return "Done"

    def ready(self) -> bool:
        return True

    def notes(self) -> Sequence[Note]:
        warning = self.stage.palette.warning
        if self._failed:
            return (("Not changed: the settings cannot be written.", warning),)
        days = [KEEP_HISTORY_DAYS.get(keep, math.inf) for keep in self._keeps]
        chosen, before = days[self._keep.chosen], days[self._before.keep]
        # From "Off", what an earlier choice recorded may still be there.
        if 0 < chosen < (before or max(days)):
            return (("History older than that will be forgotten.", warning),)
        return ()

    def confirm(self) -> None:
        values, before, stage = self._values(), self._before, self.stage
        if values == before:
            stage.close()
            return
        seconds = self._seconds[values.refresh]
        keep = list(self._keeps)[values.keep]
        # Only what changed is written. A fraction of a second comes from
        # the command line, and is not kept.
        kept = values.refresh != before.refresh and seconds.is_integer()
        changed = TuiPreferences(
            refresh_seconds=int(seconds) if kept else 0,
            keep_history=keep if values.keep != before.keep else "",
            peers_by_country=(
                values.peers if values.peers != before.peers else None
            ),
        )
        self._failed = not save_tui_preferences(changed)
        if self._failed:
            return
        if values.refresh != before.refresh:
            stage.interval = seconds
            stage.retime(seconds)
        if values.keep != before.keep:
            stage.choose_history(keep != "off")
        stage.peers_by_country = values.peers
        if not values.peers:
            stage.forget_peers()
        stage.close()

    def _values(self) -> _Values:
        return _Values(self._refresh.chosen, self._keep.chosen, self._peers.on)

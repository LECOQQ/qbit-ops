"""The few settings of the TUI, saved then applied on "Done"."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from typing import NamedTuple

from qbit_ops.history_store import KEEP_HISTORY_DAYS, chosen_keep_history
from qbit_ops.tui.canvas.chrome import BOTH_TABS, Hint
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.palettes import PALETTES
from qbit_ops.tui.canvas.sheet import (
    ChoiceField,
    Field,
    Note,
    SheetWindow,
    SwitchField,
)
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.windows.instances import InstancesWindow
from qbit_ops.tui.canvas.windows.theme import THEME_NAMES
from qbit_ops.tui_preferences import (
    TuiPreferences,
    load_tui_preferences,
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
    theme: int
    motion: bool
    opens: int
    refresh: int
    keep: int
    peers: bool


class _ThemeField(ChoiceField):
    """Each theme is tried on the whole screen as soon as it is chosen."""

    def __init__(self, stage: Stage) -> None:
        super().__init__("Theme", THEME_NAMES)
        self.chosen = THEME_NAMES.index(stage.palette.name)
        self._stage = stage

    def press_key(self, key: str) -> None:
        super().press_key(key)
        self._stage.palette = PALETTES[self.value]


class _EntryField(Field):
    """A way on to another window, and the key that takes it."""

    hint = Hint("enter", "Open")

    def __init__(
        self, label: str, key: str, action: Callable[[], None]
    ) -> None:
        super().__init__(label)
        self.key = key
        self.action = action

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        palette = frame.palette
        frame.write(x, y, self.label, palette.text, bold=here)
        ink = palette.text if here else palette.faint
        frame.write(x + width - len(self.key), y, self.key, ink)

    def press_key(self, key: str) -> None:
        """It holds no value: nothing changes it."""

    def click(self) -> None:
        self.action()


class SettingsWindow(SheetWindow):
    heading = "Settings"
    note_lines = 1
    width = 58
    note_width = 48
    cancel_button = False

    def __init__(self, stage: Stage) -> None:
        self._palette = stage.palette
        self._theme = _ThemeField(stage)
        self._motion = SwitchField("Motion", on=not stage.calm)
        self._opens = ChoiceField("Open On", stage.openable)
        kept = load_tui_preferences().open_on
        titles = [title.lower() for title in stage.openable]
        self._opens.chosen = titles.index(kept) if kept in titles else 0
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
        self._instances = _EntryField("Instances…", "o", self._open_instances)
        super().__init__(
            stage,
            [
                (self._theme, self._motion, self._opens),
                (self._refresh, self._keep, self._peers),
                (self._instances,),
            ],
        )
        self._before = self._values()
        self._failed = False

    @property
    def action(self) -> str:
        return "Done"

    def ready(self) -> bool:
        return True

    def hints(self) -> Sequence[Hint | None]:
        # `tab` walks the fields as the arrows do: said where both act.
        shown = list(super().hints())
        for at, hint in enumerate(shown):
            if hint and hint.key == "↑↓":
                shown.insert(at + 1, Hint(BOTH_TABS, "Field"))
                break
        if self.field is self._instances:
            # `enter` takes the entry here, not the button.
            done = Hint("enter", self.action)
            shown = [hint for hint in shown if hint != done]
        return shown

    def press_key(self, key: str) -> bool:
        entry = self._instances
        if key == entry.key or (key == "enter" and self.field is entry):
            entry.action()
            return True
        return super().press_key(key)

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
        if self._apply():
            self.stage.close()

    def _open_instances(self) -> None:
        # What was chosen holds, as when leaving by "Done".
        if self._apply():
            self.stage.show(InstancesWindow(self.stage))
            self.stage.look()

    def _apply(self) -> bool:
        """Save then apply what changed. False if nothing could be."""
        values, before, stage = self._values(), self._before, self.stage
        if values == before:
            return True
        seconds = self._seconds[values.refresh]
        keep = list(self._keeps)[values.keep]
        # Only what changed is written. A fraction of a second comes from
        # the command line, and is not kept.
        kept = values.refresh != before.refresh and seconds.is_integer()
        changed = TuiPreferences(
            theme=self._theme.value if values.theme != before.theme else "",
            motion=values.motion if values.motion != before.motion else None,
            open_on=(
                self._opens.value.lower()
                if values.opens != before.opens
                else ""
            ),
            refresh_seconds=int(seconds) if kept else 0,
            keep_history=keep if values.keep != before.keep else "",
            peers_by_country=(
                values.peers if values.peers != before.peers else None
            ),
        )
        self._failed = not save_tui_preferences(changed)
        if self._failed:
            return False
        if values.refresh != before.refresh:
            stage.interval = seconds
            stage.retime(seconds)
        if values.keep != before.keep:
            stage.choose_history(keep != "off")
        stage.calm = not values.motion
        stage.peers_by_country = values.peers
        if not values.peers:
            stage.forget_peers()
        return True

    def cancel(self) -> None:
        self.stage.palette = self._palette
        super().cancel()

    def _values(self) -> _Values:
        return _Values(
            self._theme.chosen,
            self._motion.on,
            self._opens.chosen,
            self._refresh.chosen,
            self._keep.chosen,
            self._peers.on,
        )

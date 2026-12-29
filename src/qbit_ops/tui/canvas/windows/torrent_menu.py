"""What `a` opens: the actions on the torrents aimed at, and the question
before a simple one."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from textwrap import wrap

from qbit_core.shared.parsers import format_bytes
from qbit_core.shared.torrent_states import (
    TorrentSnapshot,
    is_errored_state,
    is_stopped_state,
)
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.colours import Colour
from qbit_ops.tui.canvas.figures import counted
from qbit_ops.tui.canvas.frame import Frame, clipped
from qbit_ops.tui.canvas.menu import Entry, Menu
from qbit_ops.tui.canvas.stage import MOVING, Stage
from qbit_ops.tui.canvas.window import Window
from qbit_ops.tui.canvas.windows.change import Change, done
from qbit_ops.tui.formatting import visible
from qbit_ops.tui.state import ActionOutcome, TorrentRequest, TuiBulkAction

#: Why a torrent is left out of a plan, after "n are".
_LEFT_OUT = {
    "already_stopped": "already stopped",
    "already_running": "already running",
    "not_found": "gone from the library",
}


@dataclass(frozen=True)
class Target:
    """The torrents an action is asked of, as they were when asked."""

    torrents: tuple[TorrentSnapshot, ...]
    #: Of them, those the filters of the page hide.
    hidden: int = 0

    @property
    def hashes(self) -> tuple[str, ...]:
        return tuple(torrent.hash for torrent in self.torrents)

    @property
    def named(self) -> str:
        if len(self.torrents) == 1:
            return clipped(visible(self.torrents[0].name), 40)
        return f"{counted(len(self.torrents))} torrents"


def copy_hashes(stage: Stage, target: Target) -> None:
    hashes = target.hashes
    one = len(hashes) == 1
    many = f"{counted(len(hashes))} hashes"
    if stage.copy("\n".join(hashes)):
        name = clipped(visible(target.torrents[0].name), 60)
        said = f"the hash of {name}" if one else f"{many}, one per line"
        stage.tell(f"Copied {said}")
    else:
        said = hashes[0] if one else f"{many} sent to the terminal"
        stage.warn(f"Copy unconfirmed: {said}")


class TorrentMenu(Menu):
    width = 32


def torrent_menu(
    stage: Stage,
    target: Target,
    *,
    at: Callable[[], tuple[int, int]],
    lit: Callable[[], int | None] = lambda: None,
) -> Menu:
    """The actions on `target`. An entry that would change nothing is dim."""
    states = [torrent.state for torrent in target.torrents]
    running = not all(map(is_stopped_state, states))
    resumable = any(
        is_stopped_state(state) or is_errored_state(state) for state in states
    )

    def asks(action: TuiBulkAction) -> Callable[[], None]:
        return lambda: stage.show(ConfirmWindow(stage, target, action))

    many = len(target.torrents) > 1
    copies = f"Copy {counted(len(states))} Hashes" if many else "Copy Hash"
    groups = [
        [
            Entry("p", "Pause", asks("pause"), off=" " * (not running)),
            Entry("r", "Resume", asks("resume"), off=" " * (not resumable)),
            Entry(
                "n",
                "Reannounce",
                asks("reannounce"),
                off=" " * (not running),
            ),
        ],
        [Entry("h", copies, partial(copy_hashes, stage, target))],
    ]
    title = target.named
    if target.hidden:
        title = f"{title} ({counted(target.hidden)} not shown)"
    return TorrentMenu(stage, title, groups, at=at, lit=lit)


class ConfirmWindow(Window):
    """The question before an action that takes no value."""

    def __init__(
        self, stage: Stage, target: Target, action: TuiBulkAction
    ) -> None:
        super().__init__(stage)
        self.target = target
        self.action: TuiBulkAction = action
        self.verb = action.capitalize()
        request = TorrentRequest(action, target.hashes)
        self.change = Change(self, lambda: (request,), self._success)

    def _success(self, outcome: ActionOutcome) -> str:
        (plan,) = outcome.sent
        return done(plan)

    def advance(self) -> None:
        self.change.advance()

    def pace(self) -> float:
        if self.change.reading or self.change.sending:
            return MOVING
        return super().pace()

    def lines(self) -> Sequence[tuple[str, Colour]]:
        """What would change, what would not, and what stands in the way."""
        palette, change = self.stage.palette, self.change
        said: list[tuple[str, Colour]] = []
        shown = change.shown
        if shown is not None:
            (plan,) = shown.plans
            if plan.changes:
                changed = {one.hash for one in plan.changes}
                size = sum(
                    t.size for t in self.target.torrents if t.hash in changed
                )
                said.append(
                    (
                        f"{self.verb} {counted(len(plan.changes))} of "
                        f"{counted(len(self.target.torrents))}, "
                        f"{format_bytes(size)}.",
                        palette.text,
                    )
                )
            else:
                said.append((f"Nothing to {self.action}.", palette.text))
            reasons: dict[str, int] = {}
            for skip in plan.skipped:
                reasons[skip.reason] = reasons.get(skip.reason, 0) + 1
            for reason, count in reasons.items():
                why = _LEFT_OUT.get(reason, reason.replace("_", " "))
                said.append((f"{counted(count)} {why}.", palette.soft))
        elif change.reading:
            said.append(("Reading the library…", palette.soft))
        if self.target.hidden:
            hidden = f"{counted(self.target.hidden)} of them not shown here."
            said.append((hidden, palette.warning))
        if change.sending:
            said.append(("Sending…", palette.soft))
        for trouble in (change.unread, change.failure):
            if trouble:
                said.append((trouble, palette.error))
        return said

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        question = f"{self.verb} {self.target.named}?"
        y = self.title(frame, x, y, width, clipped(question, width - 6))
        y += 1
        for text, ink in self.lines():
            for line in wrap(text, width - 10, max_lines=4, placeholder="…"):
                frame.write(x + 5, y, line, ink)
                y += 1
        y += 1
        cancel = "Close" if self.change.sending else "Cancel"
        return self.buttons(
            frame,
            x + 2,
            y,
            width - 4,
            (self.verb, self.change.confirm),
            (cancel, self.stage.close),
            ready=self.change.ready,
        )

    def hints(self) -> Sequence[Hint | None]:
        if self.change.sending:
            return (Hint("esc", "Close"),)
        confirm = [Hint("enter", self.verb)] if self.change.ready else []
        return (*confirm, Hint("esc", "Cancel"))

    def press_key(self, key: str) -> bool:
        """Every key stays here: nothing typed may quit."""
        if key == "escape":
            self.stage.close()
        elif key == "enter":
            self.change.confirm()
        return True

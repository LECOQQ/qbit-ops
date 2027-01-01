"""What `a` opens: the actions on the torrents aimed at, and the question
before a simple one."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from functools import partial

from qbit_core.shared.parsers import format_bytes
from qbit_core.shared.torrent_states import (
    classify_torrent_state,
    is_stopped_state,
)
from qbit_ops.tui.canvas import narrow
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.figures import counted
from qbit_ops.tui.canvas.frame import Frame, clipped, torrent_name
from qbit_ops.tui.canvas.menu import Entry, Menu
from qbit_ops.tui.canvas.stage import MOVING, Stage
from qbit_ops.tui.canvas.window import Window
from qbit_ops.tui.canvas.windows.change import (
    UNREAD_PAST,
    Rank,
    Ranked,
    Target,
    by_rank,
    change_of,
    done,
    left_out,
    note_rows,
    ranked,
    shares,
    troubles,
)
from qbit_ops.tui.canvas.windows.delete import DeleteWindow
from qbit_ops.tui.canvas.windows.labels import CategoryWindow, TagsWindow
from qbit_ops.tui.canvas.windows.limits import LimitsWindow
from qbit_ops.tui.mutations import ActionOutcome, TorrentRequest, TuiBulkAction


def copy_hashes(stage: Stage, target: Target) -> None:
    hashes = target.hashes
    one = len(hashes) == 1
    many = f"{counted(len(hashes))} hashes"
    if stage.copy("\n".join(hashes)):
        name = clipped(torrent_name(target.torrents[0].name), 60)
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
) -> Menu:
    """The actions on `target`. An entry that would change nothing is dim."""
    states = [torrent.state for torrent in target.torrents]
    running = not all(map(is_stopped_state, states))
    resumable = any(
        is_stopped_state(state) or classify_torrent_state(state) == "errored"
        for state in states
    )

    def asks(action: TuiBulkAction) -> Callable[[], None]:
        return lambda: stage.show(ConfirmWindow(stage, target, action))

    def opens(
        window: type[CategoryWindow | TagsWindow | LimitsWindow | DeleteWindow],
    ):
        return lambda: stage.show(window(stage, target))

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
        [
            Entry("c", "Category…", opens(CategoryWindow)),
            Entry("t", "Tags…", opens(TagsWindow)),
            Entry("l", "Speed Limits…", opens(LimitsWindow)),
        ],
        [Entry("h", copies, partial(copy_hashes, stage, target))],
        [Entry("d", "Delete…", opens(DeleteWindow), danger=True)],
    ]
    title = target.named
    if target.hidden:
        # The name gives way: the count stays whole.
        hidden = f" ({counted(target.hidden)} not shown)"
        title = clipped(title, TorrentMenu.width - 6 - len(hidden)) + hidden
    return TorrentMenu(stage, title, groups, at=at, lit=target.on_screen)


class ConfirmWindow(Window):
    """The question before an action that takes no value."""

    def __init__(
        self, stage: Stage, target: Target, action: TuiBulkAction
    ) -> None:
        super().__init__(stage)
        self.target = target
        self.action: TuiBulkAction = action
        self.verb = action.capitalize()
        self._request = TorrentRequest(action, target.hashes)
        self.change = change_of(self, target, self._requests, self._success)

    @property
    def _button(self) -> str:
        return "Try Again" if self.change.again else self.verb

    def _requests(self) -> Sequence[TorrentRequest]:
        return (self._request,)

    def _success(self, outcome: ActionOutcome) -> str:
        (plan,) = outcome.sent
        return done(plan)

    def lit(self) -> Collection[int]:
        return self.target.on_screen()

    def advance(self) -> None:
        self.change.advance()

    def pace(self) -> float:
        if self.change.reading or self.change.sending:
            return MOVING
        return super().pace()

    def lines(self) -> Sequence[Ranked]:
        """What stands in the way and what came of a send, then what would
        change and what would not, each after its rank."""
        palette, change = self.stage.palette, self.change
        said = troubles(change, palette, self.width - 10, UNREAD_PAST)
        shown = change.shown
        for start, torrents, plans, lost in shares(self.target, shown):
            if lost:
                width = self.width - 10
                said.extend(ranked([lost], palette, width, UNREAD_PAST))
            for plan in plans:
                if plan.changes:
                    changed = {one.hash for one in plan.changes}
                    size = sum(t.size for t in torrents if t.hash in changed)
                    will = (
                        f"{start}{self.verb} {counted(len(plan.changes))} of "
                        f"{counted(len(torrents))}, {format_bytes(size)}."
                    )
                    count = len(plan.changes)
                    said.append(
                        Ranked(Rank.RECEIVES, will, palette.text, start, count)
                    )
                else:
                    nothing = f"{start}Nothing to {self.action}."
                    said.append(
                        Ranked(Rank.NOTHING, nothing, palette.text, start)
                    )
                said.extend(
                    Ranked(Rank.NOTHING, f"{start}{line}", palette.soft, start)
                    for line in left_out(plan)
                )
        if shown is None and change.reading:
            reading = "Reading the library…"
            said.append(Ranked(Rank.STANDS, reading, palette.soft))
        if self.target.hidden:
            hidden = f"{counted(self.target.hidden)} of them not shown here."
            said.append(Ranked(Rank.STANDS, hidden, palette.warning))
        if change.sending:
            said.append(Ranked(Rank.STANDS, "Sending…", palette.soft))
        return said

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        self.change.drawn()
        question = f"{self.verb} {self.target.named}?"
        top = y
        y = self.title(frame, x, y, width, clipped(question, width - 6))
        y += 1
        notes = self.lines()
        # The title and a blank line above, another one below.
        room = frame.height - narrow.KEPT_LINES - (y - top) - 1
        if not narrow.short(frame.height):
            # The buttons take three more, up to where the window is whole.
            room = top + frame.height - 8 - y
        lines = by_rank(
            notes,
            width - 10,
            note_rows(notes, 4),
            room,
            frame.palette.soft,
            told=bool(self.change.report),
        )
        for line, ink in lines:
            frame.write(x + 5, y, line, ink)
            y += 1
        y += 1
        cancel = "Close" if self.change.sending else "Cancel"
        return self.buttons(
            frame,
            x + 2,
            y,
            width - 4,
            (self._button, self.change.confirm),
            (cancel, self.stage.close),
            ready=self.change.ready,
        )

    def hints(self) -> Sequence[Hint | None]:
        if self.change.sending:
            return (Hint("esc", "Close"),)
        ready, confirm = self.change.ready, []
        if ready or self.change.waiting:
            confirm = [Hint("enter", self._button, off=not ready)]
        return (*confirm, Hint("esc", "Cancel"))

    def press_key(self, key: str) -> bool:
        """Every key stays here: nothing typed may quit."""
        if key == "escape":
            self.stage.close()
        elif key == "enter":
            self.change.confirm()
        return True

"""A change to torrents, from a window: its preview, and its sending."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from qbit_core.features.torrents import (
    BulkTorrentActionPlan,
    BulkTorrentChange,
)
from qbit_ops.tui.canvas.figures import counted
from qbit_ops.tui.canvas.frame import clipped
from qbit_ops.tui.canvas.stage import reason
from qbit_ops.tui.canvas.window import Window
from qbit_ops.tui.formatting import visible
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
UNCONFIRMED = (
    "Not confirmed: qBittorrent did not answer. It was not sent again."
)


def named(changes: Sequence[BulkTorrentChange]) -> str:
    """One torrent by its name, more by their number."""
    if len(changes) == 1:
        return clipped(visible(changes[0].name), 40)
    return f"{counted(len(changes))} torrents"


def done(plan: BulkTorrentActionPlan) -> str:
    return f"{_DONE[plan.action]} {named(plan.changes)}"


class Change:
    """The preview of what a window asks, read again for each new request,
    and its sending. `confirm` sends only what a second read still says.

    Nothing is sent once the window is left or the connection replaced.
    """

    def __init__(
        self,
        window: Window,
        requests: Callable[[], Sequence[TorrentRequest]],
        said: Callable[[ActionOutcome], str],
    ) -> None:
        self._window = window
        self._stage = window.stage
        self._requests = requests
        self._said = said
        self._generation = self._stage.controller.connection_generation
        #: The preview of `_asked`, once read.
        self._shown: FreshActionPlans | None = None
        self._asked: tuple[TorrentRequest, ...] | None = None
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

    @property
    def shown(self) -> FreshActionPlans | None:
        """The preview of what the window asks now."""
        if self.lost or self._asked != tuple(self._requests()):
            return None
        return self._shown

    @property
    def reading(self) -> bool:
        return self._reading

    @property
    def ready(self) -> bool:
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
        controller = self._stage.controller
        if not self._stage.run(
            lambda: controller.collect_action_plans(requests, self._wanted),
            self._take_preview,
        ):
            self._asked, self._reading = None, False

    def confirm(self) -> None:
        shown = self.shown
        if shown is None or not self.ready:
            return
        requests = tuple(self._requests())
        controller = self._stage.controller
        status = self._stage.state.status
        host = (status.host or "") if status else ""
        instance = visible(host).partition("://")[2] or visible(host)
        self.sending, self.failure = True, ""
        if not self._stage.run(
            lambda: controller.apply_action_plans(
                shown, requests, self._wanted
            ),
            lambda outcome, error: self._take_outcome(outcome, error, instance),
        ):
            self.sending = False
            self.failure = "Nothing sent: another request is not over."

    def _wanted(self) -> bool:
        stage = self._stage
        here = stage.window is self._window and not stage.leaving()
        return here and not self.lost

    def _take_preview(
        self, shown: FreshActionPlans | None, error: Exception | None
    ) -> None:
        self._reading = False
        self._shown = shown
        self.unread = "" if error is None else f"Not read: {reason(error)}"

    def _take_outcome(
        self,
        outcome: ActionOutcome | None,
        error: Exception | None,
        instance: str,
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
        elif outcome.left:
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
            if self.lost and instance:
                said = f"{said} on {instance}"
            self._tell(said)

    def _fail(self, said: str) -> None:
        self.failure = said
        if self._stage.window is not self._window:
            self._stage.warn(said)

    def _tell(self, said: str) -> None:
        stage = self._stage
        unrecorded = stage.controller.journal_failure
        if unrecorded:
            stage.warn(f"{said}. {visible(unrecorded)}")
        else:
            stage.tell(said)
        if stage.window is self._window:
            stage.close()

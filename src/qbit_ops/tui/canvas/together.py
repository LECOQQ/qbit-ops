"""All Together: every instance seen as one.

It is on screen when the row of `stage.instances()` named `TOGETHER` is
the current one. A torrent is then named by its instance and its hash;
while one instance is on screen, its name is empty and the hash is enough.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

from qbit_ops.tui.canvas.chrome import Corner, Hint, Zone
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.stage import Instance, Page, Stage
from qbit_ops.tui.state import ConnectionState, TuiController, TuiState

#: The name of the row which stands for every instance: none is named so.
TOGETHER = ""
ALL_TOGETHER = "All Together"
#: The tabs which show every instance at once.
_TOGETHER_PAGES = ("Overview", "Torrents", "Space", "History")


class Member(NamedTuple):
    """One of the instances on screen, and its own connection."""

    name: str
    controller: TuiController

    @property
    def state(self) -> TuiState:
        return self.controller.state

    @property
    def answering(self) -> bool:
        return self.state.connection is ConnectionState.CONNECTED


def key(instance: str, torrent_hash: str) -> str:
    """What a torrent is called among all those on screen. A hash holds no
    NUL, so no two of (instance, hash) share a key."""
    return f"{torrent_hash}\0{instance}" if instance else torrent_hash


def split(name: str) -> tuple[str, str]:
    """The instance and the hash a `key` holds."""
    torrent_hash, _, instance = name.partition("\0")
    return instance, torrent_hash


def shown(stage: Stage) -> bool:
    return any(
        each.current and each.name == TOGETHER for each in stage.instances()
    )


def instances(stage: Stage) -> list[Instance]:
    """The configured instances, without the row for all of them."""
    return [each for each in stage.instances() if each.name != TOGETHER]


def every(stage: Stage) -> list[Member]:
    """The instances on screen, silent ones too: all of them, or the one,
    nameless."""
    member = stage.member
    if member is None or not shown(stage):
        return [Member("", stage.controller)]
    return [Member(each.name, member(each.name)) for each in instances(stage)]


def members(stage: Stage) -> list[Member]:
    """The instances whose figures and lines are on screen: those which
    answer. When none does, those which last did: one silent for longer
    would bring back a reading older than the others."""
    found = every(stage)
    answering = [each for each in found if each.answering]
    if answering:
        if shown(stage):
            stage.heard = frozenset(each.name for each in answering)
        return answering
    return [each for each in found if each.name in stage.heard] or found


def connection(stage: Stage) -> ConnectionState:
    """How the connection of what is on screen is doing: together, one
    instance which answers is enough to go on."""
    if shown(stage) and any(each.answering for each in members(stage)):
        return ConnectionState.CONNECTED
    return stage.state.connection


def corner(stage: Stage) -> Corner:
    palette = stage.palette
    heard = all(each.answering for each in every(stage))
    ink = palette.ok if heard else palette.warning
    return Corner(ALL_TOGETHER, "●", ink)


def refused(stage: Stage) -> bool:
    """Whether a change cannot start because every instance is on screen,
    said when so."""
    if not shown(stage):
        return False
    stage.warn("Choose one instance with o first: All Together only reads.")
    return True


def front(stage: Stage, page: Page) -> Page:
    """`page`, or what stands for it while it cannot show every instance."""
    if page.title in _TOGETHER_PAGES or not shown(stage):
        return page
    return _Closed(stage, page)


class _Closed(Page):
    """A tab which shows one instance at a time, opened while all are on
    screen: it reads nothing and sends nothing."""

    def __init__(self, stage: Stage, page: Page) -> None:
        super().__init__(stage)
        self._said = f"{page.title} shows one instance at a time."

    def draw(self, frame: Frame) -> list[Zone]:
        palette, middle = frame.palette, frame.height // 2
        frame.write_centred(0, middle - 1, frame.width, self._said)
        frame.write_centred(
            0, middle + 1, frame.width, "o chooses one.", palette.faint
        )
        return []

    def hints(self) -> Sequence[Hint | None]:
        return (
            Hint("o", "Instances"),
            None,
            Hint("?", "Help"),
            Hint("q", "Quit"),
        )

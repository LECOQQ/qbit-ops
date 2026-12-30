"""What pages and windows are given, and what they are."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar, NamedTuple

import qbittorrentapi

from qbit_core.features.hardlinks import HardlinkScan
from qbit_core.features.trackers import sanitize_tracker_text
from qbit_core.qbit.client import failure_text
from qbit_ops.app_services import classify_recoverable_qbit_failure
from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.frame import Frame, bounded, spelled
from qbit_ops.tui.canvas.palettes import DEFAULT_PALETTE, PALETTES, Palette
from qbit_ops.tui.data import DEFECTS, UNEXPECTED
from qbit_ops.tui.state import TuiController, TuiState

if TYPE_CHECKING:
    from qbit_ops.tui.canvas.window import Window

#: Seconds between two images: while something moves, while only the globe
#: drifts, and while nothing does.
MOVING, DRIFTING, STILL = 1 / 20, 1 / 10, 1.0

_NOTICE_SECONDS = 5.0

#: What is said of a wait that ended without a word.
NO_ANSWER = "no answer in time"


def run_now[T](
    work: Callable[[], T], done: Callable[[T | None, Exception | None], None]
) -> bool:
    """Do the work here and now, for want of a thread."""
    try:
        result = work()
    except Exception as error:
        done(None, error)
    else:
        done(result, None)
    return True


def never_reads(work: Callable[[], object], done: Callable[..., None]) -> bool:
    """No file is looked at unless the application says how."""
    return False


def hold_nothing(
    waiting: Callable[[], bool],
) -> AbstractContextManager[object]:
    """The `hold` of a shell with no request to keep back."""
    return nullcontext()


def _in_full(error: Exception) -> str:
    """`failure_text`, a 401 said with what else it may mean."""
    said = failure_text(error)
    # A send words the refusal inside sentences of its own, keeping it as
    # their cause.
    refused: BaseException | None = error
    while refused and not isinstance(refused, qbittorrentapi.HTTP401Error):
        refused = refused.__cause__
    if refused is None:
        return said
    failure = classify_recoverable_qbit_failure(refused)
    assert failure is not None
    status = failure_text(refused).rstrip(".")
    if said.rstrip(".").endswith(status):
        return said.replace(status, failure.message.rstrip("."))
    # What a send says next, such as a removal not confirmed, stays ahead:
    # a short window cuts the end.
    return f"{said} {failure.message}"


def reason(error: Exception) -> str:
    """Why something failed, without what the server may have quoted."""
    if isinstance(error, DEFECTS):
        return UNEXPECTED
    said = spelled(sanitize_tracker_text(_in_full(error)))
    if not said and isinstance(error, TimeoutError):
        return NO_ANSWER
    return bounded(said) or UNEXPECTED


class Notice(NamedTuple):
    text: str
    since: float
    good: bool
    #: What `u` would undo of it, empty when it offers nothing.
    undo: str = ""
    #: The torrents it changed, by hash: their lines flash.
    changed: frozenset[str] = frozenset()


class Instance(NamedTuple):
    """A configured instance, as the canvas shows it."""

    name: str
    #: Its address, without scheme nor what may open an account.
    host: str
    #: What it last said, `None` when it was never asked.
    state: TuiState | None
    #: Whether it is the one on screen.
    current: bool
    #: Whether a command naming no instance reads it.
    default: bool = False


@dataclass
class Stage:
    """The state, the clock, and what a page may ask of the shell."""

    controller: TuiController
    calm: bool = False
    now: float = 0.0
    palette: Palette = field(default_factory=lambda: PALETTES[DEFAULT_PALETTE])
    window: Window | None = None
    go_to: Callable[..., None] = lambda title, key="": None
    """Open the tab `title`, on the line `key` when one is given."""
    keep_theme: Callable[[str], bool] = lambda name: True
    """`False` when the theme could not be written."""
    run: Callable[..., bool] = run_now
    """`run(work, done)` does what may take time, away from the image, then
    calls `done(result, error)`. `False`: busy with another, nothing done."""
    read: Callable[..., bool] = run_now
    """Like `run`, for what a page reads for itself: apart, so that a
    window is never kept waiting by it."""
    scan: Callable[..., bool] = never_reads
    """Like `read`, for the links of the torrents, which may take long. By
    default no file is looked at."""
    recount: Callable[..., bool] = run_now
    """Like `scan`, for the links a question reads again."""
    copy: Callable[[str], bool] = lambda text: False
    """Put text on the clipboard. `True` when that is confirmed."""
    refresh: Callable[[], None] = lambda: None
    """Read the library again, without waiting for the next time."""
    leaving: Callable[[], bool] = lambda: False
    """Whether the TUI is closing: what has not started must not."""
    interval: float = 5.0
    """Seconds between two reads of the library."""
    retime: Callable[[float], None] = lambda seconds: None
    choose_history: Callable[[bool], None] = lambda recording: None
    """Record the history from now on, or stop."""
    peers_by_country: bool = True
    """Whether the peers of the active torrents are read."""
    forget_peers: Callable[[], None] = lambda: None
    """Drop what was read of the peers, on every instance."""
    openable: tuple[str, ...] = ()
    """The titles of the pages the TUI can open on, as the tabs list them."""
    quit: Callable[[], None] = lambda: None
    hold: Callable[[Callable[[], bool]], AbstractContextManager[object]] = (
        hold_nothing
    )
    """Worker threads only: no request of any instance starts while
    `hold(waiting)` lasts. It waits a moment for those under way, while
    `waiting()` returns True."""
    instances: Callable[[], Sequence[Instance]] = tuple
    """The configured instances, empty until they are read."""
    show_instance: Callable[[str], None] = lambda name: None
    """Put the instance `name` on screen."""
    member: Callable[[str], TuiController] | None = None
    """The connection of the instance `name`, `None` without instances."""
    look: Callable[[], None] = lambda: None
    """Read the list of instances again, and what each of them says."""
    heard: frozenset[str] = frozenset()
    """All together: the instances which answered when one last did."""
    lots: dict[str, frozenset[str]] = field(default_factory=dict)
    """By the file of each journal entry one confirmation over several
    instances wrote, all of them: `u` puts them back together."""
    leave: Callable[..., None] = lambda typed: None
    """`leave(typed)`: an edit of an instance is written; what it was
    connected with sends nothing more."""
    connected: Callable[..., None] = lambda typed, saved, version: None
    """`connected(typed, saved, version)`: an instance was added or edited."""
    links: HardlinkScan | None = None
    """What was last read of the links of the torrents."""
    read_links: Callable[[], None] = lambda: None
    """Read them again."""
    forget_links: Callable[[], None] = lambda: None
    """Drop what was read, and what is being read."""
    keep_links: Callable[[HardlinkScan], None] = lambda scan: None
    """Take back what was dropped, read again by a delete which sent
    nothing."""
    _said: Notice = Notice("", 0.0, good=True)

    @property
    def state(self) -> TuiState:
        return self.controller.state

    def warn(self, text: str) -> None:
        """Say above the footer, for a moment, that something failed, or what
        is only to be noticed."""
        self._said = Notice(text, self.now, good=False)

    def tell(
        self, text: str, undo: str = "", changed: Iterable[str] = ()
    ) -> None:
        """Say above the footer, for a moment, what was done."""
        self._said = Notice(text, self.now, True, undo, frozenset(changed))

    def relay(self, said: Notice, name: str) -> None:
        """Say what the instance `name` answered to what was sent to it
        before it left the screen."""
        text = f"{spelled(name)}: {said.text}"
        self._said = Notice(text, self.now, said.good)

    def hold_notice(self) -> None:
        """Its moment has not come: nothing shows it yet."""
        if self.notice is not None:
            self._said = self._said._replace(since=self.now)

    @property
    def notice(self) -> Notice | None:
        said = self._said
        shows = said.text and self.now - said.since < _NOTICE_SECONDS
        return said if shows else None

    def show(self, window: Window) -> None:
        self.window = window

    def close(self) -> None:
        self.window = None


class Page:
    """One tab. A page draws what the state holds, and takes the keys the
    shell does not keep for itself."""

    title: ClassVar[str]
    #: What the help lists for this page: `(what it does, key)`.
    keys: ClassVar[Sequence[tuple[str, str] | None]] = ()
    #: Whether it shows the peers, which cost one call per torrent.
    shows_peers: ClassVar[bool] = False
    #: While true, every key is a character for the page.
    typing: bool = False
    #: Whether it is the tab on screen.
    shown: bool = False

    def __init__(self, stage: Stage) -> None:
        self.stage = stage

    def advance(self, dt: float) -> None:
        """Move what moves by itself."""

    def wants_freed(self) -> tuple[str, ...]:
        """The torrents whose delete the page sizes up, none for most."""
        return ()

    def wants_estimate(self) -> bool:
        """Whether the page shows what a delete of each torrent would free."""
        return False

    def open_on(self, key: str) -> None:
        """The tab opens to show the line `key`."""

    def leave(self) -> None:
        """Another tab opens."""

    def gone(self) -> None:
        """Nobody looks at it any more: another tab, another instance or
        the end of the program."""

    def carry(self, previous: Page) -> None:
        """Take over what was set on the same tab of the instance that was
        on screen: its view and search, never its selection."""

    def reset(self) -> None:
        """Back to how the tab opens: its view, its order, its selection."""

    def pace(self) -> float:
        """Seconds until this page may look different with nothing done."""
        return STILL

    def draw(self, frame: Frame) -> list[Zone]:
        raise NotImplementedError

    def hints(self) -> Sequence[Hint | None]:
        return ()

    def press_key(self, key: str) -> bool:
        """Answer a key. `False` when it means nothing here."""
        return False

    def paste(self, text: str) -> None:
        """Text arrived from the clipboard."""

    def grab(self, x: int, y: int) -> bool:
        """A button went down here. `True` starts a drag."""
        return False

    def drag(self, x: int, y: int) -> None:
        """The pointer moved to here, the button still down."""

    def release(self, x: int, y: int) -> None:
        """The button came up."""

"""What pages and windows are given, and what they are."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar

from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.palettes import DEFAULT_PALETTE, PALETTES, Palette
from qbit_ops.tui.state import TuiController, TuiState

if TYPE_CHECKING:
    from qbit_ops.tui.canvas.window import Window

#: Seconds between two images: while something moves, while only the globe
#: drifts, and while nothing does.
MOVING, DRIFTING, STILL = 1 / 20, 1 / 10, 1.0

_NOTICE_SECONDS = 6.0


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
    _said: tuple[str, float] = ("", 0.0)

    @property
    def state(self) -> TuiState:
        return self.controller.state

    def warn(self, text: str) -> None:
        """Say above the footer, for a moment, that something failed."""
        self._said = text, self.now

    @property
    def notice(self) -> str:
        text, since = self._said
        return text if self.now - since < _NOTICE_SECONDS else ""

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

    def __init__(self, stage: Stage) -> None:
        self.stage = stage

    def advance(self, dt: float) -> None:
        """Move what moves by itself."""

    def open_on(self, key: str) -> None:
        """The tab opens to show the line `key`."""

    def leave(self) -> None:
        """Another tab opens."""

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

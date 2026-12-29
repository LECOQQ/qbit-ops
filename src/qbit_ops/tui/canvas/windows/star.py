"""The invitations to star the project and to report a bug. Neither ever
opens by itself."""

from __future__ import annotations

import os
import sys
import webbrowser
from collections.abc import Callable, Mapping, Sequence

from qbit_ops.tui.canvas.chrome import Hint, Zone
from qbit_ops.tui.canvas.frame import Frame
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.strokes import draw_star
from qbit_ops.tui.canvas.window import Window

REPOSITORY = "github.com/LECOQQ/qbit-ops"
ISSUES = f"{REPOSITORY}/issues"
OPENED = "Opened GitHub. Thank you!"
_OPENED_SECONDS = 5.0
_STAR_WIDTH = 26


def has_browser(
    environ: Mapping[str, str] | None = None, platform: str = sys.platform
) -> bool:
    """Whether a browser opened here would be in front of the operator."""
    environ = os.environ if environ is None else environ
    if environ.get("SSH_CONNECTION"):
        return False
    return platform in ("darwin", "win32") or bool(
        environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY")
    )


class LinkWindow(Window):
    """A question, a sentence and a link to open or to copy."""

    width = 52
    #: The key that opens it, and closes it too.
    key: str
    heading: str
    said: str
    #: The address written in the window.
    shown: str
    #: What the browser is given.
    address: str

    def __init__(
        self,
        stage: Stage,
        *,
        local: bool | None = None,
        browse: Callable[[str], bool] = webbrowser.open,
    ) -> None:
        super().__init__(stage)
        self._local = has_browser() if local is None else local
        self._browse = browse
        self._refused = False

    def picture(self, frame: Frame, x: int, y: int, width: int) -> int:
        """Draw what stands above the question; the row the question takes."""
        return y + 1

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        palette = frame.palette
        top = self.picture(frame, x, y, width)
        self.title(frame, x, top, width, self.heading)
        frame.write_centred(x, top + 1, width, self.said, palette.soft)
        start = frame.write_centred(x, top + 3, width, self.shown)
        end = start + len(self.shown)
        frame.write(start, top + 4, "─" * len(self.shown), palette.line)
        self.zones.append(Zone(start, top + 3, end, top + 4, self._open))
        if self._refused:
            said = "No browser here: copy the address above"
            frame.write_centred(x, top + 5, width, said, palette.warning)
        return self.buttons(
            frame,
            x + (width - 37) // 2,
            top + 7,
            37,
            ("Open GitHub", self._open),
            ("Not Now", self.stage.close),
        )

    def hints(self) -> Sequence[Hint | None]:
        return (Hint("enter", "Open GitHub"), Hint("esc", "Not Now"))

    def press_key(self, key: str) -> bool:
        if key == "enter":
            self._open()
        elif key in ("escape", self.key):
            self.stage.close()
        else:
            return False
        return True

    def _open(self) -> None:
        if self._local and self._browse(self.address):
            self.stage.close()
            self.stage.tell(OPENED, seconds=_OPENED_SECONDS)
        else:
            self._refused = True


class StarWindow(LinkWindow):
    key = "*"
    heading = "Enjoying qbit-ops?"
    said = "A star on GitHub helps others find it."
    shown = REPOSITORY
    address = f"https://{REPOSITORY}"

    def picture(self, frame: Frame, x: int, y: int, width: int) -> int:
        left = x + (width - _STAR_WIDTH // 2) // 2
        return y + 2 + draw_star(frame, left, y + 1, _STAR_WIDTH, self.age)


class BugWindow(LinkWindow):
    """Nothing is sent from here: GitHub opens its empty form."""

    key = "!"
    heading = "Found a Bug?"
    said = "Tell us on GitHub what happened."
    shown = ISSUES
    address = f"https://{ISSUES}/new?template=bug.yml"

"""The invitation to star the project. It never opens by itself."""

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


class StarWindow(Window):
    width = 52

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

    def body(self, frame: Frame, x: int, y: int, width: int) -> int:
        palette = frame.palette
        left = x + (width - _STAR_WIDTH // 2) // 2
        y += 1 + draw_star(frame, left, y + 1, _STAR_WIDTH, self.age)
        self.title(frame, x, y + 1, width, "Enjoying qbit-ops?")
        said = "A star on GitHub helps others find it."
        frame.write_centred(x, y + 2, width, said, palette.soft)
        start = frame.write_centred(x, y + 4, width, REPOSITORY)
        end = start + len(REPOSITORY)
        frame.write(start, y + 5, "─" * len(REPOSITORY), palette.line)
        self.zones.append(Zone(start, y + 4, end, y + 5, self._open))
        if self._refused:
            said = "No browser here: copy the address above"
            frame.write_centred(x, y + 6, width, said, palette.warning)
        return self.buttons(
            frame,
            x + (width - 37) // 2,
            y + 8,
            37,
            ("Open GitHub", self._open),
            ("Not Now", self.stage.close),
        )

    def hints(self) -> Sequence[Hint | None]:
        return (Hint("enter", "Open GitHub"), Hint("esc", "Not Now"))

    def press_key(self, key: str) -> bool:
        if key == "enter":
            self._open()
        elif key in ("escape", "*"):
            self.stage.close()
        else:
            return False
        return True

    def _open(self) -> None:
        if self._local and self._browse(f"https://{REPOSITORY}"):
            self.stage.close()
        else:
            self._refused = True

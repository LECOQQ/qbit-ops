"""What the TUI remembers from one session to the next.

One small file of its own, in `$XDG_CONFIG_HOME/qbit-ops/`: never a
connection value, which stays in the env files. A file that is missing,
unreadable or of another shape reads as the defaults.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from qbit_core.shared.private_file import write_private_text
from qbit_ops.config import xdg_base_directory

__all__ = [
    "KEEP_HISTORY_CHOICES",
    "TuiPreferences",
    "load_tui_preferences",
    "save_tui_preferences",
    "tui_preferences_path",
]


#: The choices of "Keep History".
KEEP_HISTORY_CHOICES = ("off", "3months", "1year", "3years")
#: A limit above this is read as none chosen.
_MAX_HISTORY_MEGABYTES = 1024


@dataclass(frozen=True)
class TuiPreferences:
    """A field is empty, or `0`, until one is chosen.

    `keep_history` is one of `KEEP_HISTORY_CHOICES`, `history_max_megabytes`
    the size the history file of one instance stays under.
    """

    theme: str = ""
    keep_history: str = ""
    history_max_megabytes: int = 0


def tui_preferences_path() -> Path:
    directory = xdg_base_directory("XDG_CONFIG_HOME", ".config") / "qbit-ops"
    return directory / "tui.json"


def load_tui_preferences() -> TuiPreferences:
    found = _read_file()
    theme = found.get("theme")
    keep = found.get("keep_history")
    limit = found.get("history_max_megabytes")
    return TuiPreferences(
        theme=theme if isinstance(theme, str) else "",
        keep_history=keep if keep in KEEP_HISTORY_CHOICES else "",
        history_max_megabytes=(
            limit
            if type(limit) is int and 0 < limit <= _MAX_HISTORY_MEGABYTES
            else 0
        ),
    )


def save_tui_preferences(preferences: TuiPreferences) -> bool:
    """Keep `preferences`, beside what a later version may have written.

    `False` when the file cannot be written: a choice that is not kept is
    no reason to stop.
    """
    path = tui_preferences_path()
    # A caller that only chose a theme must not undo the history choices.
    chosen = {
        name: value
        for name, value in asdict(preferences).items()
        if name == "theme" or value
    }
    text = json.dumps({**_read_file(), **chosen}, indent=2)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_private_text(path, f"{text}\n", temp_prefix=".tui-")
    except OSError:
        return False
    return True


def _read_file() -> Mapping[str, Any]:
    try:
        found = json.loads(tui_preferences_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}

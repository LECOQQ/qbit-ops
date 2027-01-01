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
    "MAX_HISTORY_MEGABYTES",
    "TuiPreferences",
    "load_tui_preferences",
    "misread_history_choices",
    "save_tui_preferences",
    "tui_preferences_path",
]


#: The choices of "Keep History".
KEEP_HISTORY_CHOICES = ("off", "3months", "1year", "3years")
#: A limit above this is read as none chosen.
MAX_HISTORY_MEGABYTES = 1024
#: So is a refresh further apart than this.
MAX_REFRESH_SECONDS = 3600


@dataclass(frozen=True)
class TuiPreferences:
    """A field is empty, `0` or `None` until one is chosen.

    `keep_history` is one of `KEEP_HISTORY_CHOICES`, `history_max_megabytes`
    the size the history file of one instance stays under. `peers_by_country`
    off, the TUI asks no torrent for its peers. `motion` off, nothing moves on
    screen by itself. `open_on` is the title, in lower case, of the page the
    TUI opens on. `colours_told` on, the way to every colour over SSH was
    given.
    """

    theme: str = ""
    keep_history: str = ""
    history_max_megabytes: int = 0
    refresh_seconds: int = 0
    peers_by_country: bool | None = None
    motion: bool | None = None
    open_on: str = ""
    colours_told: bool | None = None


def tui_preferences_path() -> Path:
    directory = xdg_base_directory("XDG_CONFIG_HOME", ".config") / "qbit-ops"
    return directory / "tui.json"


def load_tui_preferences() -> TuiPreferences:
    found = _read_file() or {}
    theme = found.get("theme")
    keep = found.get("keep_history")
    if isinstance(keep, str):
        # Written by hand: "Off" and "3 Years" mean what they say.
        keep = "".join(keep.split()).lower()
    limit = found.get("history_max_megabytes")
    refresh = found.get("refresh_seconds")
    peers = found.get("peers_by_country")
    motion = found.get("motion")
    opens = found.get("open_on")
    told = found.get("colours_told")
    return TuiPreferences(
        theme=theme if isinstance(theme, str) else "",
        keep_history=keep if keep in KEEP_HISTORY_CHOICES else "",
        history_max_megabytes=(
            limit
            if type(limit) is int and 0 < limit <= MAX_HISTORY_MEGABYTES
            else 0
        ),
        refresh_seconds=(
            refresh
            if type(refresh) is int and 0 < refresh <= MAX_REFRESH_SECONDS
            else 0
        ),
        peers_by_country=peers if isinstance(peers, bool) else None,
        motion=motion if isinstance(motion, bool) else None,
        open_on=opens.strip().lower() if isinstance(opens, str) else "",
        colours_told=told if isinstance(told, bool) else None,
    )


def misread_history_choices() -> tuple[str, ...]:
    """The history settings that are written but not understood, by name;
    both when the file itself cannot be read.
    """
    names = ("keep_history", "history_max_megabytes")
    found = _read_file()
    if found is None:
        return names
    understood = load_tui_preferences()
    return tuple(
        name
        for name in names
        if found.get(name) is not None and not getattr(understood, name)
    )


def save_tui_preferences(preferences: TuiPreferences) -> bool:
    """Keep `preferences`, beside what a later version may have written.

    `False` when the file cannot be written, or cannot be read and so
    would lose what it holds: a choice not kept is no reason to stop.
    """
    found = _read_file()
    if found is None:
        return False
    path = tui_preferences_path()
    # A caller writes what it chose, and must not undo the other choices.
    chosen = {
        name: value
        for name, value in asdict(preferences).items()
        if value or value is False
    }
    text = json.dumps({**found, **chosen}, indent=2)
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_private_text(path, f"{text}\n", temp_prefix=".tui-")
    except OSError:
        return False
    return True


def _read_file() -> Mapping[str, Any] | None:
    """What the file holds, `None` when it cannot be read as an object."""
    try:
        # An editor may open the file it saves on a byte order mark.
        text = tui_preferences_path().read_text(encoding="utf-8-sig")
        found = json.loads(text) if text.strip() else {}
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except (OSError, RecursionError, ValueError):
        return None
    return found if isinstance(found, dict) else None

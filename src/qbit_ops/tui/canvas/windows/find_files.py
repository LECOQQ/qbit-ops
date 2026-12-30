"""Find the Files: where the folder of qBittorrent is on this computer."""

from __future__ import annotations

import os
from functools import partial

from qbit_core.errors import InvalidInputError
from qbit_core.features.hardlinks import (
    holds_known_torrent,
    qbittorrent_folder,
)
from qbit_core.instances import DEFAULT_INSTANCE_NAME, instance_variables
from qbit_ops.config import (
    ConfigError,
    UnknownInstanceError,
    load_path_map,
    save_path_pair,
)
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.frame import Frame, spelled, tail_of, width_of
from qbit_ops.tui.canvas.sheet import Note, SheetWindow, TextField
from qbit_ops.tui.canvas.stage import Stage

_KEPT = "qBittorrent keeps them in "
_NOTHING_SAVED = "Nothing was saved."
_UNREAD = (
    "Saved, but not read back. A QBIT_HOST set by your shell can hide "
    "your settings file."
)


def _read_back(name: str | None, there: str, here: str) -> bool:
    """Whether the pair just written is the one now read: an exported host
    can leave aside the file that holds it."""
    try:
        pairs = load_path_map(name).pairs
    except ConfigError:
        return False
    return (there.strip(), here) in pairs


def _refusal(name: str | None, error: Exception) -> str:
    """Why nothing was written, without the paths an error names."""
    variable = instance_variables(name or DEFAULT_INSTANCE_NAME, {}).path_map
    if isinstance(error, UnknownInstanceError):
        said = "This instance is no longer in your settings."
    elif isinstance(error, InvalidInputError):
        said = "The path setting in your file is badly written."
    elif not isinstance(error, ConfigError):
        said = "Unexpected error."
    elif variable in os.environ:
        said = f"Your shell sets {variable}: change it there."
    else:
        said = "Your settings file cannot be changed."
    return f"{said} {_NOTHING_SAVED}"


class FindFilesWindow(SheetWindow):
    """Asks for the folder, and saves it once a torrent is found there."""

    width = 66
    note_width = 56
    note_lines = 4
    heading = "Find the Files"

    def __init__(self, stage: Stage, instance: str) -> None:
        self._here = TextField("On This Computer", placeholder="/mnt/media")
        super().__init__(stage, ((self._here,),))
        member = stage.member
        self._controller = (
            member(instance) if instance and member else stage.controller
        )
        self._there = qbittorrent_folder(self._controller.listed_torrents)
        self._checking = False
        #: What the last check said, and of which path it said it.
        self._said: tuple[str, Note] | None = None

    @property
    def action(self) -> str:
        return "Save"

    @property
    def frozen(self) -> bool:
        return self._checking

    @property
    def way_out(self) -> str:
        return "Cancel"

    def ready(self) -> bool:
        here = self._typed()
        if self._checking or self._there is None or not here:
            return False
        return self._mistake(here) is None

    def _typed(self) -> str:
        return self._here.value.strip()

    def _mistake(self, here: str) -> Note | None:
        """Why `here` cannot be saved, seen without looking for it."""
        palette = self.stage.palette
        if any(mark in f"{self._there}{here}" for mark in ",="):
            said = "A path with a comma or = cannot be saved."
            return said, palette.warning
        if not os.path.isabs(here):
            return "Write the full path of the folder.", palette.soft
        return None

    def notes(self) -> tuple[Note, ...]:
        here = self._typed()
        if self._checking:
            said = "Looking for your torrents there…"
            return ((said, self.stage.palette.soft),)
        if here and (mistake := self._mistake(here)):
            return (mistake,)
        if self._said and self._said[0] == here:
            return (self._said[1],)
        return ()

    # -- the image -----------------------------------------------------------

    def title(self, frame: Frame, x: int, y: int, width: int, text: str) -> int:
        frame.write_centred(x, y, width, text, bold=True)
        if self._there is None:
            said = "qBittorrent names no folder to look for"
        else:
            room = width - 4 - width_of(_KEPT)
            said = _KEPT + tail_of(spelled(self._there, end=True), room)
        frame.write_centred(x, y + 1, width, said, frame.palette.soft)
        return y + 2

    # -- keys ------------------------------------------------------------------

    def hints(self) -> tuple[Hint, ...]:
        """One field: nothing to move between."""
        enter = (Hint("enter", self.action),) if self.ready() else ()
        return (*enter, Hint("esc", self.way_out))

    # -- the check and the writing ---------------------------------------------

    def confirm(self) -> None:
        there, here = self._there, self._typed()
        assert there is not None
        torrents = self._controller.listed_torrents
        self._checking, self._said = True, None

        def work() -> bool:
            return holds_known_torrent(torrents, there, here)

        if not self.stage.run(work, partial(self._take, there, here)):
            self._checking = False
            self._say(here, "An earlier request is not over.")

    def _say(self, here: str, said: str) -> None:
        self._said = here, (said, self.stage.palette.warning)

    def _take(
        self,
        there: str,
        here: str,
        found: bool | None,
        error: Exception | None,
    ) -> None:
        self._checking = False
        # Closed since: nothing is to be written.
        if self.stage.window is not self or self.stage.leaving():
            return
        if isinstance(error, InvalidInputError):
            self._say(here, f"This path cannot be saved. {_NOTHING_SAVED}")
        elif error is not None:
            self._say(here, f"Unexpected error. {_NOTHING_SAVED}")
        elif not found:
            self._say(here, f"No torrent was found there. {_NOTHING_SAVED}")
        else:
            self._save(there, here)

    def _save(self, there: str, here: str) -> None:
        name = self._controller.name
        try:
            save_path_pair(name, there, here)
        except Exception as error:
            self._say(here, _refusal(name, error))
            return
        if not _read_back(name, there, here):
            self._say(here, _UNREAD)
            return
        self.stage.close()
        self.stage.read_links()

"""Find the Files: where each folder of qBittorrent is on this computer."""

from __future__ import annotations

import os
from collections.abc import Sequence
from functools import partial
from typing import Any

from qbit_core.errors import InvalidInputError
from qbit_core.features.hardlinks import (
    SCAN_TIME_LIMIT_SECONDS,
    HardlinkScan,
    add_path_pair,
    holds_known_torrent,
    qbittorrent_folders,
)
from qbit_core.instances import DEFAULT_INSTANCE_NAME, instance_variables
from qbit_ops.config import (
    ConfigError,
    UnknownInstanceError,
    forget_path_pair,
    load_path_map,
    save_path_pair,
)
from qbit_ops.tui.canvas.chrome import Hint
from qbit_ops.tui.canvas.colours import Colour
from qbit_ops.tui.canvas.frame import Frame, spelled, tail_of, width_of
from qbit_ops.tui.canvas.pages.space_links import MOST_FOLDERS
from qbit_ops.tui.canvas.palettes import Palette
from qbit_ops.tui.canvas.sheet import Note, SheetWindow, TextField
from qbit_ops.tui.canvas.stage import Stage
from qbit_ops.tui.canvas.typed import typed

_TWO_NAMES = "qBittorrent and this computer can name the same disk differently"
_HELP = (
    "With Docker, type the part of the volume before the colon.",
    "From another computer, type where the disk is mounted.",
)
_SKIPPED = "Leave a line empty to skip it: its hardlinks stay unknown."
_NOT_ALL = f"Only the {MOST_FOLDERS} folders with the most torrents are listed."
_FORGOTTEN = "An emptied line leaves your settings. No file is touched."
_NOTHING_SAVED = "Nothing was saved."
_NOT_THE_REST = "The rest was not saved."
_UNREAD = (
    "Saved, but not read back. A QBIT_HOST set by your shell can hide "
    "your settings file."
)
_UNWRITABLE = "A path with a comma or = cannot be saved."
_PARTIAL = "Write the full path of the folder."


def _pairs(name: str | None) -> dict[str, str]:
    """What the settings say; nothing when they cannot be read."""
    try:
        return dict(load_path_map(name).pairs)
    except ConfigError:
        return {}


def _refusal(name: str | None, error: Exception) -> str:
    """Why a line was not written, without the paths an error names."""
    variable = instance_variables(name or DEFAULT_INSTANCE_NAME, {}).path_map
    if isinstance(error, UnknownInstanceError):
        return "This instance is no longer in your settings."
    if isinstance(error, InvalidInputError):
        return "The path setting in your file is badly written."
    if not isinstance(error, ConfigError):
        return "Unexpected error."
    if variable in os.environ:
        return f"Your shell sets {variable}: change it there."
    return "Your settings file cannot be changed."


class FolderField(TextField):
    """A folder of qBittorrent, and where it is on this computer."""

    def __init__(
        self, there: str, torrents: Sequence[Any], *, saved: str, found: bool
    ) -> None:
        super().__init__(there, placeholder="not on this computer")
        self.there = there
        self.torrents = torrents
        #: What the settings say, empty when they say nothing.
        self.saved = saved
        self._found = found and not saved
        self.value = self._offered = saved or (there if found else "")
        #: The path in which no torrent was found, and whether it is because
        #: it did not answer.
        self.missed, self.mute = "", False

    @property
    def here(self) -> str:
        return self.value.strip()

    @property
    def settled(self) -> bool:
        """Found where qBittorrent says: nothing to look for, nor to write."""
        return self._found and self.here == self.there

    @property
    def lost(self) -> bool:
        return bool(self.here) and self.here == self.missed

    @property
    def to_forget(self) -> bool:
        return bool(self.saved) and not self.here

    @property
    def to_write(self) -> bool:
        """A folder found where qBittorrent says needs no setting."""
        return bool(self.here) and self.here != (self.saved or self.there)

    def mistake(self) -> str:
        """Why the path cannot be saved, seen without looking for it."""
        if not self.here or self.settled:
            return ""
        if any(mark in f"{self.there}{self.here}" for mark in ",="):
            return _UNWRITABLE
        if not os.path.isabs(self.here):
            return _PARTIAL
        try:
            add_path_pair("", "", self.there, self.here)
        except InvalidInputError:
            return "This path cannot be saved."
        return ""

    def paste(self, text: str) -> None:
        # Over what the window filled in: nobody pastes the end of it.
        if self.value == self._offered:
            self.value = ""
        super().paste(text)

    def draw(
        self, frame: Frame, x: int, y: int, width: int, *, here: bool
    ) -> None:
        palette, end = frame.palette, x + width - 1
        before, said, ink = self._said(palette, here)
        label, room = spelled(self.there, end=True), width - 3
        needed = width_of(before) + width_of(said)
        label = tail_of(label, max(room // 2, room - needed))
        said = tail_of(said, room - width_of(label) - width_of(before))
        name = palette.text if here else palette.soft
        frame.write(x, y, label, name, bold=here)
        start = frame.write_right(end, y, said, ink)
        frame.write_right(start, y, before, palette.warning)
        if here:
            frame.write(end, y, "▏")

    def _said(self, palette: Palette, here: bool) -> tuple[str, str, Colour]:
        """What warns before the path, the path, and its colour."""
        if self.to_forget:
            return "no longer ", typed(self.saved), palette.soft
        if not self.here:
            return "", self.placeholder, palette.faint
        if self.lost:
            why = "no answer from " if self.mute else "no torrent in "
            return why, self.shown(), palette.text
        wrong = not here and self.mistake()
        return "", self.shown(), palette.warning if wrong else palette.text


class FindFilesWindow(SheetWindow):
    """Asks for each folder, and saves those where a torrent is found."""

    width = 72
    note_width = 62
    note_lines = 4
    heading = "Find the Files"

    def __init__(self, stage: Stage, instance: str) -> None:
        member = stage.member
        self._controller = (
            member(instance) if instance and member else stage.controller
        )
        saved = _pairs(self._controller.name)
        links = stage.links or HardlinkScan({})
        folders = qbittorrent_folders(
            self._controller.listed_torrents,
            free_space=self._controller.state.free_space.value or (),
            placed=saved,
            missed=partial(links.missed, instance),
        )
        self._folders = [
            FolderField(
                there,
                torrents,
                saved=saved.get(there, ""),
                found=links.found(instance, torrents),
            )
            for there, torrents in list(folders.items())[:MOST_FOLDERS]
        ]
        self._all_listed = len(folders) <= MOST_FOLDERS
        super().__init__(stage, (self._folders or (TextField(),),))
        if not self._folders:
            self.groups = ()
        empty = [each for each in self._folders if not each.here]
        self.field = (*empty, *self.fields)[0]
        self._checking = False
        #: Whether a line was written: the links are then read again.
        self._wrote = False
        #: What the last attempt said, and of which paths it said it.
        self._said: tuple[tuple[str, ...], Note] | None = None

    @property
    def action(self) -> str:
        return "Save"

    @property
    def frozen(self) -> bool:
        return self._checking

    @property
    def way_out(self) -> str:
        return "Close" if self._wrote else "Cancel"

    def ready(self) -> bool:
        if self._checking or any(each.mistake() for each in self._folders):
            return False
        return any(each.here or each.to_forget for each in self._folders)

    def _typed(self) -> tuple[str, ...]:
        return tuple(each.here for each in self._folders)

    def notes(self) -> tuple[Note, ...]:
        palette = self.stage.palette
        if self._checking:
            return (("Looking for your torrents there…", palette.soft),)
        first = sorted(self._folders, key=lambda one: one is not self.field)
        for each in first:
            if said := each.mistake():
                ink = palette.soft if said == _PARTIAL else palette.warning
                return ((said, ink),)
        if self._said and self._said[0] == self._typed():
            return (self._said[1],)
        if any(each.to_forget for each in self._folders):
            return ((_FORGOTTEN, palette.soft),)
        return self._help()

    def _help(self) -> tuple[Note, ...]:
        palette = self.stage.palette
        if not self._folders:
            return ()
        rest = (_SKIPPED,) if self._all_listed else (_SKIPPED, _NOT_ALL)
        return (
            *((text, palette.soft) for text in _HELP),
            *((text, palette.faint) for text in rest),
        )

    # -- the image -----------------------------------------------------------

    def title(self, frame: Frame, x: int, y: int, width: int, text: str) -> int:
        palette = frame.palette
        frame.write_centred(x, y, width, text, bold=True)
        if not self._folders:
            said = "qBittorrent names no folder to look for"
            frame.write_centred(x, y + 1, width, said, palette.soft)
            return y + 3
        frame.write_centred(x, y + 1, width, _TWO_NAMES, palette.soft)
        frame.write(x + 5, y + 3, "In qBittorrent", palette.faint)
        end = x + width - 6
        frame.write_right(end, y + 3, "On This Computer", palette.faint)
        return y + 4

    def _draw_notes(self, frame: Frame, x: int, y: int) -> int:
        """What takes the place of the help keeps its lines: the buttons do
        not move under the pointer."""
        drawn = super()._draw_notes(frame, x, y)
        end = max(drawn, y + len(self._help()))
        self._silent -= end - drawn
        return end

    # -- keys ------------------------------------------------------------------

    def hints(self) -> Sequence[Hint | None]:
        if len(self._folders) > 1:
            return super().hints()
        # Nothing to move between.
        enter = (Hint("enter", self.action),) if self.ready() else ()
        return (*enter, Hint("esc", self.way_out))

    def cancel(self) -> None:
        super().cancel()
        if self._wrote:
            self.stage.read_links()

    # -- the check and the writing ---------------------------------------------

    def confirm(self) -> None:
        asked = [
            (each, each.here)
            for each in self._folders
            if each.here and not each.settled
        ]
        self._said = None
        if not asked:
            self._save()
            return
        self._checking = True
        limit = SCAN_TIME_LIMIT_SECONDS / len(asked)

        def work() -> list[bool | None]:
            return [
                holds_known_torrent(
                    each.torrents, each.there, here, time_limit=limit
                )
                for each, here in asked
            ]

        if not self.stage.run(work, partial(self._take, asked)):
            self._checking = False
            self._say("An earlier request is not over.")

    def _say(self, said: str) -> None:
        self._said = self._typed(), (said, self.stage.palette.warning)

    def _take(
        self,
        asked: Sequence[tuple[FolderField, str]],
        found: Sequence[bool | None] | None,
        error: Exception | None,
    ) -> None:
        self._checking = False
        # Closed since: nothing is to be written.
        if self.stage.window is not self or self.stage.leaving():
            return
        if found is None:
            self._say(f"Unexpected error. {_NOTHING_SAVED}")
            return
        for (each, here), holds in zip(asked, found, strict=True):
            each.missed, each.mute = "" if holds else here, holds is None
        self._save()

    def _save(self) -> None:
        """Write the lines which changed, but those where nothing is."""
        name = self._controller.name
        changed: list[FolderField] = []
        for each in self._folders:
            try:
                if each.to_forget:
                    forget_path_pair(name, each.there)
                elif each.to_write and not each.lost:
                    save_path_pair(name, each.there, each.here)
                else:
                    continue
            except Exception as error:
                rest = _NOT_THE_REST if changed else _NOTHING_SAVED
                self._say(f"{_refusal(name, error)} {rest}")
                return
            each.saved, self._wrote = each.here, True
            changed.append(each)
        # An exported host can leave aside the file just written.
        read = _pairs(name) if changed else {}
        if any(read.get(each.there, "") != each.here for each in changed):
            self._say(_UNREAD)
        elif lost := [each for each in self._folders if each.lost]:
            mute = any(each.mute for each in lost)
            if changed:
                left = (
                    "with a warning" if mute else "where no torrent was found"
                )
                self._say(f"Saved, but for the lines {left}.")
            else:
                why = (
                    "A folder did not answer"
                    if mute
                    else "No torrent was found there"
                )
                self._say(f"{why}. {_NOTHING_SAVED}")
        else:
            self.stage.close()
            self.stage.read_links()
